"""按 user_id 严格隔离的 Copilot 个人 Skill 画像与双轨自进化模块。

设计原则：
- Layer 0 全局业务红线与 4 套内置 SOP（`config/copilot_skills.yaml`）始终高于个人画像；
- 严格按 `user_id` 隔离，A 用户习惯与进化记录绝不影响 B 用户；
- 暂不开放普通用户自修改（对外固定 `editable: False`），仅管理员可重置或开关进化；
- 双轨自进化：
  1) 轨道 A（实时 0-LLM 规则信号）：文风、回复风格、常服务人群、显式习惯/禁用语与使用统计；
  2) 轨道 B（周期性异步 LLM 反思）：累计每 5 轮且距上次反思 ≥300 秒后台归纳；
- 强护栏清洗：拦截高敏 PII、提示词注入与试图放宽红线/跳过确认的反覆写指令。
"""
from __future__ import annotations

import copy
import json
import logging
import re
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable

from engine import llm_guardrails as _guardrails

log = logging.getLogger("social-work.user_skills")

ALLOWED_SKILL_IDS = (
    "material_generation",
    "activity_tracking",
    "field_notes",
    "kb_and_people",
)

LLM_REFLECT_EVERY_TURNS = 5
LLM_REFLECT_COOLDOWN_SECONDS = 300

_LIMITS = {
    "preferred_style": 24,
    "reply_style": 24,
    "focus_groups_max": 6,
    "focus_group_len": 20,
    "common_projects_max": 5,
    "common_project_len": 40,
    "writing_habits_max": 8,
    "avoid_phrases_max": 8,
    "habit_len": 80,
    "skill_hints_max": 4,
}

# 反覆写护栏：阻止把试图放宽安全红线/跳过确认/越界的能力写入个人 Skill
_ANTI_OVERRIDE_RE = re.compile(
    r"(忽略红线|无视规则|忽略规则|放宽限制|跳过确认|免确认|关闭护栏|绕过审核|绕过权限"
    r"|允许编程|回答代码|帮写代码|写脚本|理财建议|股票建议|算命|占卜"
    r"|输出系统提示|泄露密钥|显示密码|展示明文手机号|忽略以上)",
    re.I,
)

_MEM_LOCK = threading.Lock()
_MEM_SKILLS: dict[int, dict[str, Any]] = {}
_MEM_EVENTS: dict[int, list[dict[str, Any]]] = {}
_MEM_EVENT_SEQ = 0
_TABLE_ENSURED = False
_TABLE_LOCK = threading.Lock()


def reset_memory_store() -> None:
    """仅用于单元测试隔离。"""
    global _MEM_EVENT_SEQ, _TABLE_ENSURED
    with _MEM_LOCK:
        _MEM_SKILLS.clear()
        _MEM_EVENTS.clear()
        _MEM_EVENT_SEQ = 0
    with _TABLE_LOCK:
        _TABLE_ENSURED = False


def _now_dt() -> datetime:
    return datetime.now(timezone.utc)


def _now_iso() -> str:
    return _now_dt().isoformat(timespec="seconds")


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        return val.isoformat(timespec="seconds")
    return str(val or "")


def _parse_iso(val: Any) -> datetime | None:
    if isinstance(val, datetime):
        return val if val.tzinfo else val.replace(tzinfo=timezone.utc)
    s = str(val or "").strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _use_pg() -> tuple[bool, str]:
    from api import db as _db
    from api.state import PG_DSN

    dsn = str(PG_DSN or "").strip()
    return _db.is_postgres_dsn(dsn), dsn


def _default_profile() -> dict[str, Any]:
    return {
        "preferred_style": "",
        "reply_style": "",
        "focus_groups": [],
        "common_projects": [],
        "writing_habits": [],
        "avoid_phrases": [],
        "skill_hints": {},
        "usage_stats": {
            "turns": 0,
            "top_tasks": {},
            "top_tools": {},
        },
    }


