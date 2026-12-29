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
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from pydantic import BaseModel, Field

from api import db as _db
from api.deps import current_user, require_admin
from api.state import PG_DSN, ROOT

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
_EVENTS_TABLE_READY = False


def reset_memory_store() -> None:
    """仅用于单元测试隔离。"""
    global _MEM_LOG_SEQ, _MEM_EVENT_SEQ
    with _MEM_LOCK:
        _MEM_LOGS.clear()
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


# ---------- 官网公开访问记录 ----------

_LANDING_VISIT_LOCK = threading.Lock()
_LANDING_VISIT_HEADER = "time_bjt\tip\tsource\tpath\treferrer\tua\n"


class LandingVisitBody(BaseModel):
    path: str = Field(default="/", max_length=300)
    referrer: str = Field(default="", max_length=500)
    query: str = Field(default="", max_length=500)
    lang: str = Field(default="zh", max_length=16)


def _tsv_clean(value: Any, limit: int | None = None) -> str:
    text = str(value if value is not None else "")
    text = text.replace("\t", " ").replace("\r", " ").replace("\n", " ")
    text = " ".join(text.split())
    if limit is not None:
        text = text[:limit]
    return text


def _landing_visit_ip(request: Request) -> str:
    cf = (request.headers.get("cf-connecting-ip") or "").strip()
    if cf:
        return cf
    xff = (request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        first = xff.split(",")[0].strip()
        if first:
            return first
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client else None
    if host:
        return str(host)
    return "unknown"


def _landing_visit_source(query: str, referrer: str) -> str:
    raw_q = str(query or "").strip().lstrip("?")
    if raw_q:
        try:
            vals = parse_qs(raw_q).get("utm_source") or []
            if vals and str(vals[0]).strip():
                return str(vals[0]).strip()
        except Exception:
            pass
    ref = str(referrer or "").strip()
    if ref:
        try:
            netloc = urlparse(ref).netloc.strip()
            if netloc:
                return netloc
        except Exception:
            pass
    return "direct"


@router.post("/api/public/landing-visit")
async def api_public_landing_visit(request: Request, body: Optional[LandingVisitBody] = None):
    """记录官网访问（公开、非阻塞、任何失败都不影响官网）。"""
    payload = body or LandingVisitBody()
    try:
        now = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
        ip = _tsv_clean(_landing_visit_ip(request), limit=64)
        source = _tsv_clean(_landing_visit_source(payload.query, payload.referrer), limit=120)
        path = _tsv_clean(payload.path or "/", limit=300)
        referrer = _tsv_clean(payload.referrer, limit=500)
        ua = _tsv_clean(request.headers.get("user-agent") or "", limit=160)
        line = "\t".join([now, ip, source, path, referrer, ua]) + "\n"
        target = Path(os.environ.get("SW_LANDING_VISITS_LOG") or "/home/ubuntu/DSH/landing-visits.txt")

        def _append() -> None:
            with _LANDING_VISIT_LOCK:
                target.parent.mkdir(parents=True, exist_ok=True)
                need_header = (not target.is_file()) or target.stat().st_size == 0
                with target.open("a", encoding="utf-8") as fh:
                    if need_header:
                        fh.write(_LANDING_VISIT_HEADER)
                    fh.write(line)

        from starlette.concurrency import run_in_threadpool
        await run_in_threadpool(_append)
        return {"ok": True}
    except Exception as exc:  # noqa: BLE001
        log.warning("landing visit log failed: %s", exc)
        return {"ok": False}
