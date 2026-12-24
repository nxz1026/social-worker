"""飞书现场轻入口与活动现场速记端点。

包含两类接口：
1. 账号绑定（供工作台与 sw-bridge 使用）：
   - GET/POST/DELETE /api/feishu/binding / /api/feishu/bind  管理个人飞书 open_id 绑定
   - POST /api/sw/feishu/bind-token  由受信桥接签发一次性绑定 token
2. 工作台已认证接口：
   - GET/POST /api/projects/{name}/activities/{dirname}/field-notes  读写活动现场速记

飞书事件订阅与互动卡片回调已统一归口至独立服务 `sw-bridge`。
"""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from api.deps import current_user, db, require_web_session, require_write
from api.shared import audit as _audit_mod
from api.shared import feishu_field as _ff
from api.shared.domain import activity_meta_or_404
from engine import field_notes as _field_notes

log = logging.getLogger("socialwork.feishu_routes")
router = APIRouter()


class FeishuBindBody(BaseModel):
    """绑定当前工作台账号与飞书 open_id（二选一：token 或 open_id）。"""

    token: str = Field(default="", description="飞书机器人下发的一次性临时绑定 token")
    open_id: str = Field(default="", description="飞书应用内用户 open_id（ou_xxx）")
    tenant_key: str = Field(default="", description="可选飞书租户标识 tenant_key")


class FieldNoteCreateBody(BaseModel):
    """追加活动现场速记请求体。"""

    text: str = Field(..., min_length=1, max_length=10000, description="现场速记正文（人数、居民反馈、过程细节等，上限 10000 字）")
    source: str = Field(default="web", description="来源标识：web / feishu_text / feishu_voice")
    tag: str = Field(default="", description="可选标签")


@router.get("/api/feishu/binding")
def api_get_feishu_binding(user=Depends(current_user), conn=Depends(db)):
    """查询当前登录用户已绑定的飞书 open_id 列表。"""
    return {"items": _ff.get_user_bindings(conn, user["id"])}


@router.post("/api/sw/feishu/bind-token")
def api_create_feishu_bind_token(
    body: dict | None = None,
    user=Depends(current_user),
):
    """由受信桥接（admin API Key）为未绑定飞书用户签发一次性绑定 token。"""
    if user.get("role") != "admin":
        raise HTTPException(403, "仅管理员或受信桥接可签发绑定 token")
    data = body if isinstance(body, dict) else {}
    open_id = str(data.get("open_id") or "").strip()
    tenant_key = str(data.get("tenant_key") or "").strip()
    if not open_id:
        raise HTTPException(400, "open_id 必填")
    tok = _ff.create_bind_token(open_id, tenant_key=tenant_key)
    return {"ok": True, "token": tok}


class FeishuLoginByTokenBody(BaseModel):
    """用飞书卡片一次性免登票据换取 Web 会话 token。"""

    token: str = Field(..., min_length=1, description="60 秒一次性免登票据")


