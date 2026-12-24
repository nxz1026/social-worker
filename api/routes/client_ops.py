"""桌面客户端遥测日志、安全白名单远程调试与自建 Tauri Updater 更新源。

安全约束：
- 日志落库前统一脱敏，剔除任何 x-token / password / bearer / sk-sw- 片段；
- 远程调试仅允许 4 个白名单只读/无害动作（dump_logs / health_check / reload_ui / check_update），
  严禁下发任意 shell 或代码；
- 管理员查询日志与下发调试指令要求 admin 身份（兼容 Web 会话与 admin API Key）；
- 更新包下载严格校验安全文件名，禁止目录穿越。
"""
from __future__ import annotations

import copy
import json
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from api import db as _db
from api.deps import current_user
from api.state import PG_DSN, ROOT

router = APIRouter()

ALLOWED_DEBUG_COMMANDS = ("dump_logs", "health_check", "reload_ui", "check_update")
_ALLOWED_LEVELS = {"debug", "info", "warn", "warning", "error"}
_ALLOWED_DL_SUFFIXES = {".exe", ".msi", ".sig", ".zip"}
_SECRET_RE = re.compile(r"(sk-sw-[A-Za-z0-9_-]+|bearer\s+[A-Za-z0-9._-]+)", re.I)

_MEM_LOCK = threading.Lock()
_MEM_LOGS: list[dict[str, Any]] = []
_MEM_CMDS: dict[str, dict[str, Any]] = {}
_MEM_LOG_SEQ = 0
_MEM_HEARTBEATS: dict[str, dict[str, Any]] = {}
_MEM_EVENTS: list[dict[str, Any]] = []
_MEM_EVENT_SEQ = 0
_EVENTS_TABLE_READY = False


def reset_memory_store() -> None:
    """仅用于单元测试隔离。"""
    global _MEM_LOG_SEQ, _MEM_EVENT_SEQ
    with _MEM_LOCK:
        _MEM_LOGS.clear()
        _MEM_CMDS.clear()
        _MEM_HEARTBEATS.clear()
        _MEM_EVENTS.clear()
        _MEM_LOG_SEQ = 0
        _MEM_EVENT_SEQ = 0


def _use_pg() -> tuple[bool, str]:
    dsn = str(PG_DSN or "").strip()
    return _db.is_postgres_dsn(dsn), dsn


def _require_admin_user(user: dict[str, Any]) -> None:
    if str(user.get("role") or "") != "admin":
        raise HTTPException(403, "需要管理员权限")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso(val: Any) -> str:
    if isinstance(val, datetime):
        return val.isoformat(timespec="seconds")
    return str(val or "")


def _sanitize_text(raw: Any, limit: int = 800) -> str:
    s = str(raw or "")
    low = s.lower()
    if any(k in low for k in ("x-token", "password", "passwd", "app_secret")):
        return "[已脱敏]"
    s = _SECRET_RE.sub("[REDACTED]", s)
    return s[:limit]


def _sanitize_detail(obj: Any) -> dict[str, Any]:
    if not isinstance(obj, dict):
        return {}
    out: dict[str, Any] = {}
    for k, v in list(obj.items())[:25]:
        ks = str(k)
        kl = ks.lower()
        if any(s in kl for s in ("token", "password", "passwd", "secret", "auth", "key")):
            out[ks] = "[REDACTED]"
        elif isinstance(v, (int, float, bool)) or v is None:
            out[ks] = v
        elif isinstance(v, str):
            out[ks] = _sanitize_text(v, limit=400)
        else:
            out[ks] = _sanitize_text(json.dumps(v, ensure_ascii=False, default=str), limit=400)
    return out


class LogEntryBody(BaseModel):
    level: str = "info"
    category: str = "general"
    message: str = ""
    detail: dict[str, Any] = Field(default_factory=dict)
    ts: str = ""


class ClientLogsUploadBody(BaseModel):
    client_id: str = Field(..., min_length=1, max_length=80)
    app_version: str = ""
    os_info: str = ""
    entries: list[LogEntryBody] = Field(default_factory=list)


class DebugDispatchBody(BaseModel):
    client_id: str = Field(..., min_length=1, max_length=80)
    command: str = Field(..., min_length=1, max_length=40)
    payload: dict[str, Any] = Field(default_factory=dict)


class DebugReportBody(BaseModel):
    status: str = Field(..., pattern="^(done|failed)$")
    result: dict[str, Any] = Field(default_factory=dict)


