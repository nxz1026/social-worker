"""飞书现场轻入口核心编排：账号绑定、4 小时采集会话、防抖传图、语音速记与一键出简报。

所有写入严格经由工作台 RBAC（role + user_projects）与 audit_log，不绕过安全边界。
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from engine import activity as _activity
from engine import feishu_client as _feishu
from engine import field_notes as _field_notes
from engine import photos as _photos
from engine import projects as _projects

log = logging.getLogger("socialwork.feishu_field")

_TZ = timezone(timedelta(hours=8))
SESSION_TTL_SECONDS = 4 * 3600
BIND_TOKEN_TTL_SECONDS = 15 * 60
PHOTO_DEBOUNCE_SECONDS = 3.0

_MEM_LOCK = threading.Lock()
_SEEN_EVENTS: dict[str, float] = {}
_BIND_TOKENS: dict[str, dict[str, Any]] = {}
_MEM_BINDINGS: dict[str, dict[str, Any]] = {}
_MEM_SESSIONS: dict[str, dict[str, Any]] = {}
_DEBOUNCE_TIMERS: dict[str, threading.Timer] = {}


def _public_base_url() -> str:
    return (os.environ.get("SOCIALWORK_PUBLIC_URL") or "https://shegong.me").rstrip("/")


# --------------------------------------------------------------------------
# 事件去重（防止飞书 Webhook 重试导致重复落盘）
# --------------------------------------------------------------------------

def mark_event_seen(event_id: str, ttl_seconds: float = 600.0) -> bool:
    """首次见到 event_id 返回 True；重复事件返回 False。"""
    eid = str(event_id or "").strip()
    if not eid:
        return True
    now = time.time()
    with _MEM_LOCK:
        if eid in _SEEN_EVENTS and _SEEN_EVENTS[eid] > now:
            return False
        _SEEN_EVENTS[eid] = now + ttl_seconds
        if len(_SEEN_EVENTS) > 2000:
            expired = [k for k, exp in _SEEN_EVENTS.items() if exp <= now]
            for k in expired:
                _SEEN_EVENTS.pop(k, None)
    return True


# --------------------------------------------------------------------------
# 账号绑定（open_id <-> user_id）
# --------------------------------------------------------------------------

def _prune_bind_tokens(now: float) -> None:
    """清理已过期的绑定 token（调用方需持有 _MEM_LOCK）。"""
    expired = [k for k, v in _BIND_TOKENS.items()
               if float(v.get("expires_at") or 0) <= now]
    for k in expired:
        _BIND_TOKENS.pop(k, None)


def create_bind_token(open_id: str, tenant_key: str = "") -> str:
    tok = secrets.token_urlsafe(24)
    now = time.time()
    with _MEM_LOCK:
        _prune_bind_tokens(now)
        _BIND_TOKENS[tok] = {
            "open_id": open_id,
            "tenant_key": tenant_key,
            "expires_at": now + BIND_TOKEN_TTL_SECONDS,
        }
    return tok


def consume_bind_token(token: str) -> dict[str, Any] | None:
    tok = str(token or "").strip()
    if not tok:
        return None
    now = time.time()
    with _MEM_LOCK:
        _prune_bind_tokens(now)
        rec = _BIND_TOKENS.pop(tok, None)
    if not rec or rec["expires_at"] < now:
        return None
    return rec


def bind_feishu_user(
    conn,
    user_id: int,
    open_id: str,
    tenant_key: str = "",
    allow_reassign: bool = False,
) -> dict[str, Any]:
    oid = str(open_id or "").strip()
    if not oid:
        raise ValueError("open_id 不能为空")
    if conn is None:
        with _MEM_LOCK:
            prev = _MEM_BINDINGS.get(oid)
            if (
                prev is not None
                and int(prev.get("user_id") or 0) != int(user_id)
                and not allow_reassign
            ):
                raise ValueError("该飞书账号已绑定其他工作台用户，请先解绑")
            rec = {"open_id": oid, "user_id": int(user_id), "tenant_key": tenant_key}
            _MEM_BINDINGS[oid] = rec
            return rec
    with conn.cursor() as cur:
        cur.execute(
            "SELECT user_id FROM user_feishu_bindings WHERE open_id = %s",
            (oid,),
        )
        existing = cur.fetchone()
        if (
            existing is not None
            and int(existing[0]) != int(user_id)
            and not allow_reassign
        ):
            raise ValueError("该飞书账号已绑定其他工作台用户，请先解绑")
        cur.execute(
            """
            INSERT INTO user_feishu_bindings (open_id, user_id, tenant_key)
            VALUES (%s, %s, %s)
            ON CONFLICT (open_id) DO UPDATE
                SET user_id = EXCLUDED.user_id,
                    tenant_key = EXCLUDED.tenant_key,
                    bound_at = now()
            """,
            (oid, int(user_id), str(tenant_key or "")),
        )
    conn.commit()
    return {"open_id": oid, "user_id": int(user_id), "tenant_key": str(tenant_key or "")}


def get_user_bindings(conn, user_id: int) -> list[dict[str, Any]]:
    if conn is None:
        with _MEM_LOCK:
            return [dict(v) for v in _MEM_BINDINGS.values() if v["user_id"] == int(user_id)]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT open_id, tenant_key, bound_at FROM user_feishu_bindings WHERE user_id=%s ORDER BY bound_at DESC",
            (int(user_id),),
        )
        rows = cur.fetchall()
    return [{"open_id": r[0], "tenant_key": r[1], "bound_at": str(r[2])} for r in rows]


def delete_user_binding(conn, user_id: int, open_id: str = "") -> int:
    if conn is None:
        with _MEM_LOCK:
            keys = [
                k for k, v in _MEM_BINDINGS.items()
                if v["user_id"] == int(user_id) and (not open_id or k == open_id)
            ]
            for k in keys:
                _MEM_BINDINGS.pop(k, None)
            return len(keys)
    with conn.cursor() as cur:
        if open_id:
            cur.execute(
                "DELETE FROM user_feishu_bindings WHERE user_id=%s AND open_id=%s",
                (int(user_id), open_id),
            )
        else:
            cur.execute("DELETE FROM user_feishu_bindings WHERE user_id=%s", (int(user_id),))
        cnt = cur.rowcount or 0
    conn.commit()
    return cnt


def resolve_bound_user(conn, open_id: str) -> dict[str, Any] | None:
    """把飞书 open_id 映射为工作台有效用户（含 role 与项目权限字典）。"""
    oid = str(open_id or "").strip()
    if not oid:
        return None
    if conn is None:
        with _MEM_LOCK:
            rec = _MEM_BINDINGS.get(oid)
            return dict(rec["user"]) if (rec and isinstance(rec.get("user"), dict)) else None

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT u.id, u.username, u.role, u.enabled, COALESCE(u.real_name, '')
            FROM user_feishu_bindings b
            JOIN users u ON u.id = b.user_id
            WHERE b.open_id = %s
            """,
            (oid,),
        )
        row = cur.fetchone()
    if not row or not row[3]:
        return None
    from api.auth import user_projects

    uid, username, role, _enabled, real_name = row
    return {
        "id": uid,
        "username": username,
        "real_name": real_name,
        "role": role,
        "projects": user_projects(conn, uid, role),
        "auth_type": "feishu",
    }