@router.post("/api/sw/feishu/login-token")
def api_create_feishu_login_token(
    body: dict | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    """由受信桥接（admin API Key）为已绑定且启用的飞书用户签发 60s 一次性免登票据。"""
    if user.get("role") != "admin":
        raise HTTPException(403, "仅管理员或受信桥接可签发免登票据")
    data = body if isinstance(body, dict) else {}
    open_id = str(data.get("open_id") or "").strip()
    if not open_id:
        raise HTTPException(400, "open_id 必填")
    bound = _ff.resolve_bound_user(conn, open_id)
    if not bound:
        raise HTTPException(403, "该飞书账号尚未绑定或对应用户已禁用")
    tok = _ff.create_login_token(open_id)
    return {"ok": True, "token": tok, "expires_in": _ff.LOGIN_TOKEN_TTL_SECONDS}


@router.post("/api/feishu/login-by-token")
def api_feishu_login_by_token(
    body: FeishuLoginByTokenBody,
    request: Request,
    conn=Depends(db),
):
    """消费一次性免登票据，签发真实 Web session token（不记录票据明文）。"""
    tok = str(body.token or "").strip()
    rec = _ff.consume_login_token(tok)
    if not rec:
        raise HTTPException(401, "免登链接已过期或已使用，请重新打开或手动登录")
    open_id = str(rec.get("open_id") or "").strip()
    bound = _ff.resolve_bound_user(conn, open_id)
    if not bound:
        raise HTTPException(403, "该飞书账号未绑定有效的工作台用户")
    from api.auth import create_session

    ip = _audit_mod.client_ip(request)
    ua = request.headers.get("user-agent", "")[:200]
    sess_tok = create_session(conn, bound["id"], ip, ua)
    if conn is not None:
        _audit_mod.audit(
            conn,
            bound["id"],
            "feishu_sso_login",
            target=bound["username"],
            detail={"role": bound["role"]},
            ip=ip,
        )
    return {
        "ok": True,
        "token": sess_tok,
        "username": bound["username"],
        "role": bound["role"],
    }


@router.post("/api/feishu/bind")
def api_bind_feishu(
    request: Request,
    user=Depends(require_web_session),
    conn=Depends(db),
    body: FeishuBindBody | None = None,
):
    """将当前工作台账号与飞书 open_id 绑定（支持卡片临时 token 或显式 open_id，仅允许 Web 会话）。"""
    data = body.model_dump() if isinstance(body, FeishuBindBody) else (body or {})
    token = str(data.get("token") or "").strip()
    open_id = str(data.get("open_id") or "").strip()
    tenant_key = str(data.get("tenant_key") or "").strip()

    if token:
        rec = _ff.consume_bind_token(token)
        if not rec:
            raise HTTPException(400, "绑定链接已失效或已使用，请在飞书重新向机器人发消息获取")
        open_id = rec["open_id"]
        tenant_key = rec.get("tenant_key") or tenant_key
    elif not open_id:
        raise HTTPException(400, "请提供 token 或 open_id")
    elif user.get("role") != "admin":
        raise HTTPException(403, "请通过飞书机器人发送的绑定链接完成绑定")

    try:
        bound = _ff.bind_feishu_user(
            conn, user["id"], open_id, tenant_key=tenant_key,
            allow_reassign=(user.get("role") == "admin"),
        )
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    if conn is not None:
        _audit_mod.audit(
            conn, user["id"], "feishu_bind",
            target=open_id,
            detail={"tenant_key": tenant_key},
            ip=request.client.host if request.client else "",
        )
    return {"ok": True, "binding": bound}


@router.delete("/api/feishu/binding")
def api_unbind_feishu(
    open_id: str = "",
    request: Request = None,
    user=Depends(require_web_session),
    conn=Depends(db),
):
    """解绑当前用户的飞书 open_id（仅允许 Web 会话）。"""
    removed = _ff.delete_user_binding(conn, user["id"], open_id=open_id.strip())
    if conn is not None:
        _audit_mod.audit(
            conn, user["id"], "feishu_unbind",
            target=open_id or "*",
            detail={"removed": removed},
            ip=request.client.host if (request and request.client) else "",
        )
    return {"ok": True, "removed": removed}


@router.get("/api/projects/{name}/activities/{dirname}/field-notes")
def api_list_field_notes(name: str, dirname: str, user=Depends(current_user)):
    """读取活动的全部现场速记（飞书文字/语音 + 工作台记录）。"""
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=False)
    items = _field_notes.read_field_notes(act_dir)
    return {"activity": act_dir.name, "total": len(items), "items": items}


@router.post("/api/projects/{name}/activities/{dirname}/field-notes")
def api_add_field_note(
    name: str,
    dirname: str,
    body: FieldNoteCreateBody,
    request: Request,
    user=Depends(require_write),
    conn=Depends(db),
):
    """手动追加一条活动现场速记。"""
    act_dir, meta = activity_meta_or_404(name, dirname, user, write=True)
    data = body.model_dump() if isinstance(body, FieldNoteCreateBody) else (body or {})
    text = str(data.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "速记内容 text 不能为空")
    tag = str(data.get("tag") or "").strip()
    source = str(data.get("source") or "web").strip() or "web"
    note = _field_notes.append_field_note(
        act_dir,
        text,
        author=str(user.get("real_name") or user.get("username") or ""),
        source=source,
        tag=tag,
    )
    if conn is not None:
        _audit_mod.audit(
            conn, user["id"], "add_field_note",
            project=meta["name"], target=act_dir.name,
            detail={"source": source, "note_id": note["id"]},
            ip=request.client.host if request.client else "",
        )
    return {"ok": True, "note": note}
