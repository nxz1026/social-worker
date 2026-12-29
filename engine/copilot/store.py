"""Copilot 会话、消息与待确认动作存储层。

生产环境使用 PostgreSQL（`migrations/007_copilot_sessions.sql`）；
单元测试在 `sqlite:///:memory:` 等非 PG DSN 下自动使用线程安全内存存储，
避免破坏既有无 PG 依赖的快速单测。
"""
from __future__ import annotations

import copy
import json
import threading
import uuid
from datetime import datetime, timezone
from typing import Any


class CopilotStoreError(Exception):
    """存储层业务异常（404 / 403 / 409）。"""

    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


_MEM_LOCK = threading.Lock()
_MEM_SESSIONS: dict[str, dict[str, Any]] = {}
_MEM_MESSAGES: dict[str, list[dict[str, Any]]] = {}
_MEM_ACTIONS: dict[str, dict[str, Any]] = {}
_MEM_MSG_SEQ = 0


def reset_memory_store() -> None:
    """仅用于测试隔离。"""
    global _MEM_MSG_SEQ
    with _MEM_LOCK:
        _MEM_SESSIONS.clear()
        _MEM_MESSAGES.clear()
        _MEM_ACTIONS.clear()
        _MEM_MSG_SEQ = 0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _use_pg() -> tuple[bool, str]:
    from api import db as _db
    from api.state import PG_DSN

    dsn = str(PG_DSN or "").strip()
    return _db.is_postgres_dsn(dsn), dsn


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        return val.isoformat(timespec="seconds")
    return str(val or "")


def _json_obj(val: Any, default: Any) -> Any:
    if val is None:
        return copy.deepcopy(default)
    if isinstance(val, (dict, list)):
        return copy.deepcopy(val)
    if isinstance(val, str):
        try:
            parsed = json.loads(val)
            return parsed
        except Exception:
            return copy.deepcopy(default)
    return copy.deepcopy(default)


def _check_owner(row_user_id: int, user_id: int, *, is_admin: bool = False, kind: str = "会话") -> None:
    if not is_admin and int(row_user_id) != int(user_id):
        raise CopilotStoreError(403, "FORBIDDEN", f"无权访问该{kind}")


def create_session(
    user_id: int,
    *,
    title: str = "",
    active_project: str = "",
    active_activity: str = "",
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sid = f"cp_{uuid.uuid4().hex[:16]}"
    title_clean = str(title or "").strip()[:80]
    proj = str(active_project or "").strip()
    act = str(active_activity or "").strip()
    ctx = dict(context or {})
    now = _now_iso()

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO copilot_sessions
                        (id, user_id, title, active_project, active_activity, context)
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                    RETURNING created_at, updated_at
                    """,
                    (sid, int(user_id), title_clean, proj, act, json.dumps(ctx, ensure_ascii=False)),
                )
                ca, ua = cur.fetchone()
            conn.commit()
        return {
            "id": sid,
            "user_id": int(user_id),
            "title": title_clean,
            "active_project": proj,
            "active_activity": act,
            "context": ctx,
            "created_at": _iso(ca),
            "updated_at": _iso(ua),
        }

    row = {
        "id": sid,
        "user_id": int(user_id),
        "title": title_clean,
        "active_project": proj,
        "active_activity": act,
        "context": copy.deepcopy(ctx),
        "created_at": now,
        "updated_at": now,
    }
    with _MEM_LOCK:
        _MEM_SESSIONS[sid] = row
        _MEM_MESSAGES[sid] = []
    return copy.deepcopy(row)


def list_sessions(user_id: int, *, limit: int = 30) -> list[dict[str, Any]]:
    lim = max(1, min(int(limit or 30), 100))
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, user_id, title, active_project, active_activity,
                           context, created_at, updated_at
                    FROM copilot_sessions
                    WHERE user_id = %s
                    ORDER BY updated_at DESC, created_at DESC
                    LIMIT %s
                    """,
                    (int(user_id), lim),
                )
                rows = cur.fetchall()
        return [
            {
                "id": r[0],
                "user_id": int(r[1]),
                "title": r[2] or "",
                "active_project": r[3] or "",
                "active_activity": r[4] or "",
                "context": _json_obj(r[5], {}),
                "created_at": _iso(r[6]),
                "updated_at": _iso(r[7]),
            }
            for r in rows
        ]

    with _MEM_LOCK:
        items = [
            copy.deepcopy(r) for r in _MEM_SESSIONS.values()
            if int(r["user_id"]) == int(user_id)
        ]
    items.sort(key=lambda x: (x["updated_at"], x["created_at"]), reverse=True)
    return items[:lim]


