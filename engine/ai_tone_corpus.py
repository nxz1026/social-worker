#!/usr/bin/env python3
"""说人话（去 AI 味）结构化语料库：改前改后样例、自定义规则、范文画像与版本快照回滚。"""
from __future__ import annotations

import copy
import json
import logging
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

log = logging.getLogger("socialwork.ai_tone_corpus")

DEFAULT_CORPUS_PATH = "/srv/social-work/state/ai_tone_corpus.json"
_MAX_SNAPSHOTS = 20
_MAX_DIFF_EXAMPLES = 5

COMMON_ACTION_VERBS = [
    "走访", "协调", "组织", "搭建", "记录", "反馈", "解决", "上门", "核对",
    "登记", "发放", "排查", "复核", "总结", "落实", "跟进", "邀请", "联系",
]

_HANZI_RE = re.compile(r"[\u4e00-\u9fff]")
_SENT_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_PARA_SPLIT_RE = re.compile(r"\n+")

_LOCK = threading.RLock()


def _corpus_path() -> Path:
    raw = str(os.environ.get("SW_AI_TONE_CORPUS_PATH") or "").strip()
    return Path(raw or DEFAULT_CORPUS_PATH)


def _empty_corpus() -> dict[str, Any]:
    return {
        "examples": [],
        "custom_rules": [],
        "style_profiles": [],
        "snapshots": [],
    }


