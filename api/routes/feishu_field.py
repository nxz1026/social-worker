"""飞书现场轻入口与活动现场速记端点。

包含两类接口：
1. 飞书开放平台回调（Webhook 模式，供公网域名 shegong.me 直接接入）：
   - POST /api/feishu/events   事件订阅（url_verification + im.message.receive_v1）
   - POST /api/feishu/card     互动卡片按钮回调
2. 工作台已认证接口：
   - GET/POST/DELETE /api/feishu/binding / /api/feishu/bind  管理个人飞书 open_id 绑定
   - GET/POST /api/projects/{name}/activities/{dirname}/field-notes  读写活动现场速记
"""
from __future__ import annotations

import hmac
import logging
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field

from api.deps import current_user, db, require_web_session, require_write
from api.shared import audit as _audit_mod
from api.shared import feishu_field as _ff
from api.shared.domain import activity_meta_or_404
from engine import field_notes as _field_notes

log = logging.getLogger("socialwork.feishu_routes")
router = APIRouter()


class FeishuEventCallbackBody(BaseModel):
    """飞书事件订阅回调请求体（兼容 url_verification 与动态事件字段）。"""

    model_config = ConfigDict(extra="allow")

    schema_: str | None = Field(default=None, alias="schema", description="事件协议版本，如 2.0")
    type: str | None = Field(default=None, description="回调类型，如 url_verification")
    challenge: str | None = Field(default=None, description="飞书 URL 校验 challenge")
    token: str | None = Field(default=None, description="飞书事件校验 token（v1）")
    header: dict[str, Any] | None = Field(default=None, description="事件头（含 event_type、token 等）")
    event: dict[str, Any] | None = Field(default=None, description="事件载荷")


class FeishuCardCallbackBody(BaseModel):
    """飞书互动卡片按钮回调请求体（兼容动态交互字段）。"""

    model_config = ConfigDict(extra="allow")

    type: str | None = Field(default=None, description="回调类型，如 url_verification")
    challenge: str | None = Field(default=None, description="飞书 URL 校验 challenge")
    token: str | None = Field(default=None, description="回调校验 token")
    open_id: str | None = Field(default=None, description="点击用户的飞书 open_id")
    action: dict[str, Any] | None = Field(default=None, description="卡片按钮动作载荷")
    header: dict[str, Any] | None = Field(default=None, description="回调头（v2 卡片回调）")
    event: dict[str, Any] | None = Field(default=None, description="回调事件体（v2 卡片回调）")


class FeishuBindBody(BaseModel):
    """绑定当前工作台账号与飞书 open_id（二选一：token 或 open_id）。"""

    token: str = Field(default="", description="飞书机器人下发的一次性临时绑定 token")
    open_id: str = Field(default="", description="飞书应用内用户 open_id（ou_xxx）")
    tenant_key: str = Field(default="", description="可选飞书租户标识 tenant_key")


class FieldNoteCreateBody(BaseModel):
    """追加活动现场速记请求体。"""

    text: str = Field(..., min_length=1, description="现场速记正文（人数、居民反馈、过程细节等）")
    source: str = Field(default="web", description="来源标识：web / feishu_text / feishu_voice")
    tag: str = Field(default="", description="可选标签")


def _verify_feishu_token(body: dict[str, Any]) -> None:
    """严格校验飞书回调令牌：未配置或为空时 Fail-Closed 拒绝。"""
    expected = (os.environ.get("FEISHU_VERIFICATION_TOKEN") or "").strip()
    if not expected:
        raise HTTPException(403, "未配置 FEISHU_VERIFICATION_TOKEN，拒绝处理飞书回调")
    got = str(
        body.get("token")
        or ((body.get("header") or {}).get("token"))
        or ""
    ).strip()
    if not hmac.compare_digest(got, expected):
        raise HTTPException(403, "飞书回调 verification token 校验失败")


@router.post("/api/feishu/events")
def api_feishu_events(body: FeishuEventCallbackBody, conn=Depends(db)):
    """飞书事件订阅回调（支持 url_verification 与 im.message.receive_v1）。"""
    payload = body.model_dump(by_alias=True, exclude_none=True)
    _verify_feishu_token(payload)
    if payload.get("type") == "url_verification" and "challenge" in payload:
        return {"challenge": payload["challenge"]}
    event_type = str((payload.get("header") or {}).get("event_type") or "")
    if event_type == "im.message.receive_v1":
        return _ff.handle_message_event(payload, conn=conn)
    return {"ok": True, "ignored": event_type or "unknown"}


@router.post("/api/feishu/card")
def api_feishu_card(body: FeishuCardCallbackBody, conn=Depends(db)):
    """飞书互动卡片回调（支持 url_verification 与按钮交互）。"""
    payload = body.model_dump(by_alias=True, exclude_none=True)
    _verify_feishu_token(payload)
    if payload.get("type") == "url_verification" and "challenge" in payload:
        return {"challenge": payload["challenge"]}
    return _ff.handle_card_action(payload, conn=conn)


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