def get_session(session_id: str, user_id: int, *, is_admin: bool = False) -> dict[str, Any]:
    sid = str(session_id or "").strip()
    if not sid:
        raise CopilotStoreError(404, "SESSION_NOT_FOUND", "会话不存在")
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, user_id, title, active_project, active_activity,
                           context, created_at, updated_at
                    FROM copilot_sessions
                    WHERE id = %s
                    """,
                    (sid,),
                )
                r = cur.fetchone()
        if not r:
            raise CopilotStoreError(404, "SESSION_NOT_FOUND", f"会话不存在：{sid}")
        _check_owner(r[1], user_id, is_admin=is_admin, kind="会话")
        return {
            "id": r[0],
            "user_id": int(r[1]),
            "title": r[2] or "",
            "active_project": r[3] or "",
            "active_activity": r[4] or "",
            "context": _json_obj(r[5], {}),
            "created_at": _iso(r[6]),
            "updated_at": _iso(r[7]),
        }

    with _MEM_LOCK:
        row = _MEM_SESSIONS.get(sid)
        if row is None:
            raise CopilotStoreError(404, "SESSION_NOT_FOUND", f"会话不存在：{sid}")
        row_copy = copy.deepcopy(row)
    _check_owner(row_copy["user_id"], user_id, is_admin=is_admin, kind="会话")
    return row_copy


def update_session_context(
    session_id: str,
    user_id: int,
    *,
    is_admin: bool = False,
    title: str | None = None,
    active_project: str | None = None,
    active_activity: str | None = None,
    context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cur_sess = get_session(session_id, user_id, is_admin=is_admin)
    new_title = cur_sess["title"] if title is None else str(title).strip()[:80]
    new_proj = cur_sess["active_project"] if active_project is None else str(active_project).strip()
    new_act = cur_sess["active_activity"] if active_activity is None else str(active_activity).strip()
    new_ctx = cur_sess["context"] if context is None else dict(context)
    now = _now_iso()

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE copilot_sessions
                    SET title = %s,
                        active_project = %s,
                        active_activity = %s,
                        context = %s::jsonb,
                        updated_at = now()
                    WHERE id = %s
                    RETURNING updated_at
                    """,
                    (new_title, new_proj, new_act, json.dumps(new_ctx, ensure_ascii=False), session_id),
                )
                ua = cur.fetchone()[0]
            conn.commit()
        cur_sess.update({
            "title": new_title,
            "active_project": new_proj,
            "active_activity": new_act,
            "context": new_ctx,
            "updated_at": _iso(ua),
        })
        return cur_sess

    with _MEM_LOCK:
        row = _MEM_SESSIONS[session_id]
        row["title"] = new_title
        row["active_project"] = new_proj
        row["active_activity"] = new_act
        row["context"] = copy.deepcopy(new_ctx)
        row["updated_at"] = now
        return copy.deepcopy(row)


def delete_session(session_id: str, user_id: int, *, is_admin: bool = False) -> None:
    get_session(session_id, user_id, is_admin=is_admin)
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM copilot_sessions WHERE id = %s", (session_id,))
            conn.commit()
        return

    with _MEM_LOCK:
        _MEM_SESSIONS.pop(session_id, None)
        _MEM_MESSAGES.pop(session_id, None)
        stale_actions = [k for k, v in _MEM_ACTIONS.items() if v.get("session_id") == session_id]
        for k in stale_actions:
            _MEM_ACTIONS.pop(k, None)


