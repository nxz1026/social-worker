"""v7 跨项目活动排期日历与 HMAC 签名只读 .ics 订阅路由。"""
from __future__ import annotations

import hashlib
import hmac
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse

from api import auth as _auth_mod
from api import keysafe as _keysafe
from api import state as api_state
from api.deps import current_user, db
from engine.v7 import db as _db, repo
from .v7_common import allowed_project_keys
from .v7_schemas import validate_date_range, validate_iso_date_str

log = logging.getLogger("social-work.v7.calendar")
router = APIRouter(prefix="/api/v7", tags=["v7-calendar"])


def _ics_secret() -> bytes:
    key = _keysafe._load_or_create_key(api_state.ROOT)
    master = key if isinstance(key, bytes) else str(key).encode("utf-8")
    return hmac.new(master, b"sw-ics-feed-key-v1", hashlib.sha256).digest()


def _sign_ics_token(user_id: int) -> str:
    msg = f"sw-ics-v1:{int(user_id)}".encode("utf-8")
    sig = hmac.new(_ics_secret(), msg, hashlib.sha256).hexdigest()[:24]
    return f"{int(user_id)}.{sig}"


def _verify_ics_token(token: str) -> int | None:
    parts = str(token or "").split(".", 1)
    if len(parts) != 2 or not parts[0].isdigit():
        return None
    uid = int(parts[0])
    expected = _sign_ics_token(uid)
    if hmac.compare_digest(str(token), expected):
        return uid
    return None


def _ics_escape(val: str) -> str:
    s = str(val or "").replace("\\", "\\\\").replace("\n", "\\n").replace(",", "\\,").replace(";", "\\;")
    return s.replace("\r", "")


def _collect_calendar_items(
    conn: Any,
    user: dict[str, Any],
    *,
    date_start: str = "",
    date_end: str = "",
) -> list[dict[str, Any]]:
    allowed = allowed_project_keys(user)
    projects = repo.list_projects(conn, allowed_projects=allowed)
    items: list[dict[str, Any]] = []
    ds = str(date_start or "").strip()
    de = str(date_end or "").strip()

    def _in_range(d: str) -> bool:
        if not d:
            return False
        if ds and d < ds:
            return False
        if de and d > de:
            return False
        return True

    for proj in projects:
        pid = proj["id"]
        pname = str(proj.get("short_name") or proj.get("slug") or proj.get("name") or "")
        pend = str(proj.get("period_end") or "").strip()
        if _in_range(pend):
            items.append({
                "id": f"dl-{pid}",
                "kind": "deadline",
                "title": f"结项截止：{pname}",
                "date": pend,
                "project_id": pid,
                "project_name": pname,
                "status": proj.get("status") or "active",
                "route": f"#/projects/{pid}",
            })
        for u in repo.list_units(conn, pid):
            if u.get("unit_kind") == "case":
                continue
            facts = repo.get_unit_facts(conn, u["id"]) or {}
            occ = str(facts.get("occurred_date") or "").strip()
            if _in_range(occ):
                items.append({
                    "id": f"u-{u['id']}",
                    "kind": "unit",
                    "title": str(u.get("title") or ""),
                    "date": occ,
                    "project_id": pid,
                    "project_name": pname,
                    "status": u.get("workflow_stage") or "draft",
                    "route": f"#/units/{u['id']}",
                })

    # 读取居民待回访提醒（严格按项目权限与 active 状态隔离）
    try:
        if allowed is None:
            rows = _db.fetchall_dict(
                conn,
                "SELECT id, name, next_follow_at FROM people "
                "WHERE status = 'active' AND next_follow_at IS NOT NULL "
                "AND CAST(next_follow_at AS TEXT) <> '' LIMIT 200",
            )
        else:
            proj_keys = set(allowed)
            for proj in projects:
                for k in (proj.get("id"), proj.get("slug"), proj.get("name")):
                    s = str(k or "").strip()
                    if s:
                        proj_keys.add(s)
            if proj_keys:
                sorted_keys = sorted(proj_keys)
                placeholders = ", ".join(["%s"] * len(sorted_keys))
                rows = _db.fetchall_dict(
                    conn,
                    f"""
                    SELECT p.id, p.name, p.next_follow_at
                    FROM people p
                    WHERE p.status = 'active'
                      AND p.next_follow_at IS NOT NULL
                      AND CAST(p.next_follow_at AS TEXT) <> ''
                      AND (
                        NOT EXISTS (SELECT 1 FROM person_projects pp WHERE pp.person_id = p.id)
                        OR EXISTS (SELECT 1 FROM person_projects pp WHERE pp.person_id = p.id AND pp.project IN ({placeholders}))
                      )
                    LIMIT 200
                    """,
                    tuple(sorted_keys),
                )
            else:
                rows = _db.fetchall_dict(
                    conn,
                    """
                    SELECT p.id, p.name, p.next_follow_at
                    FROM people p
                    WHERE p.status = 'active'
                      AND p.next_follow_at IS NOT NULL
                      AND CAST(p.next_follow_at AS TEXT) <> ''
                      AND NOT EXISTS (SELECT 1 FROM person_projects pp WHERE pp.person_id = p.id)
                    LIMIT 200
                    """,
                )
        for r in rows:
            raw_d = str(r.get("next_follow_at") or "").strip()[:10]
            if _in_range(raw_d):
                items.append({
                    "id": f"ppl-{r['id']}",
                    "kind": "followup",
                    "title": f"回访：{r.get('name') or '居民'}",
                    "date": raw_d,
                    "project_id": "",
                    "project_name": "居民通讯录",
                    "status": "pending",
                    "route": "#/people",
                })
    except Exception as exc:
        log.debug("日历读取居民待回访失败，已跳过: %s", exc)
        try:
            conn.rollback()
        except Exception:
            pass

    items.sort(key=lambda x: (x["date"], x["kind"], x["title"]))
    return items