# --------------------------------------------------------------------------
# 现场采集会话（4 小时上下文）
# --------------------------------------------------------------------------

def get_active_session(conn, open_id: str) -> dict[str, Any] | None:
    now = time.time()
    if conn is None:
        with _MEM_LOCK:
            s = _MEM_SESSIONS.get(open_id)
            if not s or s["expires_at"] < now:
                return None
            return dict(s)
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT open_id, user_id, project, activity, mode, card_message_id,
                   photo_count, note_count, expires_at, updated_at
            FROM feishu_field_sessions WHERE open_id=%s
            """,
            (open_id,),
        )
        row = cur.fetchone()
    if not row or float(row[8]) < now:
        return None
    return {
        "open_id": row[0],
        "user_id": row[1],
        "project": row[2],
        "activity": row[3],
        "mode": row[4] or "normal",
        "card_message_id": row[5] or "",
        "photo_count": int(row[6] or 0),
        "note_count": int(row[7] or 0),
        "expires_at": float(row[8]),
        "updated_at": float(row[9]),
    }


def save_active_session(conn, session: dict[str, Any]) -> dict[str, Any]:
    now = time.time()
    rec = {
        "open_id": str(session["open_id"]),
        "user_id": int(session["user_id"]),
        "project": str(session["project"]),
        "activity": str(session["activity"]),
        "mode": str(session.get("mode") or "normal"),
        "card_message_id": str(session.get("card_message_id") or ""),
        "photo_count": int(session.get("photo_count") or 0),
        "note_count": int(session.get("note_count") or 0),
        "expires_at": float(session.get("expires_at") or (now + SESSION_TTL_SECONDS)),
        "updated_at": now,
    }
    if conn is None:
        with _MEM_LOCK:
            _MEM_SESSIONS[rec["open_id"]] = rec
            return dict(rec)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO feishu_field_sessions
                (open_id, user_id, project, activity, mode, card_message_id,
                 photo_count, note_count, expires_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (open_id) DO UPDATE SET
                user_id = EXCLUDED.user_id,
                project = EXCLUDED.project,
                activity = EXCLUDED.activity,
                mode = EXCLUDED.mode,
                card_message_id = EXCLUDED.card_message_id,
                photo_count = EXCLUDED.photo_count,
                note_count = EXCLUDED.note_count,
                expires_at = EXCLUDED.expires_at,
                updated_at = EXCLUDED.updated_at
            """,
            (
                rec["open_id"], rec["user_id"], rec["project"], rec["activity"],
                rec["mode"], rec["card_message_id"], rec["photo_count"], rec["note_count"],
                rec["expires_at"], rec["updated_at"],
            ),
        )
    conn.commit()
    return rec