def append_message(
    session_id: str,
    role: str,
    content: str,
    *,
    cards: list[dict[str, Any]] | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    global _MEM_MSG_SEQ
    cards_clean = list(cards or [])
    tc_clean = list(tool_calls or [])
    now = _now_iso()

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO copilot_messages (session_id, role, content, cards, tool_calls)
                    VALUES (%s, %s, %s, %s::jsonb, %s::jsonb)
                    RETURNING id, created_at
                    """,
                    (
                        session_id,
                        str(role),
                        str(content or ""),
                        json.dumps(cards_clean, ensure_ascii=False, default=str),
                        json.dumps(tc_clean, ensure_ascii=False, default=str),
                    ),
                )
                mid, ca = cur.fetchone()
                cur.execute(
                    "UPDATE copilot_sessions SET updated_at = now() WHERE id = %s",
                    (session_id,),
                )
            conn.commit()
        return {
            "id": int(mid),
            "session_id": session_id,
            "role": str(role),
            "content": str(content or ""),
            "cards": cards_clean,
            "tool_calls": tc_clean,
            "created_at": _iso(ca),
        }

    with _MEM_LOCK:
        _MEM_MSG_SEQ += 1
        msg = {
            "id": _MEM_MSG_SEQ,
            "session_id": session_id,
            "role": str(role),
            "content": str(content or ""),
            "cards": copy.deepcopy(cards_clean),
            "tool_calls": copy.deepcopy(tc_clean),
            "created_at": now,
        }
        _MEM_MESSAGES.setdefault(session_id, []).append(msg)
        if session_id in _MEM_SESSIONS:
            _MEM_SESSIONS[session_id]["updated_at"] = now
        return copy.deepcopy(msg)


def list_messages(session_id: str, *, limit: int = 80) -> list[dict[str, Any]]:
    lim = max(1, min(int(limit or 80), 200))
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, session_id, role, content, cards, tool_calls, created_at
                    FROM (
                        SELECT id, session_id, role, content, cards, tool_calls, created_at
                        FROM copilot_messages
                        WHERE session_id = %s
                        ORDER BY id DESC
                        LIMIT %s
                    ) sub
                    ORDER BY id ASC
                    """,
                    (session_id, lim),
                )
                rows = cur.fetchall()
        return [
            {
                "id": int(r[0]),
                "session_id": r[1],
                "role": r[2],
                "content": r[3] or "",
                "cards": _json_obj(r[4], []),
                "tool_calls": _json_obj(r[5], []),
                "created_at": _iso(r[6]),
            }
            for r in rows
        ]

    with _MEM_LOCK:
        items = copy.deepcopy(_MEM_MESSAGES.get(session_id, [])[-lim:])
    return items


def create_pending_action(
    session_id: str,
    user_id: int,
    action_type: str,
    summary: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    aid = f"act_{uuid.uuid4().hex[:16]}"
    data = dict(payload or {})
    now = _now_iso()

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO copilot_pending_actions
                        (id, session_id, user_id, action_type, summary, payload, status)
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb, 'pending')
                    RETURNING created_at
                    """,
                    (aid, session_id, int(user_id), str(action_type), str(summary or ""), json.dumps(data, ensure_ascii=False)),
                )
                ca = cur.fetchone()[0]
            conn.commit()
        return {
            "id": aid,
            "session_id": session_id,
            "user_id": int(user_id),
            "action_type": str(action_type),
            "summary": str(summary or ""),
            "payload": data,
            "status": "pending",
            "result": None,
            "created_at": _iso(ca),
            "resolved_at": "",
        }

    row = {
        "id": aid,
        "session_id": session_id,
        "user_id": int(user_id),
        "action_type": str(action_type),
        "summary": str(summary or ""),
        "payload": copy.deepcopy(data),
        "status": "pending",
        "result": None,
        "created_at": now,
        "resolved_at": "",
    }
    with _MEM_LOCK:
        _MEM_ACTIONS[aid] = row
    return copy.deepcopy(row)


def get_pending_action(action_id: str, user_id: int, *, is_admin: bool = False) -> dict[str, Any]:
    aid = str(action_id or "").strip()
    if not aid:
        raise CopilotStoreError(404, "ACTION_NOT_FOUND", "待确认操作不存在")
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, session_id, user_id, action_type, summary, payload,
                           status, result, created_at, resolved_at
                    FROM copilot_pending_actions
                    WHERE id = %s
                    """,
                    (aid,),
                )
                r = cur.fetchone()
        if not r:
            raise CopilotStoreError(404, "ACTION_NOT_FOUND", f"待确认操作不存在：{aid}")
        _check_owner(r[2], user_id, is_admin=is_admin, kind="操作")
        return {
            "id": r[0],
            "session_id": r[1],
            "user_id": int(r[2]),
            "action_type": r[3],
            "summary": r[4] or "",
            "payload": _json_obj(r[5], {}),
            "status": r[6],
            "result": _json_obj(r[7], None),
            "created_at": _iso(r[8]),
            "resolved_at": _iso(r[9]),
        }

    with _MEM_LOCK:
        row = _MEM_ACTIONS.get(aid)
        if row is None:
            raise CopilotStoreError(404, "ACTION_NOT_FOUND", f"待确认操作不存在：{aid}")
        row_copy = copy.deepcopy(row)
    _check_owner(row_copy["user_id"], user_id, is_admin=is_admin, kind="操作")
    return row_copy