@router.get("/calendar")
def api_v7_calendar(
    date_start: str = "",
    date_end: str = "",
    user=Depends(current_user),
    conn=Depends(db),
):
    """跨项目活动排期、结项截止日与居民待回访聚合日历。"""
    try:
        date_start = validate_iso_date_str(date_start) or ""
        date_end = validate_iso_date_str(date_end) or ""
        validate_date_range(date_start, date_end)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    items = _collect_calendar_items(conn, user, date_start=date_start, date_end=date_end)
    return {"total": len(items), "items": items}


@router.get("/calendar/ics-token")
def api_v7_calendar_ics_token(user=Depends(current_user)):
    """签发个人只读 .ics 日历订阅令牌（HMAC-SHA256，零额外建表）。"""
    uid = int(user.get("id") or 0)
    if uid <= 0:
        raise HTTPException(400, "无效用户身份")
    tok = _sign_ics_token(uid)
    return {"token": tok, "ics_path": f"/api/v7/calendar/{tok}.ics"}


@router.get(
    "/calendar/{token}.ics",
    response_class=PlainTextResponse,
    responses={
        200: {
            "description": "RFC 5545 日历订阅源",
            "content": {"text/calendar": {"schema": {"type": "string"}}},
        }
    },
)
def api_v7_calendar_ics_feed(token: str, conn=Depends(db)):
    """免登录只读 iCalendar (.ics) 订阅源，供手机/飞书/Google 日历订阅。"""
    uid = _verify_ics_token(token)
    if uid is None:
        raise HTTPException(403, "订阅令牌无效")
    row = _db.fetchone_dict(conn, "SELECT id, username, role, enabled FROM users WHERE id = %s", (uid,))
    if not row or not row.get("enabled"):
        raise HTTPException(403, "订阅账号不存在或已停用")
    user = {
        "id": row["id"],
        "username": row["username"],
        "role": row["role"],
        "projects": _auth_mod.user_projects(conn, row["id"], row["role"]),
    }
    items = _collect_calendar_items(conn, user)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//SocialWorker//v7 Calendar//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:社工工作台排期",
        "X-WR-TIMEZONE:Asia/Shanghai",
    ]
    for it in items:
        d_raw = str(it.get("date") or "").replace("-", "")
        if len(d_raw) != 8 or not d_raw.isdigit():
            continue
        summary = f"[{it['project_name']}] {it['title']}" if it.get("project_name") else it["title"]
        lines.extend([
            "BEGIN:VEVENT",
            f"UID:{it['id']}@social-worker",
            f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{d_raw}",
            f"SUMMARY:{_ics_escape(summary)}",
            f"DESCRIPTION:{_ics_escape('来源：社工工作台 ' + str(it.get('kind') or ''))}",
            "END:VEVENT",
        ])
    lines.append("END:VCALENDAR")
    return PlainTextResponse(
        "\r\n".join(lines) + "\r\n",
        media_type="text/calendar; charset=utf-8",
        headers={"Cache-Control": "private, no-store"},
    )
