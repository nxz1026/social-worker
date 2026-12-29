"""垂直业务 Copilot API（/api/copilot/*）：会话管理、SSE 流式对话、确认执行、一键撤销与动态快捷建议。"""
from __future__ import annotations

import json
import queue
import threading
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from api import db as _db
from api import user_creds as _user_creds
from api.deps import current_user, db, require_admin
from api.errors import ApiError
from api.shared import audit as _audit_mod
from api.state import PG_DSN
from engine import llm_client as _llm_client
from engine.copilot.store import claim_pending_action, finish_claimed_action
from engine.copilot import (
    CopilotStoreError,
    append_message,
    create_session,
    delete_session,
    execute_confirmed_action,
    get_pending_action,
    get_session,
    get_user_skill,
    list_messages,
    list_sessions,
    list_user_skill_events,
    reset_user_skill,
    resolve_pending_action,
    run_copilot_turn,
    set_user_skill_evolution,
    update_session_context,
)

router = APIRouter()


def _is_admin(user: dict[str, Any]) -> bool:
    return str(user.get("role") or "") == "admin"


def _handle_store_err(exc: CopilotStoreError) -> None:
    raise HTTPException(exc.status, exc.message) from None


def _sse_frame(event: str, payload: dict[str, Any]) -> str:
    data = json.dumps(payload, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {data}\n\n"


class SessionCreateBody(BaseModel):
    title: str = ""
    active_project: str = ""
    active_activity: str = ""
    active_unit_id: str | None = None


class ChatBody(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    session_id: str = ""
    active_project: str | None = None
    active_activity: str | None = None
    active_unit_id: str | None = None
    stream: bool = True
    client_capabilities: list[str] = Field(default_factory=list)


class ConfirmBody(BaseModel):
    decision: str = Field(..., pattern="^(confirm|cancel)$")


class UndoBody(BaseModel):
    project: str = Field(..., min_length=1)
    activity: str = Field(..., min_length=1)
    backup_path: str = Field(..., min_length=1)
    target_path: str = Field(..., min_length=1)


class SkillEvolutionToggleBody(BaseModel):
    enabled: bool


@router.get("/api/copilot/sessions")
def api_copilot_sessions(limit: int = 30, user=Depends(current_user)):
    items = list_sessions(int(user["id"]), limit=limit)
    return {"total": len(items), "items": items}


@router.post("/api/copilot/sessions")
def api_copilot_create_session(body: SessionCreateBody | None = None, user=Depends(current_user)):
    b = body or SessionCreateBody()
    sess = create_session(
        int(user["id"]),
        title=b.title,
        active_project=b.active_project,
        active_activity=b.active_activity,
        context={"active_unit_id": b.active_unit_id} if b.active_unit_id else {},
    )
    return sess


@router.get("/api/copilot/sessions/{session_id}")
def api_copilot_get_session(session_id: str, user=Depends(current_user)):
    try:
        sess = get_session(session_id, int(user["id"]), is_admin=_is_admin(user))
    except CopilotStoreError as exc:
        _handle_store_err(exc)
    messages = list_messages(session_id, limit=120)
    return {**sess, "messages": messages}


@router.delete("/api/copilot/sessions/{session_id}")
def api_copilot_delete_session(session_id: str, user=Depends(current_user)):
    try:
        delete_session(session_id, int(user["id"]), is_admin=_is_admin(user))
    except CopilotStoreError as exc:
        _handle_store_err(exc)
    return {"ok": True, "id": session_id}


@router.get("/api/copilot/suggestions")
def api_copilot_suggestions(user=Depends(current_user), conn=Depends(db)):
    """基于当前用户真实 v7 待办动态生成最多 3 条开场快捷气泡。"""
    from api.routes.v7_projects import api_v7_dashboard

    suggestions: list[dict[str, str]] = []
    try:
        dash = api_v7_dashboard(user=user, conn=conn)
    except Exception:
        dash = {"todos": [], "recent_units": [], "projects": []}

    seen_prompts: set[str] = set()

    def _push(label: str, prompt: str) -> None:
        p = prompt.strip()
        if not p or p in seen_prompts or len(suggestions) >= 3:
            return
        seen_prompts.add(p)
        suggestions.append({"label": label, "prompt": p})

    for todo in dash.get("todos") or []:
        kind = str(todo.get("kind") or "")
        title = str(todo.get("title") or "").strip()
        if kind == "rejected" and title:
            _push(f"改驳回：{title[:12]}", f"帮我看看「{title}」需要补什么材料")
        elif kind in ("red_light", "pending_review") and title:
            _push(f"处理：{title[:14]}", f"帮我体检并处理「{title}」")

    for rec in dash.get("recent_units") or []:
        utitle = str(rec.get("title") or "").strip()
        if utitle:
            _push(f"生成材料：{utitle[:12]}", f"帮我为「{utitle}」检查并准备材料")
            if len(suggestions) >= 2:
                break

    _push("查本周缺材料待办", "看看我目前有哪些活动缺材料或需要跟进")
    _push("生成活动计划书", "帮我生成一份活动计划书，我来告诉你主题和预算")
    _push("查政策或通讯录", "帮我查一下最近的待跟进居民有哪些")
    return {"items": suggestions[:3]}


@router.post("/api/copilot/chat")
def api_copilot_chat(
    body: ChatBody,
    request: Request,
    user=Depends(current_user),
    conn=Depends(db),
):
    uid = int(user["id"])
    admin = _is_admin(user)
    msg_text = str(body.message or "").strip()
    if not msg_text:
        raise HTTPException(400, "消息不能为空")

    if body.session_id:
        try:
            sess = get_session(body.session_id, uid, is_admin=admin)
        except CopilotStoreError as exc:
            _handle_store_err(exc)
    else:
        sess = create_session(
            uid,
            title=msg_text[:28],
            active_project=body.active_project or "",
            active_activity=body.active_activity or "",
            context={"active_unit_id": body.active_unit_id} if body.active_unit_id else {},
        )

    # 支持前端手动清空或切换当前活跃活动 / v7 服务单元上下文（避免覆盖 active_unit_id）
    cur_ctx = dict(sess.get("context") or {})
    ctx_changed = False
    if body.active_unit_id is not None:
        cur_ctx["active_unit_id"] = str(body.active_unit_id or "").strip()
        ctx_changed = True
    if body.active_project is not None or body.active_activity is not None or ctx_changed:
        sess = update_session_context(
            sess["id"],
            uid,
            is_admin=admin,
            active_project=None if body.active_project is None else body.active_project,
            active_activity=None if body.active_activity is None else body.active_activity,
            context=cur_ctx if ctx_changed else None,
        )
    elif not sess.get("title"):
        sess = update_session_context(sess["id"], uid, is_admin=admin, title=msg_text[:28])

    history = list_messages(sess["id"], limit=20)
    append_message(sess["id"], "user", msg_text)
    client_ip = _audit_mod.client_ip(request)
    llm_ov = _user_creds.resolve_for_user(uid, "llm", conn=conn) if conn is not None else {}

    if not body.stream:
        with _llm_client.llm_override_ctx(llm_ov):
            res = run_copilot_turn(
                msg_text,
                user=user,
                conn=conn,
                session=sess,
                history=history,
                client_ip=client_ip,
                client_capabilities=body.client_capabilities,
            )
        if res["context_dirty"]:
            next_ctx = dict(sess.get("context") or {})
            if res.get("active_unit_id"):
                next_ctx["active_unit_id"] = res["active_unit_id"]
            update_session_context(
                sess["id"],
                uid,
                is_admin=admin,
                active_project=res["active_project"],
                active_activity=res["active_activity"],
                context=next_ctx,
            )
        append_message(
            sess["id"],
            "assistant",
            res["reply"],
            cards=res["cards"],
            tool_calls=res["tool_calls"],
        )
        return {
            "session_id": sess["id"],
            "reply": res["reply"],
            "cards": res["cards"],
            "tool_calls": res["tool_calls"],
            "active_project": res["active_project"],
            "active_activity": res["active_activity"],
            "active_unit_id": res.get("active_unit_id") or "",
        }

    # SSE 流式模式：后台线程使用独立 PG 连接，避免与请求生命周期竞争
    ev_q: queue.Queue[tuple[str, dict[str, Any]] | None] = queue.Queue()

    def _worker() -> None:
        bg_conn = None
        use_pg = _db.is_postgres_dsn(PG_DSN)
        try:
            if use_pg:
                bg_conn = _db.checkout_conn(PG_DSN)
            with _llm_client.llm_override_ctx(llm_ov):
                res = run_copilot_turn(
                    msg_text,
                    user=user,
                    conn=bg_conn,
                    session=sess,
                    history=history,
                    client_ip=client_ip,
                    client_capabilities=body.client_capabilities,
                    on_event=lambda ev, payload: ev_q.put((ev, payload)),
                )
            if res["context_dirty"]:
                next_ctx = dict(sess.get("context") or {})
                if res.get("active_unit_id"):
                    next_ctx["active_unit_id"] = res["active_unit_id"]
                update_session_context(
                    sess["id"],
                    uid,
                    is_admin=admin,
                    active_project=res["active_project"],
                    active_activity=res["active_activity"],
                    context=next_ctx,
                )
            append_message(
                sess["id"],
                "assistant",
                res["reply"],
                cards=res["cards"],
                tool_calls=res["tool_calls"],
            )
        except Exception as exc:
            ev_q.put(("error", {"message": f"处理失败：{exc}"}))
        finally:
            if bg_conn is not None and use_pg:
                _db.return_conn(PG_DSN, bg_conn)
            ev_q.put(None)

    threading.Thread(target=_worker, daemon=True).start()

    def _event_gen():
        yield _sse_frame("session", {
            "session_id": sess["id"],
            "title": sess.get("title") or msg_text[:28],
            "active_project": sess.get("active_project") or "",
            "active_activity": sess.get("active_activity") or "",
            "active_unit_id": (sess.get("context") or {}).get("active_unit_id") or "",
        })
        while True:
            item = ev_q.get()
            if item is None:
                break
            ev, payload = item
            yield _sse_frame(ev, payload)

    return StreamingResponse(
        _event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/api/copilot/actions/{action_id}/confirm")
def api_copilot_confirm_action(
    action_id: str,
    body: ConfirmBody,
    request: Request,
    user=Depends(current_user),
    conn=Depends(db),
):
    uid = int(user["id"])
    admin = _is_admin(user)
    try:
        action = get_pending_action(action_id, uid, is_admin=admin)
    except CopilotStoreError as exc:
        _handle_store_err(exc)

    if action["status"] != "pending":
        raise HTTPException(409, f"该操作已处理（当前状态：{action['status']}）")

    if body.decision == "cancel":
        try:
            updated = resolve_pending_action(action_id, uid, "cancelled", is_admin=admin, result={"cancelled": True})
        except CopilotStoreError as exc:
            _handle_store_err(exc)
        append_message(action["session_id"], "assistant", f"已取消操作：{action['summary']}")
        return {"ok": True, "status": "cancelled", "action": updated}

    client_ip = _audit_mod.client_ip(request)
    try:
        claim_pending_action(action_id, uid, is_admin=admin)
    except CopilotStoreError as exc:
        _handle_store_err(exc)

    try:
        exec_res = execute_confirmed_action(action, user, conn, client_ip=client_ip)
    except ApiError as exc:
        finish_claimed_action(action_id, "failed", result={"error": exc.message, "code": exc.code})
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.message, "code": exc.code})
    except HTTPException as exc:
        finish_claimed_action(action_id, "failed", result={"error": str(exc.detail)})
        raise
    except Exception:
        finish_claimed_action(action_id, "failed", result={"error": "执行异常"})
        raise

    updated = finish_claimed_action(action_id, "executed", result=exec_res)
    append_message(action["session_id"], "assistant", f"已完成：{action['summary']}")
    return {"ok": True, "status": "executed", "result": exec_res, "action": updated}


@router.post("/api/copilot/undo")
def api_copilot_undo(
    body: dict,
    user=Depends(current_user),
    conn=Depends(db),
):
    """回滚 v7 交付物至上一历史版本。"""
    from api.routes.v7_common import require_v7_unit
    from engine.v7 import pack_generator

    uid = str((body or {}).get("unit_id") or "").strip()
    dkey = str((body or {}).get("deliverable_key") or "").strip()
    if not uid or not dkey:
        raise HTTPException(400, "请提供 v7 参数 unit_id 与 deliverable_key")
    _unit, proj = require_v7_unit(conn, user, uid, write=True)
    force = bool((body or {}).get("force", False))
    try:
        rolled, meta = pack_generator.rollback_deliverable(conn, proj["id"], dkey, unit_id=uid, force=force)
    except pack_generator.WpsLockRollbackError as exc:
        raise HTTPException(
            409,
            {
                "code": "WPS_LOCK_ROLLBACK",
                "message": str(exc),
                "current_asset_id": exc.current_asset_id,
                "current_sha256": exc.current_sha256,
            },
        ) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"ok": True, "deliverable": rolled, "rollback": meta}