def clear_active_session(conn, open_id: str) -> None:
    if conn is None:
        with _MEM_LOCK:
            _MEM_SESSIONS.pop(open_id, None)
        return
    with conn.cursor() as cur:
        cur.execute("DELETE FROM feishu_field_sessions WHERE open_id=%s", (open_id,))
    conn.commit()


# --------------------------------------------------------------------------
# 互动卡片构建
# --------------------------------------------------------------------------

def build_bind_card(bind_url: str) -> dict[str, Any]:
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": "绑定社工工作台账号"},
            "template": "turquoise",
        },
        "elements": [
            {
                "tag": "markdown",
                "content": "首次在飞书使用**活动现场采集**，请先绑定你的社工工作台账号（15 分钟内有效）。绑定后即可直接在聊天框发图、发语音记现场，并一键生成简报。",
            },
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "立即绑定工作台账号"},
                        "type": "primary",
                        "url": bind_url,
                    }
                ],
            },
        ],
    }


def list_writable_activities(user: dict[str, Any], limit: int = 12) -> list[dict[str, str]]:
    """列出用户有写权限的项目下近期活动，优先按修改时间倒序排列。"""
    if user.get("role") not in ("admin", "editor"):
        return []
    allowed = user.get("projects") or {}
    items: list[tuple[float, dict[str, str]]] = []
    for proj in _projects.list_projects():
        pname = proj.get("name") or ""
        if user.get("role") != "admin" and allowed.get(pname) != "write":
            continue
        pdir = Path(_projects.PROJECTS_ROOT) / pname / "活动"
        if not pdir.is_dir():
            continue
        for adir in pdir.iterdir():
            if not adir.is_dir() or adir.name.startswith("."):
                continue
            try:
                mtime = adir.stat().st_mtime
            except OSError:
                mtime = 0.0
            items.append((mtime, {"project": pname, "short": proj.get("short") or pname, "activity": adir.name}))
    items.sort(key=lambda x: x[0], reverse=True)
    return [x[1] for x in items[:limit]]