@router.post("/api/client/logs")
def api_client_logs_upload(body: ClientLogsUploadBody, user=Depends(current_user)):
    """接收桌面客户端批量自动上报的脱敏日志。"""
    entries = list(body.entries or [])[:100]
    if not entries:
        return {"ok": True, "accepted": 0}

    cid = str(body.client_id).strip()[:80]
    ver = str(body.app_version or "").strip()[:40]
    os_info = str(body.os_info or "").strip()[:80]
    uid = int(user.get("id") or 0) or None

    cleaned: list[dict[str, Any]] = []
    for item in entries:
        lvl = str(item.level or "info").strip().lower()
        if lvl not in _ALLOWED_LEVELS:
            lvl = "info"
        if lvl == "warning":
            lvl = "warn"
        cat = str(item.category or "general").strip()[:40]
        msg = _sanitize_text(item.message, limit=1000)
        det = _sanitize_detail(item.detail)
        if not msg:
            continue
        cleaned.append({
            "user_id": uid,
            "client_id": cid,
            "app_version": ver,
            "os_info": os_info,
            "level": lvl,
            "category": cat,
            "message": msg,
            "detail": det,
        })

    if not cleaned:
        return {"ok": True, "accepted": 0}

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                for row in cleaned:
                    cur.execute(
                        """
                        INSERT INTO client_logs
                            (user_id, client_id, app_version, os_info, level, category, message, detail)
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s::jsonb)
                        """,
                        (
                            row["user_id"],
                            row["client_id"],
                            row["app_version"],
                            row["os_info"],
                            row["level"],
                            row["category"],
                            row["message"],
                            json.dumps(row["detail"], ensure_ascii=False),
                        ),
                    )
            conn.commit()
        return {"ok": True, "accepted": len(cleaned)}

    global _MEM_LOG_SEQ
    now = _now_iso()
    with _MEM_LOCK:
        for row in cleaned:
            _MEM_LOG_SEQ += 1
            _MEM_LOGS.append({"id": _MEM_LOG_SEQ, **row, "ts": now})
        if len(_MEM_LOGS) > 2000:
            del _MEM_LOGS[:-2000]
    return {"ok": True, "accepted": len(cleaned)}


@router.get("/api/sw/client-logs")
def api_sw_client_logs(
    client_id: str = "",
    level: str = "",
    category: str = "",
    limit: int = 100,
    user=Depends(current_user),
):
    """管理员检索桌面客户端上报日志（支持 Web 会话与 admin API Key）。"""
    _require_admin_user(user)
    lim = max(1, min(int(limit or 100), 500))
    cid = str(client_id or "").strip()
    lvl = str(level or "").strip().lower()
    cat = str(category or "").strip()

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        clauses: list[str] = []
        params: list[Any] = []
        if cid:
            clauses.append("client_id = %s")
            params.append(cid)
        if lvl:
            clauses.append("level = %s")
            params.append(lvl)
        if cat:
            clauses.append("category = %s")
            params.append(cat)
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(lim)
        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    SELECT id, user_id, client_id, app_version, os_info,
                           level, category, message, detail, ts
                    FROM client_logs
                    {where_sql}
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    tuple(params),
                )
                rows = cur.fetchall()
        items = [
            {
                "id": int(r[0]),
                "user_id": r[1],
                "client_id": r[2],
                "app_version": r[3] or "",
                "os_info": r[4] or "",
                "level": r[5] or "info",
                "category": r[6] or "general",
                "message": r[7] or "",
                "detail": r[8] if isinstance(r[8], dict) else {},
                "ts": _iso(r[9]),
            }
            for r in rows
        ]
        return {"total": len(items), "items": items}

    with _MEM_LOCK:
        items = [
            copy.deepcopy(r) for r in reversed(_MEM_LOGS)
            if (not cid or r["client_id"] == cid)
            and (not lvl or r["level"] == lvl)
            and (not cat or r["category"] == cat)
        ][:lim]
    return {"total": len(items), "items": items}


