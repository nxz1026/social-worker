"""活动现场速记存储（_notes/field_notes.yaml）。

一线社工在活动现场通过飞书（文字/语音转文字）或 Web 随手记录的一手事实：
- 并发安全：复用 engine.ylock 原子合并写入；
- 写作反哺：格式化为高优先级「一线现场记录」，注入 LLM Prompt 提升真实感与去 AI 味。
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import yaml

from . import ylock as _ylock

FIELD_NOTES_REL = Path("_notes") / "field_notes.yaml"
_TZ = timezone(timedelta(hours=8))


def field_notes_path(act_dir: Path) -> Path:
    return Path(act_dir) / FIELD_NOTES_REL


def read_field_notes(act_dir: Path) -> list[dict[str, Any]]:
    """读取活动全部现场速记条目（按时间顺序）。"""
    p = field_notes_path(act_dir)
    if not p.is_file():
        return []
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
    except Exception:
        return []
    if not isinstance(raw, dict):
        return []
    items = raw.get("notes")
    if not isinstance(items, list):
        return []
    return [x for x in items if isinstance(x, dict) and str(x.get("text") or "").strip()]


def append_field_note(
    act_dir: Path,
    text: str,
    *,
    author: str = "",
    source: str = "feishu_text",
    tag: str = "",
) -> dict[str, Any]:
    """追加一条现场速记（加活动目录锁，避免并发覆盖）。"""
    clean = str(text or "").strip()
    if not clean:
        raise ValueError("现场速记内容不能为空")

    entry = {
        "id": uuid.uuid4().hex[:10],
        "ts": datetime.now(_TZ).isoformat(timespec="seconds"),
        "author": str(author or "").strip(),
        "source": str(source or "feishu_text").strip(),
        "tag": str(tag or "").strip(),
        "text": clean,
    }
    p = field_notes_path(act_dir)
    p.parent.mkdir(parents=True, exist_ok=True)

    def _mutate(data: dict) -> dict:
        notes = data.get("notes")
        if not isinstance(notes, list):
            notes = []
        notes.append(entry)
        data["notes"] = notes
        return data

    _ylock.update_yaml(p, _mutate, lock_dir=Path(act_dir))
    return entry


def format_field_notes_for_prompt(act_dir: Path, max_chars: int = 1800) -> str:
    """将现场速记整理为可注入 LLM Prompt 的一手事实摘要。"""
    notes = read_field_notes(act_dir)
    if not notes:
        return ""
    lines: list[str] = []
    total = 0
    for item in notes:
        ts = str(item.get("ts") or "")[:16].replace("T", " ")
        src_map = {"feishu_voice": "语音速记", "feishu_text": "现场文字", "web": "工作台记录"}
        src = src_map.get(str(item.get("source") or ""), "现场记录")
        author = str(item.get("author") or "").strip()
        prefix = f"[{ts} {src}" + (f"·{author}" if author else "") + "] "
        line = f"- {prefix}{str(item['text']).strip()}"
        if total + len(line) > max_chars:
            break
        lines.append(line)
        total += len(line)
    return "\n".join(lines)