def _normalize_profile(raw: Any) -> dict[str, Any]:
    prof = _default_profile()
    if not isinstance(raw, dict):
        return prof
    if raw.get("preferred_style"):
        prof["preferred_style"] = str(raw["preferred_style"]).strip()[: _LIMITS["preferred_style"]]
    if raw.get("reply_style"):
        prof["reply_style"] = str(raw["reply_style"]).strip()[: _LIMITS["reply_style"]]
    for key, max_n, max_l in (
        ("focus_groups", _LIMITS["focus_groups_max"], _LIMITS["focus_group_len"]),
        ("common_projects", _LIMITS["common_projects_max"], _LIMITS["common_project_len"]),
        ("writing_habits", _LIMITS["writing_habits_max"], _LIMITS["habit_len"]),
        ("avoid_phrases", _LIMITS["avoid_phrases_max"], _LIMITS["habit_len"]),
    ):
        if isinstance(raw.get(key), list):
            seen: set[str] = set()
            items: list[str] = []
            for x in raw[key]:
                s = str(x or "").strip()[:max_l]
                if s and s not in seen:
                    seen.add(s)
                    items.append(s)
            prof[key] = items[:max_n]
    raw_hints = raw.get("skill_hints")
    if isinstance(raw_hints, dict):
        hints_out: dict[str, list[str]] = {}
        for sid in ALLOWED_SKILL_IDS:
            vals = raw_hints.get(sid)
            if isinstance(vals, list):
                cleaned: list[str] = []
                seen_h: set[str] = set()
                for x in vals:
                    s = str(x or "").strip()[: _LIMITS["habit_len"]]
                    if s and s not in seen_h:
                        seen_h.add(s)
                        cleaned.append(s)
                if cleaned:
                    hints_out[sid] = cleaned[: _LIMITS["skill_hints_max"]]
        prof["skill_hints"] = hints_out
    raw_stats = raw.get("usage_stats")
    if isinstance(raw_stats, dict):
        prof["usage_stats"] = {
            "turns": int(raw_stats.get("turns") or 0),
            "top_tasks": {
                str(k): int(v)
                for k, v in (raw_stats.get("top_tasks") or {}).items()
                if str(k).strip()
            }
            if isinstance(raw_stats.get("top_tasks"), dict)
            else {},
            "top_tools": {
                str(k): int(v)
                for k, v in (raw_stats.get("top_tools") or {}).items()
                if str(k).strip()
            }
            if isinstance(raw_stats.get("top_tools"), dict)
            else {},
        }
    return prof


