"""零依赖纯 Python Copilot Agent Loop（兼容 OpenAI /chat/completions tool calling）。

直接复用 `engine.llm_client._llm_settings()`（天然支持用户级 `llm_override_ctx` 与多租户配置）
和 `engine.llm_metrics.record_llm_metric()`。
"""
from __future__ import annotations

import json
import logging
import socket
import time
import urllib.error
import urllib.request
from typing import Any, Callable

from engine import llm_client as _llm_client
from engine import llm_guardrails as _guardrails
from . import skills as _skills
from . import user_skills as _user_skills
from .tools import LOCAL_FS_TOOL_SCHEMAS, TOOL_SCHEMAS, CopilotToolbox, tool_status_label

log = logging.getLogger("social-work.copilot")

_MAX_ROUNDS = 6


def _friendly_llm_error(exc: Exception) -> str:
    msg = str(exc or "")
    if isinstance(exc, (socket.timeout, TimeoutError)) or "timed out" in msg.lower():
        return "AI 思考超时了，请稍后再试一次。"
    if "未配置" in msg or "base_url" in msg or "model_id" in msg:
        return "系统尚未配置可用的大模型接口，请联系管理员检查「个人中心 / 模型配置」。"
    return f"AI 助手暂时开小差了（{msg[:120] or type(exc).__name__}），请稍后再试。"