@router.get("/api/client/debug/poll")
def api_client_debug_poll(
    client_id: str,
    app_version: str = "",
    os_info: str = "",
    user=Depends(current_user),
):
    """客户端主动轮询待执行的白名单诊断指令，并顺带更新心跳。"""
    cid = str(client_id or "").strip()[:80]
    if not cid:
        raise HTTPException(400, "client_id 必填")
    with _MEM_LOCK:
        _MEM_HEARTBEATS[cid] = {
            "client_id": cid,
            "user_id": int(user.get("id") or 0),
            "app_version": str(app_version or "")[:40],
            "os_info": str(os_info or "")[:80],
            "last_seen": _now_iso(),
        }

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, command, payload
                    FROM client_debug_commands
                    WHERE client_id = %s AND status = 'pending'
                    ORDER BY created_at ASC
                    LIMIT 5
                    """,
                    (cid,),
                )
                rows = cur.fetchall()
                ids = [r[0] for r in rows]
                if ids:
                    cur.execute(
                        "UPDATE client_debug_commands SET status = 'dispatched' WHERE id = ANY(%s)",
                        (ids,),
                    )
            conn.commit()
        cmds = [
            {"id": r[0], "command": r[1], "payload": r[2] if isinstance(r[2], dict) else {}}
            for r in rows
        ]
        return {"commands": cmds}

    cmds = []
    with _MEM_LOCK:
        for row in _MEM_CMDS.values():
            if row["client_id"] == cid and row["status"] == "pending":
                row["status"] = "dispatched"
                cmds.append({
                    "id": row["id"],
                    "command": row["command"],
                    "payload": copy.deepcopy(row["payload"]),
                })
                if len(cmds) >= 5:
                    break
    return {"commands": cmds}


@router.post("/api/client/debug/report/{command_id}")
def api_client_debug_report(
    command_id: str,
    body: DebugReportBody,
    user=Depends(current_user),
):
    """客户端回传诊断指令执行结果。"""
    cid = str(command_id or "").strip()
    res_clean = _sanitize_detail(body.result)
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE client_debug_commands
                    SET status = %s,
                        result = %s::jsonb,
                        completed_at = now()
                    WHERE id = %s
                    RETURNING id
                    """,
                    (body.status, json.dumps(res_clean, ensure_ascii=False), cid),
                )
                hit = cur.fetchone()
            conn.commit()
        if not hit:
            raise HTTPException(404, "诊断指令不存在")
        return {"ok": True, "id": cid, "status": body.status}

    with _MEM_LOCK:
        row = _MEM_CMDS.get(cid)
        if not row:
            raise HTTPException(404, "诊断指令不存在")
        row["status"] = body.status
        row["result"] = res_clean
        row["completed_at"] = _now_iso()
    return {"ok": True, "id": cid, "status": body.status}