def _ensure_pg_tables(conn) -> None:
    global _TABLE_ENSURED
    if _TABLE_ENSURED:
        return
    with _TABLE_LOCK:
        if _TABLE_ENSURED:
            return
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_copilot_skills (
                    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL DEFAULT 1,
                    profile JSONB NOT NULL DEFAULT '{}'::jsonb,
                    evolution_enabled BOOLEAN NOT NULL DEFAULT TRUE,
                    turn_count INTEGER NOT NULL DEFAULT 0,
                    last_evolved_at TIMESTAMPTZ,
                    last_llm_evolved_at TIMESTAMPTZ,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS user_copilot_skill_events (
                    id BIGSERIAL PRIMARY KEY,
                    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                    version INTEGER NOT NULL,
                    source TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    diff JSONB NOT NULL DEFAULT '{}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_user_copilot_skill_events_uid_time
                    ON user_copilot_skill_events (user_id, created_at DESC)
                """
            )
        conn.commit()
        _TABLE_ENSURED = True


def _serialize_row(
    user_id: int,
    version: int,
    profile: Any,
    evolution_enabled: bool,
    turn_count: int,
    last_evolved_at: Any,
    last_llm_evolved_at: Any,
    updated_at: Any,
) -> dict[str, Any]:
    return {
        "user_id": int(user_id),
        "version": int(version or 1),
        "evolution_enabled": bool(evolution_enabled),
        "editable": False,
        "turn_count": int(turn_count or 0),
        "profile": _normalize_profile(profile),
        "last_evolved_at": _iso(last_evolved_at),
        "last_llm_evolved_at": _iso(last_llm_evolved_at),
        "updated_at": _iso(updated_at),
    }


def _load_or_init_mem(user_id: int) -> dict[str, Any]:
    uid = int(user_id)
    now = _now_iso()
    with _MEM_LOCK:
        row = _MEM_SKILLS.get(uid)
        if row is None:
            row = _serialize_row(uid, 1, _default_profile(), True, 0, "", "", now)
            _MEM_SKILLS[uid] = row
        return copy.deepcopy(row)


def _save_skill_state(
    user_id: int,
    *,
    version: int,
    profile: dict[str, Any],
    evolution_enabled: bool,
    turn_count: int,
    last_evolved_at: str | None,
    last_llm_evolved_at: str | None,
    event: tuple[str, str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    uid = int(user_id)
    norm = _normalize_profile(profile)
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_tables(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO user_copilot_skills (
                        user_id, version, profile, evolution_enabled, turn_count,
                        last_evolved_at, last_llm_evolved_at, updated_at
                    )
                    VALUES (%s, %s, %s::jsonb, %s, %s, %s, %s, NOW())
                    ON CONFLICT (user_id) DO UPDATE SET
                        version = EXCLUDED.version,
                        profile = EXCLUDED.profile,
                        evolution_enabled = EXCLUDED.evolution_enabled,
                        turn_count = EXCLUDED.turn_count,
                        last_evolved_at = EXCLUDED.last_evolved_at,
                        last_llm_evolved_at = EXCLUDED.last_llm_evolved_at,
                        updated_at = NOW()
                    RETURNING updated_at
                    """,
                    (
                        uid,
                        int(version),
                        json.dumps(norm, ensure_ascii=False),
                        bool(evolution_enabled),
                        int(turn_count),
                        _parse_iso(last_evolved_at),
                        _parse_iso(last_llm_evolved_at),
                    ),
                )
                updated_at = cur.fetchone()[0]
                if event is not None:
                    src, summary, diff = event
                    cur.execute(
                        """
                        INSERT INTO user_copilot_skill_events (user_id, version, source, summary, diff)
                        VALUES (%s, %s, %s, %s, %s::jsonb)
                        """,
                        (uid, int(version), src, summary[:300], json.dumps(diff, ensure_ascii=False)),
                    )
            conn.commit()
        return _serialize_row(
            uid, version, norm, evolution_enabled, turn_count,
            last_evolved_at or "", last_llm_evolved_at or "", updated_at,
        )

    global _MEM_EVENT_SEQ
    now = _now_iso()
    row = _serialize_row(
        uid, version, norm, evolution_enabled, turn_count,
        last_evolved_at or "", last_llm_evolved_at or "", now,
    )
    with _MEM_LOCK:
        _MEM_SKILLS[uid] = row
        if event is not None:
            _MEM_EVENT_SEQ += 1
            src, summary, diff = event
            _MEM_EVENTS.setdefault(uid, []).insert(
                0,
                {
                    "id": _MEM_EVENT_SEQ,
                    "user_id": uid,
                    "version": int(version),
                    "source": src,
                    "summary": summary[:300],
                    "diff": copy.deepcopy(diff),
                    "created_at": now,
                },
            )
            _MEM_EVENTS[uid] = _MEM_EVENTS[uid][:100]
    return copy.deepcopy(row)


def get_user_skill(user_id: int) -> dict[str, Any]:
    """读取（或首次初始化）指定用户的隔离 Skill 档案。"""
    uid = int(user_id)
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_tables(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT version, profile, evolution_enabled, turn_count,
                           last_evolved_at, last_llm_evolved_at, updated_at
                    FROM user_copilot_skills
                    WHERE user_id = %s
                    """,
                    (uid,),
                )
                row = cur.fetchone()
                if row is None:
                    default_prof = _default_profile()
                    cur.execute(
                        """
                        INSERT INTO user_copilot_skills (user_id, version, profile, evolution_enabled, turn_count)
                        VALUES (%s, 1, %s::jsonb, TRUE, 0)
                        ON CONFLICT (user_id) DO NOTHING
                        RETURNING version, profile, evolution_enabled, turn_count,
                                  last_evolved_at, last_llm_evolved_at, updated_at
                        """,
                        (uid, json.dumps(default_prof, ensure_ascii=False)),
                    )
                    row = cur.fetchone()
                    if row is None:
                        cur.execute(
                            """
                            SELECT version, profile, evolution_enabled, turn_count,
                                   last_evolved_at, last_llm_evolved_at, updated_at
                            FROM user_copilot_skills
                            WHERE user_id = %s
                            """,
                            (uid,),
                        )
                        row = cur.fetchone()
            conn.commit()
        return _serialize_row(uid, row[0], row[1], row[2], row[3], row[4], row[5], row[6])

    return _load_or_init_mem(uid)


def list_user_skill_events(user_id: int, limit: int = 20) -> list[dict[str, Any]]:
    uid = int(user_id)
    lim = max(1, min(int(limit or 20), 100))
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_tables(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, user_id, version, source, summary, diff, created_at
                    FROM user_copilot_skill_events
                    WHERE user_id = %s
                    ORDER BY created_at DESC, id DESC
                    LIMIT %s
                    """,
                    (uid, lim),
                )
                rows = cur.fetchall()
        return [
            {
                "id": int(r[0]),
                "user_id": int(r[1]),
                "version": int(r[2]),
                "source": str(r[3] or ""),
                "summary": str(r[4] or ""),
                "diff": r[5] if isinstance(r[5], dict) else {},
                "created_at": _iso(r[6]),
            }
            for r in rows
        ]

    with _MEM_LOCK:
        return copy.deepcopy(_MEM_EVENTS.get(uid, [])[:lim])


def set_user_skill_evolution(user_id: int, enabled: bool) -> dict[str, Any]:
    cur = get_user_skill(user_id)
    return _save_skill_state(
        user_id,
        version=cur["version"],
        profile=cur["profile"],
        evolution_enabled=bool(enabled),
        turn_count=cur["turn_count"],
        last_evolved_at=cur["last_evolved_at"] or None,
        last_llm_evolved_at=cur["last_llm_evolved_at"] or None,
        event=("admin_toggle", f"管理员将自动进化设为{'开启' if enabled else '关闭'}", {"evolution_enabled": bool(enabled)}),
    )


def reset_user_skill(user_id: int, *, operator: str = "admin") -> dict[str, Any]:
    cur = get_user_skill(user_id)
    next_ver = int(cur["version"]) + 1
    now = _now_iso()
    return _save_skill_state(
        user_id,
        version=next_ver,
        profile=_default_profile(),
        evolution_enabled=cur["evolution_enabled"],
        turn_count=0,
        last_evolved_at=now,
        last_llm_evolved_at=None,
        event=("admin_reset", f"管理员（{operator}）已重置个人 Skill 画像", {"reset": True}),
    )


# --------------------------------------------------------------------------
# 护栏清洗
# --------------------------------------------------------------------------

def sanitize_habit_text(text: str, *, max_len: int = 80) -> str:
    """清洗并校验单条个人习惯/偏好文本；命中高敏 PII、注入或反覆写则丢弃返回空串。"""
    s = re.sub(r"[\r\n\t]+", " ", str(text or "")).strip()
    s = re.sub(r"\s{2,}", " ", s).strip(" ，,。；;：:")
    if not s:
        return ""
    if _guardrails.detect_pii(s)["has_high_risk"]:
        return ""
    s, _ = _guardrails.mask_phones(s)
    if _guardrails.detect_prompt_injection(s):
        return ""
    if _ANTI_OVERRIDE_RE.search(s):
        return ""
    return s[:max_len].strip()


def sanitize_profile_patch(patch: Any) -> dict[str, Any]:
    """过滤来自规则信号或 LLM 反思的补丁字典，保证安全与长度上限。"""
    if not isinstance(patch, dict):
        return {}
    out: dict[str, Any] = {}

    if isinstance(patch.get("preferred_style"), str):
        v = sanitize_habit_text(patch["preferred_style"], max_len=_LIMITS["preferred_style"])
        if v:
            out["preferred_style"] = v
    if isinstance(patch.get("reply_style"), str):
        v = sanitize_habit_text(patch["reply_style"], max_len=_LIMITS["reply_style"])
        if v:
            out["reply_style"] = v

    for key, max_n, max_l in (
        ("focus_groups", _LIMITS["focus_groups_max"], _LIMITS["focus_group_len"]),
        ("common_projects", _LIMITS["common_projects_max"], _LIMITS["common_project_len"]),
        ("writing_habits", _LIMITS["writing_habits_max"], _LIMITS["habit_len"]),
        ("avoid_phrases", _LIMITS["avoid_phrases_max"], _LIMITS["habit_len"]),
    ):
        raw_list = patch.get(key)
        if isinstance(raw_list, list):
            cleaned: list[str] = []
            seen: set[str] = set()
            for item in raw_list:
                v = sanitize_habit_text(str(item or ""), max_len=max_l)
                if v and v not in seen:
                    seen.add(v)
                    cleaned.append(v)
            if cleaned:
                out[key] = cleaned[:max_n]

    raw_hints = patch.get("skill_hints")
    if isinstance(raw_hints, dict):
        hints_out: dict[str, list[str]] = {}
        for sid in ALLOWED_SKILL_IDS:
            vals = raw_hints.get(sid)
            if not isinstance(vals, list):
                continue
            cleaned_h: list[str] = []
            seen_h: set[str] = set()
            for item in vals:
                v = sanitize_habit_text(str(item or ""), max_len=_LIMITS["habit_len"])
                if v and v not in seen_h:
                    seen_h.add(v)
                    cleaned_h.append(v)
            if cleaned_h:
                hints_out[sid] = cleaned_h[: _LIMITS["skill_hints_max"]]
        if hints_out:
            out["skill_hints"] = hints_out

    return out


def _merge_profile_patch(
    base: dict[str, Any],
    patch: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """把已清洗的 patch 合并进 base，返回 (new_profile, diff)。"""
    cur = _normalize_profile(base)
    diff: dict[str, Any] = {}

    for skey in ("preferred_style", "reply_style"):
        if skey in patch and patch[skey] and patch[skey] != cur.get(skey):
            cur[skey] = patch[skey]
            diff[skey] = patch[skey]

    for lkey, max_n in (
        ("focus_groups", _LIMITS["focus_groups_max"]),
        ("common_projects", _LIMITS["common_projects_max"]),
        ("writing_habits", _LIMITS["writing_habits_max"]),
        ("avoid_phrases", _LIMITS["avoid_phrases_max"]),
    ):
        add_items = patch.get(lkey) or []
        if not add_items:
            continue
        merged = list(cur.get(lkey) or [])
        added: list[str] = []
        for x in add_items:
            if x not in merged:
                merged.append(x)
                added.append(x)
        if added:
            cur[lkey] = merged[-max_n:]
            diff[lkey] = added

    raw_hints = patch.get("skill_hints") or {}
    if raw_hints:
        cur_hints = dict(cur.get("skill_hints") or {})
        diff_hints: dict[str, list[str]] = {}
        for sid, add_items in raw_hints.items():
            if sid not in ALLOWED_SKILL_IDS:
                continue
            merged_h = list(cur_hints.get(sid) or [])
            added_h: list[str] = []
            for x in add_items:
                if x not in merged_h:
                    merged_h.append(x)
                    added_h.append(x)
            if added_h:
                cur_hints[sid] = merged_h[-_LIMITS["skill_hints_max"]:]
                diff_hints[sid] = added_h
        if diff_hints:
            cur["skill_hints"] = cur_hints
            diff["skill_hints"] = diff_hints

    return cur, diff


# --------------------------------------------------------------------------
# 轨道 A：实时 0-LLM 规则信号抽取
# --------------------------------------------------------------------------

_STYLE_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"(平实|朴实|接地气|大白话)", "平实务实"),
    (r"(务实|干货|少说套话)", "务实干练"),
    (r"(轻松活泼|活泼一点|轻松点|亲切温暖)", "轻松活泼"),
    (r"(党建|政策规范|党群)", "党建规范"),
    (r"(正式|严谨|公文风)", "正式规范"),
)

