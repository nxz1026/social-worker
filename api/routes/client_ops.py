"""桌面客户端遥测日志、实时通知事件队列与自建 Tauri Updater 更新源。

安全约束：
- 日志落库前统一脱敏，剔除任何 x-token / password / bearer / sk-sw- 片段；
- 管理员查询日志仅允许 admin 的 Web 登录会话（与所有管理端点口径一致，拒绝 API Key）；
- 更新包下载严格校验安全文件名，禁止目录穿越。
"""
from __future__ import annotations

import copy
import json
import logging
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from api import db as _db, state as api_state
from api.deps import current_user, require_admin

router = APIRouter()

log = logging.getLogger(__name__)

_ALLOWED_LEVELS = {"debug", "info", "warn", "warning", "error"}
_ALLOWED_DL_SUFFIXES = {".exe", ".msi", ".sig", ".zip"}
_SECRET_RE = re.compile(r"(sk-sw-[A-Za-z0-9_-]+|bearer\s+[A-Za-z0-9._-]+)", re.I)

_MEM_LOCK = threading.Lock()
_MEM_LOGS: list[dict[str, Any]] = []
_MEM_LOG_SEQ = 0
_MEM_EVENTS: list[dict[str, Any]] = []
_MEM_EVENT_SEQ = 0
_EVENTS_TABLE_LOCK = threading.Lock()
_EVENTS_TABLE_READY = False
ROOT: Path | None = None


def reset_memory_store() -> None:
    """仅用于单元测试隔离。"""
    global _MEM_LOG_SEQ, _MEM_EVENT_SEQ, _EVENTS_TABLE_READY
    with _MEM_LOCK:
        _MEM_LOGS.clear()
        _MEM_EVENTS.clear()
        _MEM_LOG_SEQ = 0
        _MEM_EVENT_SEQ = 0
    with _EVENTS_TABLE_LOCK:
        _EVENTS_TABLE_READY = False


def _use_pg() -> tuple[bool, str]:
    dsn = str(api_state.PG_DSN or "").strip()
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
    user=Depends(require_admin),
):
    """管理员检索桌面客户端上报日志（仅限 admin Web 登录会话，与全部管理接口一致）。"""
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


# ---------- 自建 Tauri 2 官方自动更新源 ----------

def _releases_dir() -> Path:
    base = ROOT if ROOT is not None else api_state.ROOT
    return Path(base) / "state" / "desktop-releases"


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


