"""P0 安全与鉴权缺陷修复回归测试。"""
from __future__ import annotations

import io
import os
from pathlib import Path

import pytest
from fastapi import HTTPException, UploadFile

os.environ.setdefault(
    "SOCIALWORK_DB_DSN",
    "host=127.0.0.1 port=5432 dbname=test user=test password=x",
)

from api import auth as auth_mod
from api.deps import require_admin, require_web_session
from api.routes import feishu_field as feishu_routes
from api.routes import misc as misc_routes
from api.shared import feishu_field as ff


def _session_user(uid: int = 1, role: str = "editor") -> dict:
    return {
        "id": uid, "username": f"u{uid}", "real_name": "",
        "role": role, "projects": {}, "auth_type": "session",
    }


class _FakeReq:
    class client:
        host = "127.0.0.1"


def test_feishu_webhook_fail_closed_when_token_not_configured(monkeypatch) -> None:
    monkeypatch.delenv("FEISHU_VERIFICATION_TOKEN", raising=False)
    with pytest.raises(HTTPException) as ei:
        feishu_routes.api_feishu_events(
            feishu_routes.FeishuEventCallbackBody(
                type="url_verification", challenge="abc"), conn=None)
    assert ei.value.status_code == 403

    with pytest.raises(HTTPException) as ei2:
        feishu_routes.api_feishu_card(
            feishu_routes.FeishuCardCallbackBody(
                type="url_verification", challenge="abc"), conn=None)
    assert ei2.value.status_code == 403


def test_feishu_webhook_rejects_wrong_token(monkeypatch) -> None:
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "expected_tok")
    with pytest.raises(HTTPException) as ei:
        feishu_routes.api_feishu_events(
            feishu_routes.FeishuEventCallbackBody(
                type="url_verification", challenge="abc", token="wrong"),
            conn=None)
    assert ei.value.status_code == 403


def test_normal_user_cannot_bind_with_bare_open_id() -> None:
    with pytest.raises(HTTPException) as ei:
        feishu_routes.api_bind_feishu(
            _FakeReq(), user=_session_user(1, "editor"), conn=None,
            body={"open_id": "ou_other"},
        )
    assert ei.value.status_code == 403
    assert "绑定链接" in ei.value.detail


def test_bind_existing_open_id_owned_by_other_returns_409(monkeypatch) -> None:
    ff._MEM_BINDINGS.clear()
    ff._MEM_BINDINGS["ou_taken"] = {
        "open_id": "ou_taken", "user_id": 2, "tenant_key": "",
    }
    try:
        tok = ff.create_bind_token("ou_taken")
        with pytest.raises(HTTPException) as ei:
            feishu_routes.api_bind_feishu(
                _FakeReq(), user=_session_user(1, "editor"), conn=None,
                body={"token": tok},
            )
        assert ei.value.status_code == 409
        assert "已绑定其他" in ei.value.detail
        assert ff._MEM_BINDINGS["ou_taken"]["user_id"] == 2
    finally:
        ff._MEM_BINDINGS.clear()


def test_admin_can_bind_bare_open_id_and_reassign() -> None:
    ff._MEM_BINDINGS.clear()
    ff._MEM_BINDINGS["ou_ops"] = {
        "open_id": "ou_ops", "user_id": 2, "tenant_key": "",
    }
    try:
        out = feishu_routes.api_bind_feishu(
            _FakeReq(), user=_session_user(1, "admin"), conn=None,
            body={"open_id": "ou_ops"},
        )
        assert out["ok"] is True
        assert ff._MEM_BINDINGS["ou_ops"]["user_id"] == 1
    finally:
        ff._MEM_BINDINGS.clear()


def test_feishu_bridge_rejected_by_web_session_and_admin_guards() -> None:
    bridge = {"id": 1, "username": "u", "role": "admin", "projects": {},
              "auth_type": "feishu_bridge"}
    with pytest.raises(HTTPException) as ei:
        require_web_session(bridge)
    assert ei.value.status_code == 403
    with pytest.raises(HTTPException) as ei2:
        require_admin(bridge)
    assert ei2.value.status_code == 403


def test_readonly_api_key_cannot_modify_credentials() -> None:
    ro_key = {"id": 1, "username": "u", "role": "admin", "projects": {},
              "auth_type": "api_key", "scopes": ["readonly"]}
    with pytest.raises(HTTPException) as ei:
        auth_mod.me_put_credentials(
            {"llm": {"api_key": "x"}}, request=_FakeReq(),
            conn=None, user=ro_key,
        )
    assert ei.value.status_code == 403
    with pytest.raises(HTTPException) as ei2:
        auth_mod.me_delete_credential(
            "llm", request=_FakeReq(), conn=None, user=ro_key,
        )
    assert ei2.value.status_code == 403


def test_upload_template_rejects_oversized_file(tmp_path, monkeypatch) -> None:
    lib = tmp_path / "templates" / "library"
    (lib / "第二套").mkdir(parents=True)
    monkeypatch.setattr(misc_routes, "template_library", lambda: lib)
    monkeypatch.setattr(misc_routes._audit_mod, "audit", lambda *a, **k: None)
    monkeypatch.setattr(misc_routes, "_ARCHIVE_MAX_BYTES", 10)
    up = UploadFile(filename="big.docx", file=io.BytesIO(b"x" * 20))
    with pytest.raises(HTTPException) as ei:
        misc_routes.api_upload_template(
            "第二套", file=up, user=_session_user(1, "admin"), conn=None,
        )
    assert ei.value.status_code == 413
    assert not (lib / "第二套" / "big.docx").exists()