def build_picker_card(activities: list[dict[str, str]]) -> dict[str, Any]:
    if not activities:
        return {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": "活动现场采集"},
                "template": "grey",
            },
            "elements": [{"tag": "markdown", "content": "当前账号下暂无可写活动目录，请先在工作台创建项目与活动。"}],
        }
    actions = []
    for item in activities[:10]:
        label = f"{item['short']} · {item['activity']}"
        actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": label[:40]},
            "type": "default",
            "value": {
                "action": "select_activity",
                "project": item["project"],
                "activity": item["activity"],
            },
        })
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": "选择本场采集活动"},
            "template": "green",
        },
        "elements": [
            {
                "tag": "markdown",
                "content": "请选择正在开展的活动（绑定后 4 小时内，直接发照片、文字或语音都会自动归入该活动）：",
            },
            {"tag": "action", "actions": actions},
        ],
    }


def build_progress_card(session: dict[str, Any], last_event: str = "") -> dict[str, Any]:
    mode_label = "📦 物资照模式" if session.get("mode") == "materials" else "📷 现场活动照模式"
    toggle_label = "切回现场照" if session.get("mode") == "materials" else "切换为物资照"
    now_str = datetime.now(_TZ).strftime("%H:%M:%S")
    body = (
        f"**项目**：{session['project']}\n"
        f"**活动**：{session['activity']}\n"
        f"**当前模式**：{mode_label}\n"
        f"**采集统计**：照片 **{session.get('photo_count', 0)}** 张 · 现场速记 **{session.get('note_count', 0)}** 条（更新于 {now_str}）"
    )
    if last_event:
        body += f"\n**最新动态**：{last_event}"
    body += "\n\n直接发送图片（建议勾选原图）、文字或语音即可自动收录。"
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": "现场采集中 · 社工工作台"},
            "template": "green",
        },
        "elements": [
            {"tag": "markdown", "content": body},
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": toggle_label},
                        "type": "default",
                        "value": {"action": "toggle_mode"},
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "结束采集 · 生成简报草稿"},
                        "type": "primary",
                        "value": {"action": "generate_brief"},
                    },
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "切换活动"},
                        "type": "default",
                        "value": {"action": "switch_activity"},
                    },
                ],
            },
        ],
    }


def build_brief_done_card(
    project: str,
    activity: str,
    result: dict[str, Any] | None,
    error: str = "",
) -> dict[str, Any]:
    import urllib.parse

    url = (
        f"{_public_base_url()}/app/#/project/{urllib.parse.quote(project)}"
        f"/activity/{urllib.parse.quote(activity)}"
    )
    if error:
        return {
            "config": {"wide_screen_mode": True},
            "header": {
                "title": {"tag": "plain_text", "content": "简报生成失败"},
                "template": "red",
            },
            "elements": [
                {"tag": "markdown", "content": f"**活动**：{project} / {activity}\n**原因**：{error}"},
                {
                    "tag": "action",
                    "actions": [{"tag": "button", "text": {"tag": "plain_text", "content": "打开工作台查看"}, "url": url}],
                },
            ],
        }
    res = result or {}
    sc = res.get("self_check") or {}
    score = sc.get("score")
    imgs = res.get("images", 0)
    path = res.get("path", "")
    preview = str(res.get("preview") or "").strip()[:260]
    info = f"**活动**：{project} / {activity}\n**落盘文件**：`{path}`\n**配图数**：{imgs} 张"
    if score is not None:
        info += f" · **自检分**：{score}"
    if preview:
        info += f"\n\n**草稿节选**：\n{preview}…"
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": "简报草稿已就绪"},
            "template": "turquoise",
        },
        "elements": [
            {"tag": "markdown", "content": info},
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "去工作台审阅与下载"},
                        "type": "primary",
                        "url": url,
                    }
                ],
            },
        ],
    }


# --------------------------------------------------------------------------
# 防抖刷新进度卡片
# --------------------------------------------------------------------------

def _refresh_card_now(session: dict[str, Any], last_event: str) -> None:
    card = build_progress_card(session, last_event=last_event)
    mid = session.get("card_message_id") or ""
    if mid:
        try:
            _feishu.patch_card(mid, card)
            return
        except Exception as exc:
            log.warning("原地更新飞书卡片失败，降级新发：%s", exc)
    try:
        _feishu.send_card(session["open_id"], card)
    except Exception as exc:
        log.warning("发送飞书进度卡片失败：%s", exc)