@router.get(
    "/api/public/desktop/download/{filename}",
    response_class=FileResponse,
    responses={
        200: {
            "description": "签名后的桌面安装包二进制流",
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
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
    with _EVENTS_TABLE_LOCK:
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
                    read_at      timestamptz,
                    created_at   timestamptz NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute("ALTER TABLE desktop_events ADD COLUMN IF NOT EXISTS read_at timestamptz")
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_desktop_events_user_pending
                    ON desktop_events (user_id, delivered_at, created_at ASC)
                """
            )
        conn.commit()
        _EVENTS_TABLE_READY = True


def _insert_pg_event(
    conn,
    uid: int,
    clean_kind: str,
    clean_title: str,
    clean_body: str,
    clean_route: str,
    clean_payload: dict[str, Any],
) -> dict[str, Any]:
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


def push_desktop_event(
    user_id: int,
    *,
    kind: str,
    title: str,
    body: str = "",
    route: str = "",
    payload: dict[str, Any] | None = None,
    conn: Any = None,
) -> dict[str, Any] | None:
    """向指定用户投递一条桌面实时通知事件（复用调用方连接防连接池死锁，异常不阻断主流程）。"""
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
            if conn is not None:
                return _insert_pg_event(conn, uid, clean_kind, clean_title, clean_body, clean_route, clean_payload)
            from api.db import get_conn
            with get_conn(dsn) as own_conn:
                return _insert_pg_event(own_conn, uid, clean_kind, clean_title, clean_body, clean_route, clean_payload)
        except Exception as exc:
            log.warning("投递桌面事件失败 (user_id=%s, kind=%s): %s", uid, clean_kind, exc)
            if conn is not None:
                try:
                    conn.rollback()
                except Exception:
                    pass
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


def _expand_project_keys(conn, project_name: str) -> list[str]:
    base = str(project_name or "").strip()
    keys: set[str] = {base} if base else set()
    if conn is None or not base:
        return sorted(keys)
    try:
        from engine.v7 import db as _v7_db, repo as _v7_repo
        proj = _v7_repo.get_project(conn, base)
        if proj:
            for k in (proj.get("id"), proj.get("slug"), proj.get("name")):
                s = str(k or "").strip()
                if s:
                    keys.add(s)
            for r in _v7_db.fetchall_dict(
                conn, "SELECT alias_name FROM v7_project_aliases WHERE project_id = %s", (proj["id"],)
            ):
                s = str(r.get("alias_name") or "").strip()
                if s:
                    keys.add(s)
    except Exception as exc:
        log.debug("展开项目通知键失败 (%s): %s", base, exc)
        try:
            conn.rollback()
        except Exception:
            pass
    return sorted(keys)


def _query_target_user_ids(conn, sql: str, params: tuple[Any, ...] = ()) -> list[int]:
    if conn is None:
        return []
    try:
        with conn.cursor() as cur:
            cur.execute(sql, params)
            rows = cur.fetchall()
        return [int(r[0]) for r in rows if r and r[0]]
    except Exception as exc:
        log.warning("查询通知目标用户失败: %s", exc)
        try:
            conn.rollback()
        except Exception:
            pass
        return []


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
    keys = _expand_project_keys(conn, project_name)
    if keys:
        placeholders = ", ".join(["%s"] * len(keys))
        uids = _query_target_user_ids(
            conn,
            f"""
            SELECT DISTINCT u.id
            FROM users u
            LEFT JOIN user_projects up ON up.user_id = u.id
            WHERE u.enabled = TRUE
              AND (u.role = 'admin' OR (up.project IN ({placeholders}) AND up.access = 'write'))
            """,
            tuple(keys),
        )
    else:
        uids = _query_target_user_ids(
            conn,
            "SELECT DISTINCT id FROM users WHERE enabled = TRUE AND role = 'admin'",
        )
    sent = 0
    for uid in uids:
        if exclude_user_id and uid == int(exclude_user_id):
            continue
        if push_desktop_event(uid, kind=kind, title=title, body=body, route=route, payload=payload, conn=conn):
            sent += 1
    return sent


def push_desktop_event_to_reviewers(
    conn,
    project_name: str,
    *,
    kind: str,
    title: str,
    body: str = "",
    route: str = "#/dashboard",
    payload: Optional[dict[str, Any]] = None,
    exclude_user_id: Optional[int] = None,
) -> int:
    """通知全部启用中的 admin 与被授权该项目的 supervisor。"""
    keys = _expand_project_keys(conn, project_name)
    if keys:
        placeholders = ", ".join(["%s"] * len(keys))
        uids = _query_target_user_ids(
            conn,
            f"""
            SELECT DISTINCT u.id
            FROM users u
            LEFT JOIN user_projects up ON up.user_id = u.id
            WHERE u.enabled = TRUE
              AND (u.role = 'admin' OR (u.role = 'supervisor' AND up.project IN ({placeholders})))
            """,
            tuple(keys),
        )
    else:
        uids = _query_target_user_ids(
            conn,
            "SELECT DISTINCT id FROM users WHERE enabled = TRUE AND role = 'admin'",
        )
    sent = 0
    for uid in uids:
        if exclude_user_id and uid == int(exclude_user_id):
            continue
        if push_desktop_event(uid, kind=kind, title=title, body=body, route=route, payload=payload, conn=conn):
            sent += 1
    return sent


@router.get("/api/notifications")
def api_list_notifications(limit: int = 30, unread_only: bool = False, user=Depends(current_user)):
    """非破坏性持久站内通知列表（同时覆盖 Web、移动 PWA 与桌面端）。"""
    uid = int(user.get("id") or 0)
    lim = max(1, min(int(limit or 30), 100))
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn
        with get_conn(dsn) as conn:
            _ensure_events_table(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT COUNT(*) FROM desktop_events WHERE user_id = %s AND read_at IS NULL",
                    (uid,),
                )
                unread_cnt = int((cur.fetchone() or [0])[0] or 0)
                where_unread = "AND read_at IS NULL" if unread_only else ""
                cur.execute(
                    f"""
                    SELECT id, kind, title, body, route, payload, read_at, created_at
                    FROM desktop_events
                    WHERE user_id = %s {where_unread}
                    ORDER BY id DESC
                    LIMIT %s
                    """,
                    (uid, lim),
                )
                rows = cur.fetchall()
        items = [
            {
                "id": int(r[0]),
                "kind": r[1],
                "title": r[2],
                "body": r[3],
                "route": r[4],
                "payload": r[5] if isinstance(r[5], dict) else {},
                "read_at": _iso(r[6]) if r[6] else "",
                "created_at": _iso(r[7]),
            }
            for r in rows
        ]
        return {"unread_count": unread_cnt, "items": items}

    with _MEM_LOCK:
        mine = [r for r in _MEM_EVENTS if r["user_id"] == uid]
        unread_cnt = sum(1 for r in mine if not r.get("read_at"))
        if unread_only:
            mine = [r for r in mine if not r.get("read_at")]
        mine = sorted(mine, key=lambda r: r["id"], reverse=True)[:lim]
        items = [
            {
                "id": rec["id"],
                "kind": rec["kind"],
                "title": rec["title"],
                "body": rec["body"],
                "route": rec["route"],
                "payload": copy.deepcopy(rec["payload"]),
                "read_at": rec.get("read_at") or "",
                "created_at": rec["created_at"],
            }
            for rec in mine
        ]
    return {"unread_count": unread_cnt, "items": items}


class MarkNotificationsReadBody(BaseModel):
    all: bool = False
    ids: list[int] = Field(default_factory=list)


@router.post("/api/notifications/read")
def api_mark_notifications_read(body: MarkNotificationsReadBody | None = None, user=Depends(current_user)):
    uid = int(user.get("id") or 0)
    if isinstance(body, dict):
        payload = MarkNotificationsReadBody.model_validate(body)
    else:
        payload = body or MarkNotificationsReadBody()
    mark_all = bool(payload.all)
    ids = [int(x) for x in payload.ids]
    use_pg, dsn = _use_pg()
    if use_pg:
        from api.db import get_conn
        with get_conn(dsn) as conn:
            _ensure_events_table(conn)
            with conn.cursor() as cur:
                if mark_all:
                    cur.execute("UPDATE desktop_events SET read_at = now() WHERE user_id = %s AND read_at IS NULL", (uid,))
                elif ids:
                    cur.execute(
                        "UPDATE desktop_events SET read_at = now() WHERE user_id = %s AND id = ANY(%s) AND read_at IS NULL",
                        (uid, ids),
                    )
            conn.commit()
        return {"ok": True}
    now_s = _now_iso()
    with _MEM_LOCK:
        for rec in _MEM_EVENTS:
            if rec["user_id"] == uid and not rec.get("read_at"):
                if mark_all or rec["id"] in ids:
                    rec["read_at"] = now_s
    return {"ok": True}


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
