#!/usr/bin/env python3
"""LLM 客户端调用、重试、底层 HTTP 请求与 JSON 解析归一化。"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
from typing import Callable
import urllib.error
import urllib.request
from pathlib import Path

import yaml

from .llm_prompts import (
    REPO_ROOT,
    _STRIP_LEADING_PUNCT,
    _char_count,
    _collect_text,
    _task_spec,
)

API_CONFIG_FALLBACK = Path("/srv/social-work/config/api.yaml")


class LLMError(RuntimeError):
    """LLM 调用失败或返回内容不可用（已含上游返回体，便于排查）。"""


# --------------------------------------------------------------------------
# 上游调用
# --------------------------------------------------------------------------

def _api_config() -> dict:
    """读 config/api.yaml；找不到就返回空 dict（后面按未配置处理）。"""
    env = os.environ.get("SOCIALWORK_API_CONFIG")
    candidates = [Path(env).expanduser()] if env else [
        REPO_ROOT / "config" / "tenant.yaml",
        REPO_ROOT / "config" / "api.yaml",
        API_CONFIG_FALLBACK,
    ]
    for path in candidates:
        if path.is_file():
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
            return data if isinstance(data, dict) else {}
    return {}


from contextlib import contextmanager
from contextvars import ContextVar
import logging

_log = logging.getLogger("social-work.llm_client")

_LLM_OVERRIDE: ContextVar[dict | None] = ContextVar("sw_llm_override", default=None)
_DECISION_OVERRIDE: ContextVar[dict | None] = ContextVar("sw_decision_override", default=None)
_EMBEDDING_OVERRIDE: ContextVar[dict | None] = ContextVar("sw_embedding_override", default=None)


@contextmanager
def llm_override_ctx(cfg: dict | None):
    """在当前执行上下文临时覆盖 LLM 配置（base_url / api_key / model_id）。"""
    token = _LLM_OVERRIDE.set(cfg if isinstance(cfg, dict) and any(cfg.values()) else None)
    try:
        yield
    finally:
        _LLM_OVERRIDE.reset(token)


@contextmanager
def decision_override_ctx(cfg: dict | None):
    """在当前执行上下文临时覆盖决策模型配置。"""
    token = _DECISION_OVERRIDE.set(cfg if isinstance(cfg, dict) and any(cfg.values()) else None)
    try:
        yield
    finally:
        _DECISION_OVERRIDE.reset(token)


@contextmanager
def embedding_override_ctx(cfg: dict | None):
    """在当前执行上下文临时覆盖向量模型配置。"""
    token = _EMBEDDING_OVERRIDE.set(cfg if isinstance(cfg, dict) and any(cfg.values()) else None)
    try:
        yield
    finally:
        _EMBEDDING_OVERRIDE.reset(token)


def _llm_settings() -> dict:
    """llm 段 + 环境变量覆盖 + 上下文用户级覆盖。"""
    llm = _api_config().get("llm")
    if not isinstance(llm, dict):
        llm = {}

    ov = _LLM_OVERRIDE.get() or {}

    def pick(key: str, *env_names: str) -> str:
        if ov.get(key):
            return str(ov[key]).strip()
        for name in env_names:
            value = os.environ.get(name)
            if value:
                return value
        return str(llm.get(key) or "")

    return {
        "base_url": pick("base_url", "LLM_BASE_URL", "LLM_ENDPOINT"),
        "api_key": pick("api_key", "LLM_API_KEY"),
        "model_id": pick("model_id", "LLM_MODEL_ID", "LLM_MODEL").split("/")[-1],
        "max_tokens": int(llm.get("max_tokens") or 16000),
        "timeout_seconds": int(llm.get("timeout_seconds") or 240),
        "temperature": float(llm.get("temperature") if llm.get("temperature") is not None else 0.3),
    }


def _as_bool(val, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    s = str(val or "").strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def decision_llm_settings() -> dict:
    """decision_llm 配置：用户 Web 凭据 > 环境变量 > config/api.yaml。

    不再错误回退到普通 llm 的 base_url 拼 /systemone；未启用时明确返回 enabled=False。
    """
    cfg = _api_config().get("decision_llm")
    if not isinstance(cfg, dict):
        cfg = {}
    ov = _DECISION_OVERRIDE.get() or {}

    def pick(key: str, *env_names: str) -> str:
        ov_val = str(ov.get(key) or "").strip()
        if ov_val:
            return ov_val
        for name in env_names:
            value = os.environ.get(name)
            if value:
                return value.strip()
        return str(cfg.get(key) or "").strip()

    enabled_raw = ov.get("enabled")
    if enabled_raw in (None, ""):
        enabled_raw = os.environ.get("DECISION_LLM_ENABLED")
    if enabled_raw in (None, ""):
        enabled_raw = cfg.get("enabled")
    enabled = _as_bool(enabled_raw, default=False)

    protocol = (pick("protocol", "DECISION_LLM_PROTOCOL") or "systemone").lower()
    if protocol not in ("systemone", "openai"):
        protocol = "systemone"

    return {
        "enabled": enabled,
        "protocol": protocol,
        "base_url": pick("base_url", "DECISION_LLM_BASE_URL", "DECISION_LLM_ENDPOINT"),
        "api_key": pick("api_key", "DECISION_LLM_API_KEY"),
        "model_id": pick("model_id", "DECISION_LLM_MODEL_ID", "DECISION_LLM_MODEL").split("/")[-1],
        "max_tokens": int(cfg.get("max_tokens") or 4096),
        "timeout_seconds": int(cfg.get("timeout_seconds") or 120),
        "temperature": float(cfg.get("temperature") if cfg.get("temperature") is not None else 0.1),
    }


def embedding_settings() -> dict:
    """embedding 向量模型配置：用户 Web 凭据 > 环境变量 > config/api.yaml。"""
    cfg = _api_config().get("embedding")
    if not isinstance(cfg, dict):
        cfg = {}
    ov = _EMBEDDING_OVERRIDE.get() or {}

    def pick(key: str, *env_names: str) -> str:
        ov_val = str(ov.get(key) or "").strip()
        if ov_val:
            return ov_val
        for name in env_names:
            value = os.environ.get(name)
            if value:
                return value.strip()
        return str(cfg.get(key) or "").strip()

    dim_raw = pick("dimensions", "EMBEDDING_DIMENSIONS")
    try:
        dimensions = int(dim_raw) if dim_raw else 1024
    except ValueError:
        dimensions = 1024

    return {
        "backend": (pick("backend", "KB_BACKEND") or "auto").lower(),
        "base_url": pick("base_url", "EMBEDDING_BASE_URL", "EMBEDDING_ENDPOINT"),
        "api_key": pick("api_key", "EMBEDDING_API_KEY"),
        "model_id": pick("model_id", "EMBEDDING_MODEL", "EMBEDDING_MODEL_ID"),
        "dimensions": dimensions,
        "timeout_seconds": int(cfg.get("timeout_seconds") or 30),
    }


def _extract_json_obj(text: str) -> dict:
    s = (text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1 and end > start:
        s = s[start : end + 1]
    obj = json.loads(s)
    if not isinstance(obj, dict):
        raise ValueError("JSON root is not object")
    return obj


def _decide_via_openai(cfg: dict, state: dict, questions: dict, *, timeout: int | None = None) -> dict:
    """通过标准 OpenAI /chat/completions 接口模拟结构化决策输出。"""
    if not (cfg.get("base_url") and cfg.get("model_id")):
        raise LLMError("OpenAI 兼容决策/主 LLM 未配置 base_url 或 model_id")
    prompt = (
        "你是严格的社工业务结构化决策引擎。根据下面的 state 与 questions，为每个问题做出选择。\n"
        "必须且只能输出合法 JSON，格式为：\n"
        '{"answers": {"<question_key>": {"choice": "<选项key>", "confidence": 0.0~1.0, "reason": "简短理由"}}}\n'
        f"state:\n{json.dumps(state, ensure_ascii=False)}\n"
        f"questions:\n{json.dumps(questions, ensure_ascii=False)}\n"
    )
    body = {
        "model": cfg["model_id"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": min(float(cfg.get("temperature", 0.1)), 0.2),
        "max_tokens": int(cfg.get("max_tokens") or 2048),
    }
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    from .url_guard import read_response_bounded, safe_urlopen
    with safe_urlopen(req, timeout=timeout or cfg.get("timeout_seconds") or 60, allow_local=True) as resp:
        data = json.loads(read_response_bounded(resp).decode("utf-8", "replace"))
    content = (((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or ""
    parsed = _extract_json_obj(content)
    if "answers" not in parsed or not isinstance(parsed["answers"], dict):
        parsed = {"answers": parsed if isinstance(parsed, dict) else {}}
    return parsed


def decide(
    state: dict,
    questions: dict,
    *,
    timeout: int | None = None,
    allow_fallback: bool = True,
) -> dict:
    """调用决策模型返回结构化结果，内置 3 层失效兜底：
    1) 专用决策模型（systemone 或 openai 协议）；
    2) 失效/未启用时降级到主 LLM（标准 /chat/completions JSON 模式）；
    3) 全失效时安全降级返回空 answers + _meta.source='rule_fallback'，不阻断主流程。
    """
    cfg = decision_llm_settings()
    primary_err = ""

    if cfg.get("enabled") and cfg.get("base_url") and cfg.get("model_id"):
        try:
            if cfg["protocol"] == "openai":
                res = _decide_via_openai(cfg, state, questions, timeout=timeout)
            else:
                url = cfg["base_url"].rstrip("/") + "/systemone"
                payload = {
                    "model": cfg["model_id"],
                    "state": state,
                    "questions": questions,
                }
                headers = {"Content-Type": "application/json"}
                if cfg.get("api_key"):
                    headers["Authorization"] = f"Bearer {cfg['api_key']}"
                req = urllib.request.Request(
                    url,
                    data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                    headers=headers,
                    method="POST",
                )
                from .url_guard import read_response_bounded, safe_urlopen
                with safe_urlopen(req, timeout=timeout or cfg["timeout_seconds"], allow_local=True) as resp:
                    res = json.loads(read_response_bounded(resp).decode("utf-8", "replace"))
            res.setdefault("_meta", {"source": f"decision_llm:{cfg['protocol']}", "fallback": False})
            return res
        except Exception as exc:
            primary_err = str(exc)
            _log.warning("decision_llm 调用失败，准备降级：%s", primary_err)
            from .alert import emit_alert
            emit_alert("decision_llm_fallback", "决策模型调用失败，已自动降级", primary_err, level="warn")
            if not allow_fallback:
                raise LLMError(f"决策模型调用失败：{primary_err}") from exc
    else:
        primary_err = "decision_llm 未启用或配置不完整"
        if not allow_fallback:
            raise LLMError(primary_err)

    # 一级兜底：降级到主 LLM 的标准 OpenAI Chat Completions JSON 模式
    try:
        main_cfg = _llm_settings()
        if main_cfg.get("base_url") and main_cfg.get("api_key") and main_cfg.get("model_id"):
            res = _decide_via_openai(main_cfg, state, questions, timeout=timeout)
            res["_meta"] = {
                "source": "llm_fallback",
                "fallback": True,
                "reason": primary_err,
            }
            return res
        fallback_err = "主 LLM 未配置完整"
    except Exception as exc:
        fallback_err = str(exc)
        _log.warning("决策一级兜底（主 LLM）失败，降级为纯规则：%s", fallback_err)

    # 二级兜底：安全返回空决策，由业务层保留纯规则判定
    return {
        "answers": {},
        "_meta": {
            "source": "rule_fallback",
            "fallback": True,
            "reason": f"{primary_err}; {fallback_err}",
        },
    }


def _chat(prompt: str, max_tokens: int | None = None) -> str:
    """调上游 /chat/completions，返回正文。

    与 api/app.py 的 llm_chat 同一套参数来源，但去掉 FastAPI 依赖。
    失败一律抛 LLMError，并把上游返回体带进异常消息。
    """
    settings = _llm_settings()
    if not (settings["base_url"] and settings["api_key"] and settings["model_id"]):
        raise LLMError(
            "LLM 未配置：在 config/api.yaml 的 llm 段填 base_url / api_key / model_id，"
            "或设置环境变量 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL_ID")

    body = {
        "model": settings["model_id"],
        "messages": [{"role": "user", "content": prompt}],
        "temperature": settings["temperature"],
        "max_tokens": max_tokens or settings["max_tokens"],
    }
    request = urllib.request.Request(
        settings["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {settings['api_key']}",
                 "Content-Type": "application/json"})
    try:
        from .url_guard import read_response_bounded, safe_urlopen
        with safe_urlopen(
                request, timeout=settings["timeout_seconds"], allow_local=True) as response:
            raw = read_response_bounded(response).decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        from .url_guard import read_response_bounded
        try:
            detail = read_response_bounded(exc, 65536).decode("utf-8", errors="replace")
        except Exception:
            detail = ""
        api_key = settings.get("api_key") or ""
        if api_key:
            detail = detail.replace(api_key, "[REDACTED]")
        from .alert import emit_alert
        emit_alert("llm_chat_error", f"主 LLM 接口异常（HTTP {exc.code}）", detail[:400], level="error")
        raise LLMError(f"上游返回 HTTP {exc.code}：{detail[:2000]}") from exc
    except Exception as exc:                      # 含 socket.timeout / URLError
        reason = getattr(exc, "reason", exc)
        msg = str(exc)
        api_key = settings.get("api_key") or ""
        if api_key:
            msg = msg.replace(api_key, "[REDACTED]")
        from .alert import emit_alert
        emit_alert("llm_chat_error", "主 LLM 调用超时或网络异常", msg[:400], level="error")
        if isinstance(reason, socket.timeout) or isinstance(exc, TimeoutError):
            raise LLMError(f"上游超时：{msg}") from exc
        raise LLMError(f"调用上游失败：{msg}") from exc

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LLMError(f"上游返回不是 JSON：{raw[:2000]}") from exc

    choice = (data.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content") or ""
    if not content.strip():
        raise LLMError(f"上游没有返回正文（finish_reason="
                       f"{choice.get('finish_reason')}）：{raw[:2000]}")
    return content


def _parse_json(text: str) -> dict:
    """从模型输出里取出 JSON 对象：容忍 ```json 围栏和前后多余说明。"""
    cleaned = (text or "").strip()
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, re.S)
    if fence:
        cleaned = fence.group(1).strip()
    start, end = cleaned.find("{"), cleaned.rfind("}")
    if start == -1 or end <= start:
        raise LLMError(f"模型输出里找不到 JSON：{text[:500]}")
    try:
        data = json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError as exc:
        raise LLMError(f"JSON 解析失败：{exc}；原文：{text[:500]}") from exc
    if not isinstance(data, dict):
        raise LLMError(f"模型输出的 JSON 不是对象：{text[:500]}")
    return data


def _normalize_rows(field: str, value, spec: dict) -> list[dict]:
    """校验结构化字段（环节 / 预计困难）：必须是对象数组，每条子字段非空。

    条数只校验下限，上限交给模板展开阶段截断——模型多给一条不该整份重写。
    """
    if not isinstance(value, list):
        raise LLMError(f"字段「{field}」应为数组，实际是 {type(value).__name__}")
    if len(value) < spec["min"]:
        raise LLMError(f"字段「{field}」至少 {spec['min']} 条，实际 {len(value)} 条")

    rows: list[dict] = []
    for seq, item in enumerate(value, start=1):
        if not isinstance(item, dict):
            raise LLMError(f"「{field}」第 {seq} 条应为对象，实际是 {type(item).__name__}")
        row: dict[str, str] = {}
        optional = set(spec.get("optional") or ())
        for key in spec["item"]:
            raw = item.get(key)
            text = str(raw).strip() if raw is not None else ""
            if not text and key not in optional:
                raise LLMError(f"「{field}」第 {seq} 条缺「{key}」")
            row[key] = text
        rows.append(row)
    return rows


def _normalize(task: str, data: dict) -> dict:
    """只保留任务骨架里的字段，按骨架顺序返回；缺字段抛 LLMError 触发重试。

    结构化字段（spec["lists"] 里声明的）返回对象数组，其余字段返回去空白后的字符串。
    """
    spec = _task_spec(task)
    lists = spec.get("lists") or {}
    out: dict = {}
    missing: list[str] = []
    for field in spec["fields"]:
        if field in lists:
            out[field] = _normalize_rows(field, data.get(field), lists[field])
            continue
        value = data.get(field)
        text = str(value).strip() if value is not None else ""
        if field in _STRIP_LEADING_PUNCT:
            # build_data 会自己补「，」再接进正文段，模型再带一个就成「，，」
            # （2026-11-24 实测：模型照 prompt 加了行首逗号）
            text = text.lstrip("，,、；; ").strip()
        if not text:
            missing.append(field)
        out[field] = text
    if missing:
        raise LLMError(f"模型输出缺字段：{'、'.join(missing)}")
    _enforce_max_chars(task, out)
    return out


def _enforce_max_chars(task: str, out: dict) -> None:
    """任务声明了 max_chars 时，归一化后超限直接判不合格（抛 LLMError 触发重试）。

    超字数是最常见的「废话多」形态（活动通知尤其明显），不值得先落盘再靠重写救；
    这里当场打回，与 self_check 同一口径（_char_count，标点也算）。
    min_chars 不在这里卡：写短了还能靠 self_check 重写一次，直接打回会白费一次调用。
    """
    limit = _task_spec(task).get("max_chars")
    if limit is None:
        return
    text = _collect_text(out)
    chars = _char_count(text)
    if chars > int(limit):
        raise LLMError(f"字数 {chars}，超过上限 {limit} 字（含标点）：{text[:120]}")


def _generate(task: str, prompt: str,
              chat_fn: Callable[[str], str] | None = None) -> dict:
    """调一次 LLM 并归一化；网络 / 解析失败重试 2 次（共 3 次），仍失败抛 LLMError。"""
    caller = chat_fn or _chat
    attempts = 3                           # 首次 + 2 次重试
    last_error: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            content = caller(prompt)
            return _normalize(task, _parse_json(content))
        except LLMError as exc:
            last_error = exc
            print(f"LLM 第 {attempt}/{attempts} 次失败：{exc}", file=sys.stderr)
    raise LLMError(f"{task} 生成失败，已重试 {attempts - 1} 次：{last_error}")
