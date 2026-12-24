"""飞书卡片一键免登票据（Stage B）单测。"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from api.routes import feishu_field as ff_routes
from api.shared import feishu_field as ff


def _fake_request():
    return SimpleNamespace(
        client=SimpleNamespace(host="127.0.0.1"),
        headers={"user-agent": "FeishuTest/1.0"},
    )


def test_login_token_lifecycle_and_replay_rejected(monkeypatch):
    ff._LOGIN_TOKENS.clear()
    tok = ff.create_login_token("ou_alice")
    rec = ff.consume_login_token(tok)
    assert rec is not None and rec["open_id"] == "ou_alice"
    # 重放必须失败
    assert ff.consume_login_token(tok) is None


def test_login_token_expired_rejected(monkeypatch):
    ff._LOGIN_TOKENS.clear()
    tok = ff.create_login_token("ou_bob")
    ff._LOGIN_TOKENS[tok]["expires_at"] = time.time() - 1
    assert ff.consume_login_token(tok) is None


def test_tokens_evict_oldest_when_cap_reached(monkeypatch):
    ff._LOGIN_TOKENS.clear()
    ff._BIND_TOKENS.clear()
    monkeypatch.setattr(ff, "_MAX_TOKENS", 3)
    t1 = ff.create_login_token("ou_1")
    t2 = ff.create_login_token("ou_2")
    t3 = ff.create_login_token("ou_3")
    t4 = ff.create_login_token("ou_4")
    assert len(ff._LOGIN_TOKENS) == 3
    assert ff.consume_login_token(t1) is None
    assert ff.consume_login_token(t4) is not None
    b1 = ff.create_bind_token("ou_1")
    ff.create_bind_token("ou_2")
    ff.create_bind_token("ou_3")
    b4 = ff.create_bind_token("ou_4")
    assert len(ff._BIND_TOKENS) == 3
    assert ff.consume_bind_token(b1) is None
    assert ff.consume_bind_token(b4) is not None


def test_issue_login_token_requires_admin_and_bound_user(monkeypatch):
    ff._LOGIN_TOKENS.clear()
    with pytest.raises(HTTPException) as ei:
        ff_routes.api_create_feishu_login_token(
            {"open_id": "ou_alice"}, user={"role": "editor"}, conn=None
        )
    assert ei.value.status_code == 403

    monkeypatch.setattr(ff, "resolve_bound_user", lambda conn, oid: None)
    with pytest.raises(HTTPException) as ei:
        ff_routes.api_create_feishu_login_token(
            {"open_id": "ou_unbound"}, user={"role": "admin"}, conn=None
        )
    assert ei.value.status_code == 403

    monkeypatch.setattr(
        ff, "resolve_bound_user",
        lambda conn, oid: {"id": 7, "username": "alice", "role": "editor"},
    )
    out = ff_routes.api_create_feishu_login_token(
        {"open_id": "ou_alice"}, user={"role": "admin"}, conn=None
    )
    assert out["ok"] is True
    assert out["expires_in"] == 60
    assert out["token"]


def test_exchange_login_token_creates_session_and_audits_without_secret(monkeypatch):
    ff._LOGIN_TOKENS.clear()
    tok = ff.create_login_token("ou_alice")

    monkeypatch.setattr(
        ff, "resolve_bound_user",
        lambda conn, oid: {"id": 7, "username": "alice", "role": "editor"}
        if oid == "ou_alice" else None,
    )
    import api.auth as auth_mod

    monkeypatch.setattr(auth_mod, "create_session", lambda conn, uid, ip, ua: "sess-xyz-999")
    audits = []
    monkeypatch.setattr(
        ff_routes._audit_mod, "audit",
        lambda conn, uid, action, target="", detail=None, ip="": audits.append(
            {"uid": uid, "action": action, "target": target, "detail": detail, "ip": ip}
        ),
    )

    resp = ff_routes.api_feishu_login_by_token(
        ff_routes.FeishuLoginByTokenBody(token=tok),
        _fake_request(),
        conn=object(),
    )
    assert resp == {
        "ok": True,
        "token": "sess-xyz-999",
        "username": "alice",
        "role": "editor",
    }
    assert len(audits) == 1
    assert audits[0]["action"] == "feishu_sso_login"
    assert audits[0]["target"] == "alice"
    assert tok not in str(audits[0])

    # 重放必须 401
    with pytest.raises(HTTPException) as ei:
        ff_routes.api_feishu_login_by_token(
            ff_routes.FeishuLoginByTokenBody(token=tok),
            _fake_request(),
            conn=object(),
        )
    assert ei.value.status_code == 401


def test_exchange_login_token_rejects_disabled_user(monkeypatch):
    ff._LOGIN_TOKENS.clear()
    tok = ff.create_login_token("ou_disabled")
    monkeypatch.setattr(ff, "resolve_bound_user", lambda conn, oid: None)
    with pytest.raises(HTTPException) as ei:
        ff_routes.api_feishu_login_by_token(
            ff_routes.FeishuLoginByTokenBody(token=tok),
            _fake_request(),
            conn=None,
        )
    assert ei.value.status_code == 403