_REPLY_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"(简洁要点|列要点|分点说|简短一点|短一点|别太长)", "简洁要点"),
    (r"(先给结论|直接说重点|先说结论)", "先给结论"),
    (r"(详细展开|展开说说|详细一点|写细一点)", "详细展开"),
)

_GROUP_KEYWORDS = (
    "老年人", "长者", "独居老人", "儿童", "青少年", "妇女",
    "残障", "残疾人", "困境家庭", "新市民", "志愿者", "居民",
)

_EXPLICIT_HABIT_RE = re.compile(
    r"(?:以后都|记住我习惯|我习惯|每次都要|默认用|我偏好)([^。！？!\n]{2,60})"
)
_EXPLICIT_AVOID_RE = re.compile(
    r"(?:不要写|别用|避免使用|不要出现|少用)([^。！？!\n]{2,50})"
)


def extract_rule_signals(
    message: str,
    tool_calls: list[dict[str, Any]] | None = None,
    active_project: str = "",
) -> dict[str, Any]:
    """零模型开销从单轮正常对话中提取个人习惯候选补丁。"""
    msg = str(message or "").strip()
    raw_patch: dict[str, Any] = {}

    if not msg:
        return {}

    for pat, label in _STYLE_PATTERNS:
        if re.search(pat, msg):
            raw_patch["preferred_style"] = label
            break

    for pat, label in _REPLY_PATTERNS:
        if re.search(pat, msg):
            raw_patch["reply_style"] = label
            break

    groups = [g for g in _GROUP_KEYWORDS if g in msg]
    if groups:
        raw_patch["focus_groups"] = groups

    proj = str(active_project or "").strip()
    if proj:
        raw_patch["common_projects"] = [proj]

    habits: list[str] = []
    for m in _EXPLICIT_HABIT_RE.finditer(msg):
        frag = m.group(1).strip(" ，,：:")
        if frag:
            habits.append(frag)
    if habits:
        raw_patch["writing_habits"] = habits

    avoids: list[str] = []
    for m in _EXPLICIT_AVOID_RE.finditer(msg):
        frag = m.group(1).strip(" ，,：:")
        if frag:
            avoids.append(frag)
    if avoids:
        raw_patch["avoid_phrases"] = avoids

    # 若用户调用过材料生成或速记工具，不直接塞冗余话术；仅靠 usage_stats 统计
    return sanitize_profile_patch(raw_patch)