def _schedule_card_refresh(
    session: dict[str, Any],
    last_event: str,
    *,
    debounce_seconds: float = PHOTO_DEBOUNCE_SECONDS,
) -> None:
    if debounce_seconds <= 0:
        _refresh_card_now(session, last_event)
        return
    oid = session["open_id"]
    snap = dict(session)

    def _fire():
        with _MEM_LOCK:
            _DEBOUNCE_TIMERS.pop(oid, None)
        _refresh_card_now(snap, last_event)

    with _MEM_LOCK:
        prev = _DEBOUNCE_TIMERS.pop(oid, None)
        if prev is not None:
            prev.cancel()
        t = threading.Timer(debounce_seconds, _fire)
        t.daemon = True
        _DEBOUNCE_TIMERS[oid] = t
        t.start()


# --------------------------------------------------------------------------
# 照片落盘（复用 engine.photos 压缩 + sha256 去重）
# --------------------------------------------------------------------------

def _ingest_field_photo(act_dir: Path, raw_bytes: bytes, *, mode: str = "normal") -> tuple[bool, str]:
    """将飞书现场照片压缩去重后落入活动照片目录。返回 (是否新增落盘, 文件名或跳过原因)。"""
    subdir = "10-物资照片资料" if mode == "materials" else "11-活动照片资料"
    target_dir = act_dir / subdir
    target_dir.mkdir(parents=True, exist_ok=True)

    sha = hashlib.sha256(raw_bytes).hexdigest()
    # 轻量 L2 内容去重：检查目标目录已有文件 sha256
    for existing in target_dir.iterdir():
        if existing.is_file() and existing.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            try:
                if hashlib.sha256(existing.read_bytes()).hexdigest() == sha:
                    return False, f"重复照片已跳过（与 {existing.name} 相同）"
            except OSError:
                continue

    stamp = datetime.now(_TZ).strftime("%Y%m%d_%H%M%S")
    fname = f"feishu_{stamp}_{sha[:6]}.jpg"
    dst = target_dir / fname
    dst.write_bytes(raw_bytes)
    try:
        _photos.compress_image(dst, dst)
    except Exception:
        pass
    return True, f"{subdir}/{fname}"


# --------------------------------------------------------------------------
# 主事件分发：消息事件 & 卡片回调
# --------------------------------------------------------------------------

def _extract_text(content_raw: str) -> str:
    try:
        obj = json.loads(content_raw or "{}")
        return str(obj.get("text") or "").strip()
    except Exception:
        return str(content_raw or "").strip()


def _check_project_write(user: dict[str, Any], project: str) -> bool:
    if user.get("role") == "admin":
        return True
    if user.get("role") != "editor":
        return False
    return (user.get("projects") or {}).get(project) == "write"