@router.get("/api/copilot/my-skill")
def api_copilot_my_skill(limit: int = 20, user=Depends(current_user)):
    """当前登录用户只读查看自己的隔离 Copilot Skill 画像与进化记录（暂不开放自修改）。"""
    uid = int(user["id"])
    skill = get_user_skill(uid)
    events = list_user_skill_events(uid, limit=limit)
    return {
        **skill,
        "editable": False,
        "events": events,
    }


@router.get("/api/admin/users/{uid}/copilot-skill")
def api_admin_get_user_copilot_skill(uid: int, limit: int = 30, user=Depends(require_admin)):
    skill = get_user_skill(int(uid))
    events = list_user_skill_events(int(uid), limit=limit)
    return {
        **skill,
        "events": events,
    }


@router.post("/api/admin/users/{uid}/copilot-skill/reset")
def api_admin_reset_user_copilot_skill(
    uid: int,
    request: Request,
    user=Depends(require_admin),
    conn=Depends(db),
):
    skill = reset_user_skill(int(uid), operator=str(user.get("username") or "admin"))
    if conn is not None:
        _audit_mod.audit(
            conn,
            user["id"],
            "copilot_skill_reset",
            target=str(uid),
            detail={"version": skill["version"]},
            ip=_audit_mod.client_ip(request),
        )
    return {"ok": True, **skill}


@router.put("/api/admin/users/{uid}/copilot-skill/evolution")
def api_admin_toggle_user_copilot_skill_evolution(
    uid: int,
    body: SkillEvolutionToggleBody,
    request: Request,
    user=Depends(require_admin),
    conn=Depends(db),
):
    skill = set_user_skill_evolution(int(uid), body.enabled)
    if conn is not None:
        _audit_mod.audit(
            conn,
            user["id"],
            "copilot_skill_evolution_toggle",
            target=str(uid),
            detail={"evolution_enabled": bool(body.enabled)},
            ip=_audit_mod.client_ip(request),
        )
    return {"ok": True, **skill}