@router.post("/api/sw/client-debug/dispatch")
def api_sw_debug_dispatch(body: DebugDispatchBody, user=Depends(current_user)):
    """管理员向指定客户端下发白名单诊断指令。"""
    _require_admin_user(user)
    cmd = str(body.command or "").strip()
    if cmd not in ALLOWED_DEBUG_COMMANDS:
        raise HTTPException(
            400,
            f"不支持的诊断指令：{cmd}；仅允许：{' / '.join(ALLOWED_DEBUG_COMMANDS)}",
        )
    cid = str(body.client_id).strip()[:80]
    cmd_id = f"dbg_{uuid.uuid4().hex[:14]}"
    payload = dict(body.payload or {})
    now = _now_iso()

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO client_debug_commands (id, client_id, command, payload, status)
                    VALUES (%s, %s, %s, %s::jsonb, 'pending')
                    RETURNING created_at
                    """,
                    (cmd_id, cid, cmd, json.dumps(payload, ensure_ascii=False)),
                )
                ca = cur.fetchone()[0]
            conn.commit()
        return {
            "id": cmd_id,
            "client_id": cid,
            "command": cmd,
            "payload": payload,
            "status": "pending",
            "result": None,
            "created_at": _iso(ca),
        }

    row = {
        "id": cmd_id,
        "client_id": cid,
        "command": cmd,
        "payload": payload,
        "status": "pending",
        "result": None,
        "created_at": now,
        "completed_at": "",
    }
    with _MEM_LOCK:
        _MEM_CMDS[cmd_id] = row
    return copy.deepcopy(row)


@router.get("/api/sw/client-debug/commands")
def api_sw_debug_commands(client_id: str = "", limit: int = 50, user=Depends(current_user)):
    """管理员查看近期客户端诊断指令与回传结果。"""
    _require_admin_user(user)
    lim = max(1, min(int(limit or 50), 200))
    cid = str(client_id or "").strip()

    with _MEM_LOCK:
        clients = list(_MEM_HEARTBEATS.values())

    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                if cid:
                    cur.execute(
                        """
                        SELECT id, client_id, command, payload, status, result, created_at, completed_at
                        FROM client_debug_commands
                        WHERE client_id = %s
                        ORDER BY created_at DESC
                        LIMIT %s
                        """,
                        (cid, lim),
                    )
                else:
                    cur.execute(
                        """
                        SELECT id, client_id, command, payload, status, result, created_at, completed_at
                        FROM client_debug_commands
                        ORDER BY created_at DESC
                        LIMIT %s
                        """,
                        (lim,),
                    )
                rows = cur.fetchall()
        items = [
            {
                "id": r[0],
                "client_id": r[1],
                "command": r[2],
                "payload": r[3] if isinstance(r[3], dict) else {},
                "status": r[4],
                "result": r[5],
                "created_at": _iso(r[6]),
                "completed_at": _iso(r[7]),
            }
            for r in rows
        ]
        return {"total": len(items), "items": items, "clients": clients}

    with _MEM_LOCK:
        items = [
            copy.deepcopy(r) for r in _MEM_CMDS.values()
            if not cid or r["client_id"] == cid
        ]
    items.sort(key=lambda x: x["created_at"], reverse=True)
    return {"total": len(items[:lim]), "items": items[:lim], "clients": clients}


# ---------- 自建 Tauri 2 官方自动更新源 ----------

def _releases_dir() -> Path:
    return Path(ROOT) / "state" / "desktop-releases"


@router.get("/api/public/desktop/latest.json")
def api_public_desktop_latest():
    """Tauri 2 Updater 清单端点；无更新时按规范返回 204。"""
    manifest = _releases_dir() / "latest.json"
    if not manifest.is_file():
        return Response(status_code=204)
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except Exception:
        return Response(status_code=204)
    return JSONResponse(content=data, headers={"Cache-Control": "no-cache"})


@router.get("/api/public/desktop/download/{filename}")
def api_public_desktop_download(filename: str):
    """下载签名后的桌面安装包（严格校验文件名防穿越）。"""
    raw = str(filename or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw or raw != Path(raw).name:
        raise HTTPException(400, "非法文件名")
    if Path(raw).suffix.lower() not in _ALLOWED_DL_SUFFIXES:
        raise HTTPException(400, "不支持的文件类型")
    target = (_releases_dir() / raw).resolve()
    base = _releases_dir().resolve()
    if base not in target.parents or not target.is_file():
        raise HTTPException(404, "安装包不存在")
    return FileResponse(target, filename=raw)


# ---------- 桌面实时事件队列（飞书采集回流 / 督导审阅提醒） ----------

def _ensure_events_table(conn) -> None:
    global _EVENTS_TABLE_READY
    if _EVENTS_TABLE_READY:
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS desktop_events (
                id           bigserial PRIMARY KEY,
                user_id      int NOT NULL,
                kind         text NOT NULL,
                title        text NOT NULL,
                body         text NOT NULL DEFAULT '',
                route        text NOT NULL DEFAULT '',
                payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
                delivered_at timestamptz,
                created_at   timestamptz NOT NULL DEFAULT now()
            )
            """
        )
        cur.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_desktop_events_user_pending
                ON desktop_events (user_id, delivered_at, created_at ASC)
            """
        )
    conn.commit()
    _EVENTS_TABLE_READY = True


def push_desktop_event(
    user_id: int,
    *,
    kind: str,
    title: str,
    body: str = "",
    route: str = "",
    payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """向指定用户投递一条桌面实时通知事件（异常静默，不阻断主流程）。"""
    global _MEM_EVENT_SEQ
    uid = int(user_id or 0)
    if uid <= 0:
        return None
    clean_title = _sanitize_text(title, limit=160)
    clean_body = _sanitize_text(body, limit=400)
    clean_route = str(route or "").strip()[:300]
    clean_kind = str(kind or "info").strip()[:60]
    clean_payload = _sanitize_detail(payload or {})

    use_pg, dsn = _use_pg()
    if use_pg:
        try:
            from api.db import get_conn

            with get_conn(dsn) as conn:
                _ensure_events_table(conn)
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO desktop_events (user_id, kind, title, body, route, payload)
                        VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                        RETURNING id, created_at
                        """,
                        (uid, clean_kind, clean_title, clean_body, clean_route, json.dumps(clean_payload, ensure_ascii=False)),
                    )
                    eid, created = cur.fetchone()
                conn.commit()
            return {
                "id": int(eid),
                "user_id": uid,
                "kind": clean_kind,
                "title": clean_title,
                "body": clean_body,
                "route": clean_route,
                "payload": clean_payload,
                "created_at": _iso(created),
            }
        except Exception:
            return None

    with _MEM_LOCK:
        _MEM_EVENT_SEQ += 1
        rec = {
            "id": _MEM_EVENT_SEQ,
            "user_id": uid,
            "kind": clean_kind,
            "title": clean_title,
            "body": clean_body,
            "route": clean_route,
            "payload": clean_payload,
            "delivered_at": "",
            "created_at": _now_iso(),
        }
        _MEM_EVENTS.append(rec)
        if len(_MEM_EVENTS) > 500:
            del _MEM_EVENTS[:100]
        return copy.deepcopy(rec)


