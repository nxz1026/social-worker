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

import logging
import os
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request

from api.deps import current_user, db, require_write
from api.shared import audit as _audit_mod
from api.shared import feishu_field as _ff
from api.shared.domain import activity_meta_or_404
from engine import field_notes as _field_notes

log = logging.getLogger("socialwork.feishu_routes")
router = APIRouter()


def _verify_feishu_token(body: dict[str, Any]) -> None:
    """若环境变量配置了 FEISHU_VERIFICATION_TOKEN，严格校验回调令牌。"""
    expected = (os.environ.get("FEISHU_VERIFICATION_TOKEN") or "").strip()
    if not expected:
        return
    got = str(
        body.get("token")
        or ((body.get("header") or {}).get("token"))
        or ""
    ).strip()
    if got != expected:
        raise HTTPException(403, "飞书回调 verification token 校验失败")


@router.post("/api/feishu/events")
def api_feishu_events(body: dict[str, Any], conn=Depends(db)):
    """飞书事件订阅回调（支持 url_verification 与 im.message.receive_v1）。"""
    _verify_feishu_token(body)
    if body.get("type") == "url_verification" and "challenge" in body:
        return {"challenge": body["challenge"]}
    event_type = str((body.get("header") or {}).get("event_type") or "")
    if event_type == "im.message.receive_v1":
        return _ff.handle_message_event(body, conn=conn)
    return {"ok": True, "ignored": event_type or "unknown"}


@router.post("/api/feishu/card")
def api_feishu_card(body: dict[str, Any], conn=Depends(db)):
    """飞书互动卡片回调（支持 url_verification 与按钮交互）。"""
    _verify_feishu_token(body)
    if body.get("type") == "url_verification" and "challenge" in body:
        return {"challenge": body["challenge"]}
    return _ff.handle_card_action(body, conn=conn)


@router.get("/api/feishu/binding")
def api_get_feishu_binding(user=Depends(current_user), conn=Depends(db)):
    """查询当前登录用户已绑定的飞书 open_id 列表。"""
    return {"items": _ff.get_user_bindings(conn, user["id"])}


@router.post("/api/feishu/bind")
def api_bind_feishu(body: dict[str, Any], request: Request,
                    user=Depends(current_user), conn=Depends(db)):
    """将当前工作台账号与飞书 open_id 绑定（支持卡片临时 token 或显式 open_id）。"""
    if user.get("auth_type") == "api_key":
        raise HTTPException(403, "飞书账号绑定仅允许 Web 登录会话操作")
    token = str(body.get("token") or "").strip()
    open_id = str(body.get("open_id") or "").strip()
    tenant_key = str(body.get("tenant_key") or "").strip()

    if token:
        rec = _ff.consume_bind_token(token)
        if not rec:
            raise HTTPException(400, "绑定链接已失效或已使用，请在飞书重新向机器人发消息获取")
        open_id = rec["open_id"]
        tenant_key = rec.get("tenant_key") or tenant_key
    elif not open_id:
        raise HTTPException(400, "请提供 token 或 open_id")

    bound = _ff.bind_feishu_user(conn, user["id"], open_id, tenant_key=tenant_key)
    if conn is not None:
        _audit_mod.audit(
            conn, user["id"], "feishu_bind",
            target=open_id,
            detail={"tenant_key": tenant_key},
            ip=request.client.host if request.client else "",
        )
    return {"ok": True, "binding": bound}


@router.delete("/api/feishu/binding")
def api_unbind_feishu(open_id: str = "", request: Request = None,
                      user=Depends(current_user), conn=Depends(db)):
    """解绑当前用户的飞书 open_id。"""
    if user.get("auth_type") == "api_key":
        raise HTTPException(403, "飞书账号解绑仅允许 Web 登录会话操作")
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
def api_add_field_note(name: str, dirname: str, body: dict[str, Any], request: Request,
                       user=Depends(require_write), conn=Depends(db)):
    """手动追加一条活动现场速记。"""
    act_dir, meta = activity_meta_or_404(name, dirname, user, write=True)
    text = str((body or {}).get("text") or "").strip()
    if not text:
        raise HTTPException(400, "速记内容 text 不能为空")
    tag = str((body or {}).get("tag") or "").strip()
    source = str((body or {}).get("source") or "web").strip() or "web"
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