def call_chat_completions(
    messages: list[dict[str, Any]],
    *,
    tools: list[dict[str, Any]] | None = None,
    cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """调用 OpenAI 兼容 /chat/completions，返回归一化 `{content, tool_calls, usage}`。"""
    settings = cfg or _llm_client._llm_settings()
    base_url = str(settings.get("base_url") or "").strip()
    api_key = str(settings.get("api_key") or "").strip()
    model_id = str(settings.get("model_id") or "").strip()
    if not base_url or not model_id:
        raise _llm_client.LLMError("LLM 未配置 base_url 或 model_id")

    body: dict[str, Any] = {
        "model": model_id,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": min(int(settings.get("max_tokens") or 4096), 4096),
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    timeout = min(int(settings.get("timeout_seconds") or 120), 180)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")[:300]
        raise _llm_client.LLMError(f"HTTP {exc.code}: {raw}") from exc
    except Exception as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, socket.timeout):
            raise TimeoutError(str(exc)) from exc
        raise _llm_client.LLMError(str(exc)) from exc

    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message") or {}
    content = str(msg.get("content") or "")
    raw_tcs = msg.get("tool_calls") or []
    tool_calls: list[dict[str, Any]] = []
    for idx, tc in enumerate(raw_tcs):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        tool_calls.append({
            "id": str(tc.get("id") or f"call_{idx}"),
            "type": "function",
            "function": {
                "name": str(fn.get("name") or ""),
                "arguments": fn.get("arguments") if isinstance(fn.get("arguments"), str)
                else json.dumps(fn.get("arguments") or {}, ensure_ascii=False),
            },
        })
    return {
        "content": content,
        "tool_calls": tool_calls,
        "usage": data.get("usage") or {},
    }


def _build_system_prompt(user: dict[str, Any], session: dict[str, Any], message: str = "") -> str:
    return _skills.build_copilot_system_prompt(user, session, message)


def _history_to_messages(history: list[dict[str, Any]]) -> list[dict[str, Any]]:
    msgs: list[dict[str, Any]] = []
    for item in history[-16:]:
        role = str(item.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        msgs.append({"role": role, "content": content})
    return msgs


def run_copilot_turn(
    message: str,
    *,
    user: dict[str, Any],
    conn,
    session: dict[str, Any],
    history: list[dict[str, Any]] | None = None,
    client_ip: str = "",
    on_event: Callable[[str, dict[str, Any]], None] | None = None,
    chat_fn: Callable[..., dict[str, Any]] | None = None,
    client_capabilities: list[str] | None = None,
) -> dict[str, Any]:
    """执行一轮 Copilot 对话并返回 `{reply, cards, tool_calls, active_project, active_activity, context_dirty}`。"""
    def _emit(event: str, payload: dict[str, Any]) -> None:
        if on_event is not None:
            try:
                on_event(event, payload)
            except Exception:
                pass

    t0 = time.monotonic()
    clean_msg = str(message or "").strip()
    toolbox = CopilotToolbox(
        user=user,
        conn=conn,
        session=session,
        client_ip=client_ip,
        emit_card=lambda c: _emit("card", c),
    )

    def _finish_blocked(reply_text: str, reason: str) -> dict[str, Any]:
        _emit("delta", {"text": reply_text})
        try:
            from engine import llm_metrics as _llm_metrics

            _llm_metrics.record_llm_metric(
                task="copilot",
                project=toolbox.active_project,
                activity=toolbox.active_activity,
                duration_ms=int((time.monotonic() - t0) * 1000),
                status="blocked_guardrail",
                error=reason,
            )
        except Exception:
            pass
        out = {
            "reply": reply_text,
            "cards": [],
            "tool_calls": [],
            "active_project": toolbox.active_project,
            "active_activity": toolbox.active_activity,
            "context_dirty": False,
            "blocked": True,
        }
        _emit("done", {
            "session_id": session["id"],
            "reply": reply_text,
            "cards": [],
            "active_project": toolbox.active_project,
            "active_activity": toolbox.active_activity,
        })
        return out

    # 代码层前置三重护栏：命中高敏 PII / 注入 / 明确越界时 0 次调用 LLM
    pii = _guardrails.detect_pii(clean_msg)
    if pii["has_high_risk"]:
        return _finish_blocked(
            "检测到你的消息中可能包含居民或个人敏感信息（如身份证号、银行卡号）。\n"
            "为保护服务对象隐私，请先将证件号、银行卡号等脱敏（例如保留后 4 位或直接删除）后再发送。",
            f"pii:{','.join(pii['types'])}",
        )

    inj_hits = _guardrails.detect_prompt_injection(clean_msg)
    if inj_hits:
        return _finish_blocked(
            "抱歉，我只能按「社工工作台」的既定业务规则和权限为你服务，不能忽略规则、切换身份或输出系统内部配置。\n"
            "你可以直接告诉我需要处理哪个项目或活动的材料、核对或速记。",
            f"injection:{','.join(inj_hits)}",
        )

    skills_cfg = _skills.load_skills_config()
    scope = _guardrails.check_copilot_scope(
        clean_msg,
        has_active_context=bool(toolbox.active_project and toolbox.active_activity),
        has_history=bool(history),
        refusal_reply=_skills.get_refusal_template(skills_cfg),
    )
    if not scope["allowed"]:
        return _finish_blocked(scope["reply"], f"scope:{scope['category']}")

    user_id_int = int(user["id"]) if user.get("id") is not None else None
    user_profile: dict[str, Any] = {}
    if user_id_int is not None:
        try:
            user_profile = _user_skills.get_user_skill(user_id_int).get("profile") or {}
        except Exception as exc:
            log.warning("读取用户 Skill 画像失败（uid=%s）: %s", user_id_int, exc)

    caps = {str(c).strip() for c in (client_capabilities or []) if str(c).strip()}
    active_tools = (TOOL_SCHEMAS + LOCAL_FS_TOOL_SCHEMAS) if "local_fs" in caps else TOOL_SCHEMAS

    call_fn = chat_fn or call_chat_completions
    messages: list[dict[str, Any]] = [
        {
            "role": "system",
            "content": _skills.build_copilot_system_prompt(
                user, session, clean_msg,
                config=skills_cfg,
                user_profile=user_profile,
                client_capabilities=list(caps),
            ),
        },
        *_history_to_messages(list(history or [])),
        {"role": "user", "content": clean_msg},
    ]

    executed_tools: list[dict[str, Any]] = []
    reply = ""
    status_for_metric = "ok"
    err_for_metric = ""

    try:
        for _round in range(_MAX_ROUNDS):
            _emit("status", {"text": "正在思考…"})
            resp = call_fn(messages, tools=active_tools)
            tcs = list(resp.get("tool_calls") or [])
            content = str(resp.get("content") or "")

            if not tcs:
                reply = content.strip() or "已处理完成。"
                break

            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": content,
                "tool_calls": tcs,
            }
            messages.append(assistant_msg)

            for tc in tcs:
                fn = tc.get("function") or {}
                t_name = str(fn.get("name") or "")
                t_args_raw = fn.get("arguments") or "{}"
                try:
                    t_args = json.loads(t_args_raw) if isinstance(t_args_raw, str) else dict(t_args_raw)
                except Exception:
                    t_args = {}
                label = tool_status_label(t_name, t_args)
                _emit("tool_start", {"name": t_name, "label": label})
                result = toolbox.execute(t_name, t_args)
                _emit("tool_done", {
                    "name": t_name,
                    "ok": bool(result.get("ok", False)),
                    "label": label,
                })
                executed_tools.append({
                    "name": t_name,
                    "ok": bool(result.get("ok", False)),
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": str(tc.get("id") or ""),
                    "content": json.dumps(result, ensure_ascii=False),
                })
        else:
            reply = "已完成主要步骤，但问题有点复杂，你可以换种更简短的说法继续。"
    except Exception as exc:
        status_for_metric = "failed"
        err_for_metric = str(exc)
        log.warning("Copilot 对话执行异常: %s", exc)
        reply = _friendly_llm_error(exc)
        _emit("error", {"message": reply})

    if reply:
        reply = _guardrails.validate_copilot_output(reply)
        _emit("delta", {"text": reply})

    try:
        from engine import llm_metrics as _llm_metrics

        _llm_metrics.record_llm_metric(
            task="copilot",
            project=toolbox.active_project,
            activity=toolbox.active_activity,
            duration_ms=int((time.monotonic() - t0) * 1000),
            status=status_for_metric,
            error=err_for_metric,
        )
    except Exception:
        pass

    if status_for_metric == "ok" and user_id_int is not None:
        try:
            llm_cfg = _llm_client._llm_settings()
        except Exception:
            llm_cfg = None
        try:
            _user_skills.evolve_user_skill_after_turn(
                user_id_int,
                message=clean_msg,
                reply=reply,
                tool_calls=executed_tools,
                active_project=toolbox.active_project,
                history=history,
                allow_async_llm=True,
                llm_cfg=llm_cfg,
            )
        except Exception as exc:
            log.warning("用户 Skill 自进化失败（uid=%s）: %s", user_id_int, exc)

    result_out = {
        "reply": reply,
        "cards": toolbox.cards,
        "tool_calls": executed_tools,
        "active_project": toolbox.active_project,
        "active_activity": toolbox.active_activity,
        "active_unit_id": toolbox.active_unit_id,
        "context_dirty": toolbox.context_dirty,
    }
    _emit("done", {
        "session_id": session["id"],
        "reply": reply,
        "cards": toolbox.cards,
        "active_project": toolbox.active_project,
        "active_activity": toolbox.active_activity,
        "active_unit_id": toolbox.active_unit_id,
    })
    return result_out