def handle_message_event(
    payload: dict[str, Any],
    *,
    conn=None,
    debounce_seconds: float = PHOTO_DEBOUNCE_SECONDS,
) -> dict[str, Any]:
    """处理飞书 `im.message.receive_v1` 事件。"""
    header = payload.get("header") or {}
    event_id = str(header.get("event_id") or "")
    tenant_key = str(header.get("tenant_key") or "")
    if event_id and not mark_event_seen(event_id):
        return {"ok": True, "ignored": "duplicate_event"}

    event = payload.get("event") or {}
    sender = (event.get("sender") or {}).get("sender_id") or {}
    open_id = str(sender.get("open_id") or "").strip()
    msg = event.get("message") or {}
    msg_id = str(msg.get("message_id") or "")
    msg_type = str(msg.get("message_type") or "")
    content_raw = str(msg.get("content") or "{}")

    if not open_id:
        return {"ok": True, "ignored": "missing_open_id"}

    user = resolve_bound_user(conn, open_id)
    if not user:
        tok = create_bind_token(open_id, tenant_key=tenant_key)
        bind_url = f"{_public_base_url()}/app/#/settings/credentials?feishu_bind={tok}"
        _feishu.send_card(open_id, build_bind_card(bind_url))
        return {"ok": True, "action": "prompt_bind"}

    session = get_active_session(conn, open_id)

    if msg_type == "text":
        text = _extract_text(content_raw)
        if text in ("/现场", "现场采集", "/start", "开始采集"):
            acts = list_writable_activities(user)
            _feishu.send_card(open_id, build_picker_card(acts))
            return {"ok": True, "action": "send_picker", "count": len(acts)}

        if not session:
            acts = list_writable_activities(user)
            _feishu.send_card(open_id, build_picker_card(acts))
            return {"ok": True, "action": "send_picker_no_session"}

        if text in ("物资", "【物资】", "/物资"):
            session["mode"] = "materials"
            session = save_active_session(conn, session)
            _refresh_card_now(session, "已切换至物资照模式")
            return {"ok": True, "action": "mode_materials"}

        if text in ("现场", "现场照", "【现场】", "/现场照"):
            session["mode"] = "normal"
            session = save_active_session(conn, session)
            _refresh_card_now(session, "已切回现场活动照模式")
            return {"ok": True, "action": "mode_normal"}

        if text in ("结束", "退出", "/stop"):
            clear_active_session(conn, open_id)
            _feishu.send_message(
                open_id,
                "text",
                {"text": f"已结束「{session['activity']}」现场采集（共收照片 {session['photo_count']} 张、速记 {session['note_count']} 条）。"},
            )
            return {"ok": True, "action": "session_cleared"}

        if not _check_project_write(user, session["project"]):
            return {"ok": False, "error": "无该项目写权限"}

        act_dir = _projects.activity_dir(session["project"], session["activity"])
        note = _field_notes.append_field_note(
            act_dir,
            text,
            author=user.get("real_name") or user.get("username") or "",
            source="feishu_text",
        )
        session["note_count"] = int(session.get("note_count") or 0) + 1
        session = save_active_session(conn, session)
        if conn is not None:
            from api.shared import audit as _audit_mod
            _audit_mod.audit(
                conn, user["id"], "feishu_field_note",
                project=session["project"], target=session["activity"],
                detail={"source": "feishu_text", "note_id": note["id"]},
            )
        _refresh_card_now(session, f"已记现场文字：{text[:28]}")
        return {"ok": True, "action": "note_added", "note_id": note["id"]}

    if msg_type == "image":
        if not session:
            acts = list_writable_activities(user)
            _feishu.send_card(open_id, build_picker_card(acts))
            return {"ok": True, "action": "send_picker_no_session"}
        if not _check_project_write(user, session["project"]):
            return {"ok": False, "error": "无该项目写权限"}
        try:
            image_key = str(json.loads(content_raw).get("image_key") or "")
        except Exception:
            image_key = ""
        if not image_key:
            return {"ok": False, "error": "缺少 image_key"}

        raw_bytes = _feishu.download_message_resource(msg_id, image_key, "image")
        act_dir = _projects.activity_dir(session["project"], session["activity"])
        added, info = _ingest_field_photo(act_dir, raw_bytes, mode=session.get("mode") or "normal")
        if added:
            session["photo_count"] = int(session.get("photo_count") or 0) + 1
            session = save_active_session(conn, session)
            if conn is not None:
                from api.shared import audit as _audit_mod
                _audit_mod.audit(
                    conn, user["id"], "feishu_field_photo",
                    project=session["project"], target=f"{session['activity']}/{info}",
                    detail={"mode": session.get("mode")},
                )
        _schedule_card_refresh(
            session,
            f"已收录照片（{info}）" if added else info,
            debounce_seconds=debounce_seconds,
        )
        return {"ok": True, "action": "photo_ingested" if added else "photo_duplicate", "info": info}

    if msg_type == "audio":
        if not session:
            acts = list_writable_activities(user)
            _feishu.send_card(open_id, build_picker_card(acts))
            return {"ok": True, "action": "send_picker_no_session"}
        if not _check_project_write(user, session["project"]):
            return {"ok": False, "error": "无该项目写权限"}
        try:
            file_key = str(json.loads(content_raw).get("file_key") or "")
        except Exception:
            file_key = ""
        if not file_key:
            return {"ok": False, "error": "缺少 file_key"}

        audio_bytes = _feishu.download_message_resource(msg_id, file_key, "file")
        text = _feishu.speech_to_text(audio_bytes, audio_format="opus")
        if not text:
            _refresh_card_now(session, "收到语音但未能识别出文字，请重试或发文字")
            return {"ok": True, "action": "voice_empty"}

        act_dir = _projects.activity_dir(session["project"], session["activity"])
        note = _field_notes.append_field_note(
            act_dir,
            text,
            author=user.get("real_name") or user.get("username") or "",
            source="feishu_voice",
        )
        session["note_count"] = int(session.get("note_count") or 0) + 1
        session = save_active_session(conn, session)
        if conn is not None:
            from api.shared import audit as _audit_mod
            _audit_mod.audit(
                conn, user["id"], "feishu_field_note",
                project=session["project"], target=session["activity"],
                detail={"source": "feishu_voice", "note_id": note["id"]},
            )
        _refresh_card_now(session, f"语音转文字已记：{text[:28]}")
        return {"ok": True, "action": "voice_note_added", "note_id": note["id"], "text": text}

    return {"ok": True, "ignored": f"unsupported_msg_type:{msg_type}"}