def _normalize(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        return _empty_corpus()
    out = _empty_corpus()
    for key in ("examples", "custom_rules", "style_profiles", "snapshots"):
        val = data.get(key)
        out[key] = val if isinstance(val, list) else []
    return out


def _load_raw() -> dict[str, Any]:
    path = _corpus_path()
    if not path.is_file():
        return _empty_corpus()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return _normalize(raw)
    except Exception as exc:  # noqa: BLE001 - 语料文件损坏时回退空库
        log.warning("读取说人话语料库失败 %s: %s", path, exc)
        return _empty_corpus()


def _save(data: dict[str, Any]) -> None:
    import fcntl

    path = _corpus_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.name}.lock")
    tmp = path.with_name(f"{path.name}.tmp.{os.getpid()}.{uuid.uuid4().hex[:8]}")
    try:
        with open(lock_path, "a+", encoding="utf-8") as lf:
            fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
            try:
                tmp.write_text(
                    json.dumps(data, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                os.replace(tmp, path)
            finally:
                fcntl.flock(lf.fileno(), fcntl.LOCK_UN)
    except Exception:
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
        raise


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _push_snapshot(data: dict[str, Any], reason: str) -> None:
    """在变更前保存当前语料快照，仅保留最新 20 份。"""
    snapshots = data.setdefault("snapshots", [])
    if not isinstance(snapshots, list):
        snapshots = []
        data["snapshots"] = snapshots
    snapshots.append({
        "id": _new_id("snap"),
        "reason": str(reason or ""),
        "created_at": _now(),
        "examples": copy.deepcopy(data.get("examples") or []),
        "custom_rules": copy.deepcopy(data.get("custom_rules") or []),
        "style_profiles": copy.deepcopy(data.get("style_profiles") or []),
    })
    if len(snapshots) > _MAX_SNAPSHOTS:
        del snapshots[: len(snapshots) - _MAX_SNAPSHOTS]


def load_corpus() -> dict[str, Any]:
    """读取语料库；文件不存在或损坏时返回空结构。"""
    with _LOCK:
        return _load_raw()


def add_example(
    *,
    doc_type: str,
    before: str,
    after: str,
    source: str = "manual",
    status: str = "active",
) -> dict[str, Any]:
    """新增改前→改后语料样例。"""
    dt = str(doc_type or "").strip()
    bf = str(before or "").strip()
    af = str(after or "").strip()
    if not dt:
        raise ValueError("doc_type 不能为空")
    if not bf or not af:
        raise ValueError("before 与 after 均不能为空")
    if status not in {"active", "pending", "archived"}:
        raise ValueError("status 必须是 active / pending / archived")
    with _LOCK:
        data = _load_raw()
        _push_snapshot(data, "add_example")
        item = {
            "id": _new_id("ex"),
            "doc_type": dt,
            "before": bf,
            "after": af,
            "source": str(source or "manual"),
            "status": status,
            "created_at": _now(),
        }
        data["examples"].append(item)
        _save(data)
        return copy.deepcopy(item)


def add_rule(
    *,
    name: str,
    kind: str,
    pattern: str,
    advice: str = "",
    weight: float = 1.0,
    doc_types: list[str] | None = None,
    enabled: bool = True,
) -> dict[str, Any]:
    """新增自定义禁用（ban）或偏好（prefer）规则。"""
    nm = str(name or "").strip()
    kd = str(kind or "").strip().lower()
    if not nm:
        raise ValueError("name 不能为空")
    if kd not in {"ban", "prefer"}:
        raise ValueError("kind 必须是 ban 或 prefer")
    pat = str(pattern or "")
    if not pat:
        raise ValueError("pattern 不能为空")
    if len(pat) > 200:
        raise ValueError("规则 pattern 长度不能超过 200 字符")
    if kd == "ban":
        try:
            re.compile(pat)
        except re.error:
            pat = re.escape(pat)
    with _LOCK:
        data = _load_raw()
        _push_snapshot(data, "add_rule")
        item = {
            "id": _new_id("rule"),
            "name": nm,
            "kind": kd,
            "pattern": pat,
            "advice": str(advice or ""),
            "weight": float(weight),
            "doc_types": [str(x) for x in (doc_types or [])],
            "enabled": bool(enabled),
            "created_at": _now(),
        }
        data["custom_rules"].append(item)
        _save(data)
        return copy.deepcopy(item)


def add_exemplar(*, name: str, doc_type: str, text: str) -> dict[str, Any]:
    """录入优秀范文并自动提取句长、段落数、高频动作动词与结构概要。"""
    nm = str(name or "").strip()
    dt = str(doc_type or "").strip()
    body = str(text or "").strip()
    if not nm or not dt or not body:
        raise ValueError("name、doc_type、text 均不能为空")

    sents = [s.strip() for s in _SENT_SPLIT_RE.split(body) if s.strip()]
    sent_lens = [len(_HANZI_RE.findall(s)) for s in sents]
    sent_lens = [n for n in sent_lens if n > 0]
    avg_sent_len = round(sum(sent_lens) / len(sent_lens), 2) if sent_lens else 0.0

    paras = [p.strip() for p in _PARA_SPLIT_RE.split(body) if p.strip()]
    para_count = len(paras)
    para_lens = [len(_HANZI_RE.findall(p)) for p in paras]
    preferred_verbs = [v for v in COMMON_ACTION_VERBS if v in body]
    lens_preview = "、".join(str(n) for n in para_lens[:12])
    if len(para_lens) > 12:
        lens_preview += "…"
    structure_notes = f"共{para_count}段，各段汉字数：{lens_preview or '0'}"

    with _LOCK:
        data = _load_raw()
        _push_snapshot(data, "add_exemplar")
        item = {
            "id": _new_id("prof"),
            "name": nm,
            "doc_type": dt,
            "avg_sent_len": avg_sent_len,
            "para_count": para_count,
            "preferred_verbs": preferred_verbs,
            "structure_notes": structure_notes,
            "created_at": _now(),
        }
        data["style_profiles"].append(item)
        _save(data)
        return copy.deepcopy(item)


def review_example(example_id: str, status: str) -> dict[str, Any]:
    """审核语料样例状态：active / pending / archived。"""
    st = str(status or "").strip().lower()
    if st not in {"active", "pending", "archived"}:
        raise ValueError("status 必须是 active / pending / archived")
    with _LOCK:
        data = _load_raw()
        target = None
        for ex in data["examples"]:
            if isinstance(ex, dict) and ex.get("id") == example_id:
                target = ex
                break
        if target is None:
            raise KeyError(f"未找到样例: {example_id}")
        _push_snapshot(data, f"review_example:{st}")
        target["status"] = st
        _save(data)
        return copy.deepcopy(target)


def toggle_rule(rule_id: str, enabled: bool) -> dict[str, Any]:
    """启用/停用自定义规则。"""
    with _LOCK:
        data = _load_raw()
        target = None
        for rule in data["custom_rules"]:
            if isinstance(rule, dict) and rule.get("id") == rule_id:
                target = rule
                break
        if target is None:
            raise KeyError(f"未找到规则: {rule_id}")
        _push_snapshot(data, f"toggle_rule:{bool(enabled)}")
        target["enabled"] = bool(enabled)
        _save(data)
        return copy.deepcopy(target)


def rollback_snapshot(snapshot_id: str) -> dict[str, Any]:
    """回滚到指定快照中的样例、规则与范文画像。"""
    with _LOCK:
        data = _load_raw()
        snap = None
        for item in data["snapshots"]:
            if isinstance(item, dict) and item.get("id") == snapshot_id:
                snap = item
                break
        if snap is None:
            raise KeyError(f"未找到快照: {snapshot_id}")
        data["examples"] = copy.deepcopy(snap.get("examples") or [])
        data["custom_rules"] = copy.deepcopy(snap.get("custom_rules") or [])
        data["style_profiles"] = copy.deepcopy(snap.get("style_profiles") or [])
        _save(data)
        return copy.deepcopy(data)


def _hanzi_bigrams(text: str) -> set[str]:
    out: set[str] = set()
    for chunk in re.findall(r"[\u4e00-\u9fff]+", str(text or "")):
        for i in range(len(chunk) - 1):
            out.add(chunk[i:i + 2])
    return out


def select_dynamic_examples(
    text: str, doc_type: str, top_k: int = 4
) -> list[dict[str, Any]]:
    """从 active 样例中按文书类型匹配（+3）与中文 bigram 重合数动态选 Top-K。"""
    k = max(0, int(top_k))
    if k == 0:
        return []
    dt = str(doc_type or "").strip().lower()
    text_bg = _hanzi_bigrams(text)
    with _LOCK:
        data = _load_raw()
    scored: list[tuple[float, int, dict[str, Any]]] = []
    for idx, ex in enumerate(data.get("examples") or []):
        if not isinstance(ex, dict) or ex.get("status") != "active":
            continue
        ex_dt = str(ex.get("doc_type") or "").strip().lower()
        score = 3.0 if ex_dt == dt else 0.0
        ex_bg = _hanzi_bigrams(f"{ex.get('before') or ''}{ex.get('after') or ''}")
        score += float(len(text_bg & ex_bg))
        item = copy.deepcopy(ex)
        item["score"] = round(score, 2)
        scored.append((score, idx, item))
    scored.sort(key=lambda x: (-x[0], x[1]))
    return [it for _score, _idx, it in scored[:k]]
