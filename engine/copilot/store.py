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
    return val.isoformat(timespec="seconds") if isinstance(val, datetime) else str(val or "")


def _json_obj(val: Any, default: Any) -> Any:
    if isinstance(val, (dict, list)):
        return copy.deepcopy(val)
    if isinstance(val, str):
        try:
            return json.loads(val)
        except Exception:
            pass
    return copy.deepcopy(default)


def _check_owner(row_user_id: int, user_id: int, *, is_admin: bool = False, kind: str = "会话") -> None:
    if not is_admin and int(row_user_id) != int(user_id):
        raise CopilotStoreError(403, "FORBIDDEN", f"无权访问该{kind}")


def _pg_exec(sql: str, params: tuple[Any, ...], *, mode: str = "none") -> Any:
    from api.db import get_conn

    _, dsn = _use_pg()
    with get_conn(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            res = cur.fetchone() if mode == "one" else cur.fetchall() if mode == "all" else None
        if mode in ("none", "commit_one"):
            conn.commit()
    return res


def _pg_write(sql: str, params: tuple[Any, ...], *, returning: bool = False) -> Any:
    from api.db import get_conn

    _, dsn = _use_pg()
    with get_conn(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            res = cur.fetchone() if returning else None
        conn.commit()
    return res


def _dumps(val: Any) -> str:
    return json.dumps(val, ensure_ascii=False, default=str)


def _row_session(r: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": r[0], "user_id": int(r[1]), "title": r[2] or "",
        "active_project": r[3] or "", "active_activity": r[4] or "",
        "context": _json_obj(r[5], {}), "created_at": _iso(r[6]), "updated_at": _iso(r[7]),
    }


def _row_message(r: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": int(r[0]), "session_id": r[1], "role": r[2], "content": r[3] or "",
        "cards": _json_obj(r[4], []), "tool_calls": _json_obj(r[5], []), "created_at": _iso(r[6]),
    }


def _row_action(r: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "id": r[0], "session_id": r[1], "user_id": int(r[2]), "action_type": r[3],
        "summary": r[4] or "", "payload": _json_obj(r[5], {}), "status": r[6],
        "result": _json_obj(r[7], None), "created_at": _iso(r[8]), "resolved_at": _iso(r[9]),
    }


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
    proj, act, ctx, now = str(active_project or "").strip(), str(active_activity or "").strip(), dict(context or {}), _now_iso()
    if _use_pg()[0]:
        ca, ua = _pg_write(
            "INSERT INTO copilot_sessions (id, user_id, title, active_project, active_activity, context) "
            "VALUES (%s, %s, %s, %s, %s, %s::jsonb) RETURNING created_at, updated_at",
            (sid, int(user_id), title_clean, proj, act, _dumps(ctx)),
            returning=True,
        )
        return {"id": sid, "user_id": int(user_id), "title": title_clean, "active_project": proj,
                "active_activity": act, "context": ctx, "created_at": _iso(ca), "updated_at": _iso(ua)}
    row = {"id": sid, "user_id": int(user_id), "title": title_clean, "active_project": proj,
           "active_activity": act, "context": copy.deepcopy(ctx), "created_at": now, "updated_at": now}
    with _MEM_LOCK:
        _MEM_SESSIONS[sid] = row
        _MEM_MESSAGES[sid] = []
    return copy.deepcopy(row)


def list_sessions(user_id: int, *, limit: int = 30) -> list[dict[str, Any]]:
    lim = max(1, min(int(limit or 30), 100))
    if _use_pg()[0]:
        rows = _pg_exec(
            "SELECT id, user_id, title, active_project, active_activity, context, created_at, updated_at "
            "FROM copilot_sessions WHERE user_id = %s ORDER BY updated_at DESC, created_at DESC LIMIT %s",
            (int(user_id), lim), mode="all",
        )
        return [_row_session(r) for r in rows]
    with _MEM_LOCK:
        items = [copy.deepcopy(r) for r in _MEM_SESSIONS.values() if int(r["user_id"]) == int(user_id)]
    items.sort(key=lambda x: (x["updated_at"], x["created_at"]), reverse=True)
    return items[:lim]


def get_session(session_id: str, user_id: int, *, is_admin: bool = False) -> dict[str, Any]:
    sid = str(session_id or "").strip()
    if not sid:
        raise CopilotStoreError(404, "SESSION_NOT_FOUND", "会话不存在")
    if _use_pg()[0]:
        r = _pg_exec(
            "SELECT id, user_id, title, active_project, active_activity, context, created_at, updated_at "
            "FROM copilot_sessions WHERE id = %s",
            (sid,), mode="one",
        )
        row = _row_session(r) if r else None
    else:
        with _MEM_LOCK:
            raw = _MEM_SESSIONS.get(sid)
            row = copy.deepcopy(raw) if raw is not None else None
    if row is None:
        raise CopilotStoreError(404, "SESSION_NOT_FOUND", f"会话不存在：{sid}")
    _check_owner(row["user_id"], user_id, is_admin=is_admin, kind="会话")
    return row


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
    if _use_pg()[0]:
        ua = _pg_write(
            "UPDATE copilot_sessions SET title=%s, active_project=%s, active_activity=%s, "
            "context=%s::jsonb, updated_at=now() WHERE id=%s RETURNING updated_at",
            (new_title, new_proj, new_act, _dumps(new_ctx), session_id),
            returning=True,
        )[0]
        cur_sess.update(title=new_title, active_project=new_proj, active_activity=new_act, context=new_ctx, updated_at=_iso(ua))
        return cur_sess
    with _MEM_LOCK:
        row = _MEM_SESSIONS.get(session_id)
        if row is None:
            raise CopilotStoreError(404, "SESSION_NOT_FOUND", "会话不存在或已被删除")
        row.update(title=new_title, active_project=new_proj, active_activity=new_act, context=copy.deepcopy(new_ctx), updated_at=_now_iso())
        return copy.deepcopy(row)


def delete_session(session_id: str, user_id: int, *, is_admin: bool = False) -> None:
    get_session(session_id, user_id, is_admin=is_admin)
    if _use_pg()[0]:
        _pg_write("DELETE FROM copilot_sessions WHERE id = %s", (session_id,))
        return
    with _MEM_LOCK:
        _MEM_SESSIONS.pop(session_id, None)
        _MEM_MESSAGES.pop(session_id, None)
        for k in [k for k, v in _MEM_ACTIONS.items() if v.get("session_id") == session_id]:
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
    cards_clean, tc_clean, body, now = list(cards or []), list(tool_calls or []), str(content or ""), _now_iso()
    if _use_pg()[0]:
        from api.db import get_conn

        with get_conn(_use_pg()[1]) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "INSERT INTO copilot_messages (session_id, role, content, cards, tool_calls) "
                    "VALUES (%s, %s, %s, %s::jsonb, %s::jsonb) RETURNING id, created_at",
                    (session_id, str(role), body, _dumps(cards_clean), _dumps(tc_clean)),
                )
                mid, ca = cur.fetchone()
                cur.execute("UPDATE copilot_sessions SET updated_at = now() WHERE id = %s", (session_id,))
            conn.commit()
        return {"id": int(mid), "session_id": session_id, "role": str(role), "content": body,
                "cards": cards_clean, "tool_calls": tc_clean, "created_at": _iso(ca)}
    with _MEM_LOCK:
        _MEM_MSG_SEQ += 1
        msg = {"id": _MEM_MSG_SEQ, "session_id": session_id, "role": str(role), "content": body,
               "cards": copy.deepcopy(cards_clean), "tool_calls": copy.deepcopy(tc_clean), "created_at": now}
        _MEM_MESSAGES.setdefault(session_id, []).append(msg)
        if session_id in _MEM_SESSIONS:
            _MEM_SESSIONS[session_id]["updated_at"] = now
        return copy.deepcopy(msg)


def list_messages(session_id: str, *, limit: int = 80) -> list[dict[str, Any]]:
    lim = max(1, min(int(limit or 80), 200))
    if _use_pg()[0]:
        rows = _pg_exec(
            "SELECT id, session_id, role, content, cards, tool_calls, created_at FROM ("
            "  SELECT id, session_id, role, content, cards, tool_calls, created_at "
            "  FROM copilot_messages WHERE session_id = %s ORDER BY id DESC LIMIT %s"
            ") sub ORDER BY id ASC",
            (session_id, lim), mode="all",
        )
        return [_row_message(r) for r in rows]
    with _MEM_LOCK:
        return copy.deepcopy(_MEM_MESSAGES.get(session_id, [])[-lim:])


def create_pending_action(
    session_id: str,
    user_id: int,
    action_type: str,
    summary: str,
    payload: dict[str, Any] | None = None,
) -> dict[str, Any]:
    aid, data, summ, now = f"act_{uuid.uuid4().hex[:16]}", dict(payload or {}), str(summary or ""), _now_iso()
    if _use_pg()[0]:
        ca = _pg_write(
            "INSERT INTO copilot_pending_actions (id, session_id, user_id, action_type, summary, payload, status) "
            "VALUES (%s, %s, %s, %s, %s, %s::jsonb, 'pending') RETURNING created_at",
            (aid, session_id, int(user_id), str(action_type), summ, _dumps(data)),
            returning=True,
        )[0]
        return {"id": aid, "session_id": session_id, "user_id": int(user_id), "action_type": str(action_type),
                "summary": summ, "payload": data, "status": "pending", "result": None, "created_at": _iso(ca), "resolved_at": ""}
    row = {"id": aid, "session_id": session_id, "user_id": int(user_id), "action_type": str(action_type),
           "summary": summ, "payload": copy.deepcopy(data), "status": "pending", "result": None, "created_at": now, "resolved_at": ""}
    with _MEM_LOCK:
        _MEM_ACTIONS[aid] = row
    return copy.deepcopy(row)


def get_pending_action(action_id: str, user_id: int, *, is_admin: bool = False) -> dict[str, Any]:
    aid = str(action_id or "").strip()
    if not aid:
        raise CopilotStoreError(404, "ACTION_NOT_FOUND", "待确认操作不存在")
    if _use_pg()[0]:
        r = _pg_exec(
            "SELECT id, session_id, user_id, action_type, summary, payload, status, result, created_at, resolved_at "
            "FROM copilot_pending_actions WHERE id = %s",
            (aid,), mode="one",
        )
        row = _row_action(r) if r else None
    else:
        with _MEM_LOCK:
            raw = _MEM_ACTIONS.get(aid)
            row = copy.deepcopy(raw) if raw is not None else None
    if row is None:
        raise CopilotStoreError(404, "ACTION_NOT_FOUND", f"待确认操作不存在：{aid}")
    _check_owner(row["user_id"], user_id, is_admin=is_admin, kind="操作")
    return row


def _transition_action(
    action_id: str,
    expected: str,
    new_status: str,
    *,
    result: dict[str, Any] | None = None,
    set_resolved_at: bool = True,
    user_id: int | None = None,
    is_admin: bool = False,
    err_msg: str = "该操作已被处理，请勿重复确认",
) -> dict[str, Any]:
    cur_act = get_pending_action(action_id, user_id, is_admin=is_admin) if user_id is not None else None
    if cur_act is not None and cur_act["status"] != expected:
        raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", f"该操作已处理（状态：{cur_act['status']}）")
    res_obj = dict(result) if isinstance(result, dict) else None
    now = _now_iso()
    if _use_pg()[0]:
        if set_resolved_at:
            row = _pg_write(
                "UPDATE copilot_pending_actions SET status=%s, result=%s::jsonb, resolved_at=now() "
                "WHERE id=%s AND status=%s RETURNING resolved_at",
                (str(new_status), _dumps(res_obj) if res_obj is not None else None, action_id, expected),
                returning=True,
            )
            if cur_act is not None and not row:
                raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", err_msg)
            ts = _iso(row[0]) if row else now
            if cur_act is not None:
                cur_act.update(status=str(new_status), result=res_obj, resolved_at=ts)
                return cur_act
            return {"id": action_id, "status": str(new_status), "result": res_obj, "resolved_at": ts}
        row = _pg_write(
            "UPDATE copilot_pending_actions SET status=%s WHERE id=%s AND status=%s RETURNING id",
            (str(new_status), action_id, expected), returning=True,
        )
        if not row:
            raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", err_msg)
        if cur_act is not None:
            cur_act["status"] = str(new_status)
            return cur_act
        return {"id": action_id, "status": str(new_status)}
    with _MEM_LOCK:
        mem = _MEM_ACTIONS.get(action_id)
        if mem is None:
            if cur_act is None:
                return {"id": action_id, "status": str(new_status), "result": res_obj, "resolved_at": now}
            raise CopilotStoreError(404, "ACTION_NOT_FOUND", "待确认操作不存在")
        if mem["status"] != expected:
            raise CopilotStoreError(409, "ACTION_ALREADY_RESOLVED", err_msg)
        mem["status"] = str(new_status)
        if set_resolved_at:
            mem["result"] = copy.deepcopy(res_obj)
            mem["resolved_at"] = now
        return copy.deepcopy(mem)


def resolve_pending_action(
    action_id: str, user_id: int, status: str, *, is_admin: bool = False, result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return _transition_action(action_id, "pending", status, result=result, user_id=user_id, is_admin=is_admin)


def claim_pending_action(action_id: str, user_id: int, *, is_admin: bool = False) -> dict[str, Any]:
    """原子抢占 pending 动作（pending -> executing），防止并发双击重复执行高风险动作。"""
    return _transition_action(
        action_id, "pending", "executing", set_resolved_at=False,
        user_id=user_id, is_admin=is_admin, err_msg="该操作正在执行或已完成，请勿重复点击",
    )


def finish_claimed_action(action_id: str, status: str, *, result: dict[str, Any] | None = None) -> dict[str, Any]:
    return _transition_action(action_id, "executing", status, result=result)