def resolve_pending_action(
    action_id: str,
    user_id: int,
    status: str,
    *,
    is_admin: bool = False,
    result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cur_act = get_pending_action(action_id, user_id, is_admin=is_admin)
    if cur_act["status"] != "pending":
        raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", f"该操作已处理（状态：{cur_act['status']}）")
    res_obj = dict(result) if isinstance(result, dict) else None
    now = _now_iso()

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE copilot_pending_actions
                    SET status = %s,
                        result = %s::jsonb,
                        resolved_at = now()
                    WHERE id = %s AND status = 'pending'
                    RETURNING resolved_at
                    """,
                    (str(status), json.dumps(res_obj, ensure_ascii=False) if res_obj is not None else None, action_id),
                )
                row = cur.fetchone()
            conn.commit()
        if not row:
            raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", "该操作已被处理，请勿重复确认")
        cur_act["status"] = str(status)
        cur_act["result"] = res_obj
        cur_act["resolved_at"] = _iso(row[0])
        return cur_act

    with _MEM_LOCK:
        row = _MEM_ACTIONS.get(action_id)
        if row is None:
            raise CopilotStoreError(404, "ACTION_NOT_FOUND", "待确认操作不存在")
        if row["status"] != "pending":
            raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", f"该操作已处理（状态：{row['status']}）")
        row["status"] = str(status)
        row["result"] = copy.deepcopy(res_obj)
        row["resolved_at"] = now
        return copy.deepcopy(row)


def claim_pending_action(
    action_id: str,
    user_id: int,
    *,
    is_admin: bool = False,
) -> dict[str, Any]:
    """原子抢占 pending 动作（pending -> executing），防止并发双击重复执行高风险动作。"""
    cur_act = get_pending_action(action_id, user_id, is_admin=is_admin)
    if cur_act["status"] != "pending":
        raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", f"该操作已处理（状态：{cur_act['status']}）")
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE copilot_pending_actions
                    SET status = 'executing'
                    WHERE id = %s AND status = 'pending'
                    RETURNING id
                    """,
                    (action_id,),
                )
                row = cur.fetchone()
            conn.commit()
        if not row:
            raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", "该操作正在执行或已完成，请勿重复点击")
        cur_act["status"] = "executing"
        return cur_act

    with _MEM_LOCK:
        row = _MEM_ACTIONS.get(action_id)
        if row is None:
            raise CopilotStoreError(404, "ACTION_NOT_FOUND", "待确认操作不存在")
        if row["status"] != "pending":
            raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", "该操作正在执行或已完成，请勿重复点击")
        row["status"] = "executing"
        return copy.deepcopy(row)


def finish_claimed_action(
    action_id: str,
    status: str,
    *,
    result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    res_obj = dict(result) if isinstance(result, dict) else None
    now = _now_iso()
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE copilot_pending_actions
                    SET status = %s,
                        result = %s::jsonb,
                        resolved_at = now()
                    WHERE id = %s AND status = 'executing'
                    RETURNING resolved_at
                    """,
                    (str(status), json.dumps(res_obj, ensure_ascii=False) if res_obj is not None else None, action_id),
                )
                row = cur.fetchone()
            conn.commit()
        return {"id": action_id, "status": str(status), "result": res_obj, "resolved_at": _iso(row[0]) if row else now}

    with _MEM_LOCK:
        row = _MEM_ACTIONS.get(action_id)
        if row is None:
            return {"id": action_id, "status": str(status), "result": res_obj, "resolved_at": now}
        row["status"] = str(status)
        row["result"] = copy.deepcopy(res_obj)
        row["resolved_at"] = now
        return copy.deepcopy(row)