def _query_target_user_ids(conn, sql: str, params: tuple[Any, ...] = ()) -> list[int]:
    if conn is None:
        return []
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        return [int(r[0]) for r in rows if r and r[0]]
    except Exception:
        return []


def push_desktop_event_to_admins(
    conn,
    *,
    kind: str,
    title: str,
    body: str = "",
    route: str = "",
    payload: dict[str, Any] | None = None,
    exclude_user_id: int | None = None,
) -> int:
    uids = _query_target_user_ids(
        conn, "SELECT id FROM users WHERE role = 'admin' AND enabled = TRUE"
    )
    sent = 0
    for uid in uids:
        if exclude_user_id and uid == int(exclude_user_id):
            continue
        if push_desktop_event(uid, kind=kind, title=title, body=body, route=route, payload=payload):
            sent += 1
    return sent


def push_desktop_event_to_project_writers(
    conn,
    project_name: str,
    *,
    kind: str,
    title: str,
    body: str = "",
    route: str = "",
    payload: dict[str, Any] | None = None,
    exclude_user_id: int | None = None,
) -> int:
    uids = _query_target_user_ids(
        conn,
        """
        SELECT DISTINCT u.id
        FROM users u
        LEFT JOIN user_projects up ON up.user_id = u.id
        WHERE u.enabled = TRUE
          AND (u.role = 'admin' OR (up.project = %s AND up.access = 'write'))
        """,
        (str(project_name or ""),),
    )
    sent = 0
    for uid in uids:
        if exclude_user_id and uid == int(exclude_user_id):
            continue
        if push_desktop_event(uid, kind=kind, title=title, body=body, route=route, payload=payload):
            sent += 1
    return sent


@router.get("/api/client/events/poll")
def api_client_events_poll(limit: int = 10, user=Depends(current_user)):
    """桌面客户端轮询未投递实时事件（取出后原子标记已投递）。"""
    uid = int(user.get("id") or 0)
    lim = max(1, min(int(limit or 10), 20))
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_events_table(conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE desktop_events
                    SET delivered_at = now()
                    WHERE id IN (
                        SELECT id FROM desktop_events
                        WHERE user_id = %s AND delivered_at IS NULL
                        ORDER BY created_at ASC
                        LIMIT %s
                        FOR UPDATE SKIP LOCKED
                    )
                    RETURNING id, kind, title, body, route, payload, created_at
                    """,
                    (uid, lim),
                )
                rows = cur.fetchall()
            conn.commit()
        rows.sort(key=lambda r: r[0])
        events = [
            {
                "id": int(r[0]),
                "kind": r[1],
                "title": r[2],
                "body": r[3],
                "route": r[4],
                "payload": r[5] if isinstance(r[5], dict) else {},
                "created_at": _iso(r[6]),
            }
            for r in rows
        ]
        return {"ok": True, "events": events}

    now_s = _now_iso()
    events = []
    with _MEM_LOCK:
        for rec in _MEM_EVENTS:
            if rec["user_id"] == uid and not rec["delivered_at"]:
                rec["delivered_at"] = now_s
                events.append({
                    "id": rec["id"],
                    "kind": rec["kind"],
                    "title": rec["title"],
                    "body": rec["body"],
                    "route": rec["route"],
                    "payload": copy.deepcopy(rec["payload"]),
                    "created_at": rec["created_at"],
                })
                if len(events) >= lim:
                    break
    return {"ok": True, "events": events}