def handle_card_action(payload: dict[str, Any], *, conn=None) -> dict[str, Any]:
    """处理飞书互动卡片按钮回调，直接返回更新后的卡片结构。"""
    open_id = str(
        payload.get("open_id")
        or ((payload.get("operator") or {}).get("open_id"))
        or ""
    ).strip()
    msg_id = str(
        payload.get("open_message_id")
        or ((payload.get("context") or {}).get("open_message_id"))
        or ""
    ).strip()
    action = payload.get("action") or {}
    val = action.get("value") or {}
    if isinstance(val, str):
        try:
            val = json.loads(val)
        except Exception:
            val = {}
    act_name = str(val.get("action") or "")

    user = resolve_bound_user(conn, open_id)
    if not user:
        tok = create_bind_token(open_id)
        return build_bind_card(f"{_public_base_url()}/app/#/settings/credentials?feishu_bind={tok}")

    if act_name == "switch_activity":
        return build_picker_card(list_writable_activities(user))

    if act_name == "select_activity":
        project = str(val.get("project") or "").strip()
        activity = str(val.get("activity") or "").strip()
        if not project or not activity or not _check_project_write(user, project):
            return build_picker_card(list_writable_activities(user))
        session = save_active_session(
            conn,
            {
                "open_id": open_id,
                "user_id": user["id"],
                "project": project,
                "activity": activity,
                "mode": "normal",
                "card_message_id": msg_id,
                "photo_count": 0,
                "note_count": 0,
            },
        )
        return build_progress_card(session, last_event="已锁定本场活动，开始采集")

    session = get_active_session(conn, open_id)
    if not session:
        return build_picker_card(list_writable_activities(user))

    if msg_id and not session.get("card_message_id"):
        session["card_message_id"] = msg_id

    if act_name == "toggle_mode":
        session["mode"] = "normal" if session.get("mode") == "materials" else "materials"
        session = save_active_session(conn, session)
        return build_progress_card(session, last_event="已切换采集模式")

    if act_name == "generate_brief":
        project = session["project"]
        activity = session["activity"]
        from api.shared import agent_ops as _agent_ops
        from api.shared import sw_tasks as _sw_tasks

        def _run_and_notify():
            try:
                res = _agent_ops._sw_run_impl(
                    {
                        "project": project,
                        "activity": activity,
                        "task": "brief",
                        "with_images": True,
                    },
                    request=None,
                    conn=None,
                    user=user,
                )
                _feishu.send_card(open_id, build_brief_done_card(project, activity, res))
                return res
            except Exception as exc:
                _feishu.send_card(open_id, build_brief_done_card(project, activity, None, error=str(exc)))
                raise

        task_id = _sw_tasks.submit_task(_run_and_notify, owner_user_id=user["id"])
        return build_progress_card(
            session,
            last_event=f"已提交带图简报异步生成（task_id={task_id}），完成后将自动推送至聊天框",
        )

    return build_progress_card(session)