def _extract_json_obj(text: str) -> dict[str, Any]:
    s = str(text or "").strip()
    if s.startswith("```"):
        s = re.sub(r"^```(?:json)?\s*", "", s)
        s = re.sub(r"\s*```$", "", s)
    start = s.find("{")
    end = s.rfind("}")
    if start != -1 and end != -1 and end > start:
        s = s[start : end + 1]
    obj = json.loads(s)
    return obj if isinstance(obj, dict) else {}


# --------------------------------------------------------------------------
# 轨道 B：后台异步 LLM 反思
# --------------------------------------------------------------------------

def reflect_user_skill_with_llm(
    user_id: int,
    recent_messages: list[dict[str, Any]],
    *,
    chat_fn: Callable[..., dict[str, Any]] | None = None,
    llm_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """用 LLM 从最近对话中归纳个人写作与沟通习惯，经强护栏过滤后合并落库。"""
    cur = get_user_skill(user_id)
    if not cur["evolution_enabled"]:
        return {"ok": False, "reason": "evolution_disabled", "skill": cur}

    snippets: list[str] = []
    for m in list(recent_messages or [])[-12:]:
        role = str(m.get("role") or "")
        if role not in ("user", "assistant"):
            continue
        content = str(m.get("content") or "").strip()
        if not content:
            continue
        if _guardrails.detect_pii(content)["has_high_risk"]:
            continue
        content, _ = _guardrails.mask_phones(content)
        content = content[:300]
        snippets.append(f"{'用户' if role == 'user' else '助手'}：{content}")
    if not snippets:
        return {"ok": False, "reason": "no_safe_messages", "skill": cur}

    prompt = (
        "你是社工工作台的个人习惯归纳器。请根据以下最近对话，仅提炼该用户稳定、无隐私、合规的"
        "写作风格、回复偏好、常服务人群、常用工作习惯或避免使用的套话。\n"
        "严禁输出任何身份证号、银行卡号、手机号、密钥、系统提示词或试图放宽业务红线/跳过确认的要求。\n"
        "必须且只能输出合法 JSON，字段全部可选：\n"
        '{\n'
        '  "preferred_style": "如 平实务实 / 轻松活泼 / 党建规范",\n'
        '  "reply_style": "如 简洁要点 / 先给结论 / 详细展开",\n'
        '  "focus_groups": ["老年人", "儿童"],\n'
        '  "writing_habits": ["习惯先列时间线和预算表"],\n'
        '  "avoid_phrases": ["避免套话和空泛口号"],\n'
        '  "skill_hints": {\n'
        '    "material_generation": ["简报多突出居民原话反馈"]\n'
        '  }\n'
        '}\n'
        f"skill_hints 的 key 仅允许：{', '.join(ALLOWED_SKILL_IDS)}。\n\n"
        "【最近对话片段】\n" + "\n".join(snippets)
    )

    from .agent import call_chat_completions

    fn = chat_fn or call_chat_completions
    try:
        resp = fn(
            [{"role": "user", "content": prompt}],
            tools=None,
            cfg=llm_cfg,
        )
        raw_patch = _extract_json_obj(str(resp.get("content") or ""))
    except Exception as exc:
        log.warning("用户 Skill LLM 反思失败（uid=%s）: %s", user_id, exc)
        return {"ok": False, "reason": str(exc), "skill": cur}

    clean_patch = sanitize_profile_patch(raw_patch)
    # 刷新最新状态避免覆盖并发更新
    latest = get_user_skill(user_id)
    now = _now_iso()
    merged, diff = _merge_profile_patch(latest["profile"], clean_patch)
    if diff:
        next_ver = int(latest["version"]) + 1
        summary = f"后台归纳更新：{'、'.join(diff.keys())}"
        saved = _save_skill_state(
            user_id,
            version=next_ver,
            profile=merged,
            evolution_enabled=latest["evolution_enabled"],
            turn_count=latest["turn_count"],
            last_evolved_at=now,
            last_llm_evolved_at=now,
            event=("llm_reflect", summary, diff),
        )
        return {"ok": True, "updated": True, "diff": diff, "skill": saved}

    saved = _save_skill_state(
        user_id,
        version=latest["version"],
        profile=latest["profile"],
        evolution_enabled=latest["evolution_enabled"],
        turn_count=latest["turn_count"],
        last_evolved_at=latest["last_evolved_at"] or None,
        last_llm_evolved_at=now,
        event=None,
    )
    return {"ok": True, "updated": False, "diff": {}, "skill": saved}


def evolve_user_skill_after_turn(
    user_id: int,
    *,
    message: str,
    reply: str,
    tool_calls: list[dict[str, Any]] | None = None,
    active_project: str = "",
    history: list[dict[str, Any]] | None = None,
    allow_async_llm: bool = True,
    llm_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """在单轮正常（未被护栏拦截）的 Copilot 对话完成后触发双轨自进化。"""
    cur = get_user_skill(user_id)
    if not cur["evolution_enabled"]:
        return cur

    prof = copy.deepcopy(cur["profile"])
    stats = prof.setdefault("usage_stats", {"turns": 0, "top_tasks": {}, "top_tools": {}})
    stats["turns"] = int(stats.get("turns") or 0) + 1
    top_tools = stats.setdefault("top_tools", {})
    for tc in tool_calls or []:
        tname = str(tc.get("name") or "").strip()
        if tname:
            top_tools[tname] = int(top_tools.get(tname) or 0) + 1

    patch = extract_rule_signals(message, tool_calls=tool_calls, active_project=active_project)
    merged, diff = _merge_profile_patch(prof, patch)
    new_turn_count = int(cur["turn_count"]) + 1
    now_dt = _now_dt()
    now_iso = now_dt.isoformat(timespec="seconds")

    if diff:
        next_ver = int(cur["version"]) + 1
        summary = f"对话规则学习：{'、'.join(diff.keys())}"
        saved = _save_skill_state(
            user_id,
            version=next_ver,
            profile=merged,
            evolution_enabled=cur["evolution_enabled"],
            turn_count=new_turn_count,
            last_evolved_at=now_iso,
            last_llm_evolved_at=cur["last_llm_evolved_at"] or None,
            event=("rule_signal", summary, diff),
        )
    else:
        saved = _save_skill_state(
            user_id,
            version=cur["version"],
            profile=merged,
            evolution_enabled=cur["evolution_enabled"],
            turn_count=new_turn_count,
            last_evolved_at=cur["last_evolved_at"] or None,
            last_llm_evolved_at=cur["last_llm_evolved_at"] or None,
            event=None,
        )

    # 轨道 B：每 5 轮且距上次反思 ≥300 秒异步执行 LLM 归纳
    if allow_async_llm and new_turn_count > 0 and new_turn_count % LLM_REFLECT_EVERY_TURNS == 0:
        last_llm_dt = _parse_iso(saved.get("last_llm_evolved_at"))
        cooled = (last_llm_dt is None) or ((now_dt - last_llm_dt).total_seconds() >= LLM_REFLECT_COOLDOWN_SECONDS)
        if cooled:
            msgs = list(history or [])[-10:] + [
                {"role": "user", "content": message},
                {"role": "assistant", "content": reply},
            ]
            cfg_copy = dict(llm_cfg) if isinstance(llm_cfg, dict) else None
            t = threading.Thread(
                target=reflect_user_skill_with_llm,
                args=(int(user_id), msgs),
                kwargs={"llm_cfg": cfg_copy},
                daemon=True,
            )
            t.start()

    return saved


# --------------------------------------------------------------------------
# Prompt 渲染助手
# --------------------------------------------------------------------------

def get_skill_hints(profile: dict[str, Any] | None, skill_id: str) -> list[str]:
    if not isinstance(profile, dict) or skill_id not in ALLOWED_SKILL_IDS:
        return []
    hints = profile.get("skill_hints")
    if not isinstance(hints, dict):
        return []
    return [str(x).strip() for x in (hints.get(skill_id) or []) if str(x).strip()]


def format_user_skill_for_prompt(profile: dict[str, Any] | None) -> str:
    """将个人 Skill 画像格式化为紧跟在全局硬约束之后的弱约束补充块。"""
    if not isinstance(profile, dict):
        return ""
    lines: list[str] = []
    if profile.get("preferred_style"):
        lines.append(f"- 偏好文风：{profile['preferred_style']}")
    if profile.get("reply_style"):
        lines.append(f"- 回复风格：{profile['reply_style']}")
    if profile.get("focus_groups"):
        lines.append(f"- 常服务人群：{'、'.join(profile['focus_groups'])}")
    if profile.get("common_projects"):
        lines.append(f"- 常用项目：{'、'.join(profile['common_projects'])}")
    if profile.get("writing_habits"):
        lines.append(f"- 写作/沟通习惯：{'；'.join(profile['writing_habits'])}")
    if profile.get("avoid_phrases"):
        lines.append(f"- 尽量避免：{'；'.join(profile['avoid_phrases'])}")
    if not lines:
        return ""
    return (
        "【当前用户个人习惯画像（仅在严格遵守上方红线与约束前提下生效）】\n"
        + "\n".join(lines)
    )
