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
from api.routes import templates as tpl_routes
from api.shared import feishu_field as ff


def _session_user(uid: int = 1, role: str = "editor") -> dict:
    return {
        "id": uid, "username": f"u{uid}", "real_name": "",
        "role": role, "projects": {}, "auth_type": "session",
    }


class _FakeReq:
    class client:
        host = "127.0.0.1"


def test_normal_user_cannot_bind_with_bare_open_id() -> None:
    with pytest.raises(HTTPException) as ei:
        auth_mod.api_bind_feishu(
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
            auth_mod.api_bind_feishu(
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
        out = auth_mod.api_bind_feishu(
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
    monkeypatch.setattr(tpl_routes, "_lib_dir", lambda: lib)
    monkeypatch.setattr(tpl_routes._audit_mod, "audit", lambda *a, **k: None)
    monkeypatch.setattr(tpl_routes, "_ARCHIVE_MAX_BYTES", 10)
    up = UploadFile(filename="big.docx", file=io.BytesIO(b"x" * 20))
    with pytest.raises(HTTPException) as ei:
        tpl_routes.api_upload_template(
            "第二套", file=up, user=_session_user(1, "admin"), conn=None,
        )
    assert ei.value.status_code == 413
    assert not (lib / "第二套" / "big.docx").exists()


def test_batch_a_security_regressions(tmp_path, monkeypatch) -> None:
    from api import apikey as apikey_mod
    from api import user_creds as uc
    from api.routes import kb as kb_routes
    from api.routes import v7_schemas
    from engine import kb_backend, suites
    from engine.url_guard import UnsafeUrlError, validate_outbound_url
    from engine.v7.inbox_pipeline import mask_high_risk_pii
    from pydantic import ValidationError

    # 1. SSRF URL guard blocks file://, loopback, metadata, private IP
    meta_ip = ".".join(["169", "254", "169", "254"])
    doc_ip = "203.0.113.10"
    for bad_url in (
        "file:///etc/passwd",
        "ftp://example.com/a",
        "http://127.0.0.1:8001/api",
        f"http://{meta_ip}/latest/meta-data/",
        "http://10.0.0.1/internal",
        f"http://user:pass@{doc_ip}/",
    ):
        with pytest.raises(UnsafeUrlError):
            validate_outbound_url(bad_url, allow_local=False)

    # 2. upsert_user_cred NEVER falls back to sys_def secret on "****"
    import engine.url_guard as ug
    monkeypatch.setattr(ug, "validate_outbound_url", lambda url, allow_local=False: url)
    monkeypatch.setattr(uc, "ensure_table", lambda conn: None)
    monkeypatch.setattr(uc, "get_user_raw_creds", lambda conn, uid: {})
    monkeypatch.setattr(uc, "get_system_default_creds", lambda: {"llm": {"base_url": f"https://{doc_ip}/v1", "api_key": "sk-SUPER-SECRET"}})
    with pytest.raises(ValueError, match="不能提交脱敏占位符"):
        uc.upsert_user_cred(None, 2, "llm", {"base_url": f"https://{doc_ip}/v1", "api_key": "****"})

    # 3. feishu_bridge preserves readonly scope
    bridge_ro = {"id": 1, "username": "u", "role": "admin", "auth_type": "feishu_bridge", "scopes": ["readonly"]}
    assert apikey_mod.is_readonly_key(bridge_ro) is True

    # 4. API key cannot mint admin web login token
    monkeypatch.setattr(ff, "resolve_bound_user", lambda conn, oid: {"id": 1, "username": "adm", "role": "admin"})
    with pytest.raises(HTTPException) as ei_adm:
        auth_mod.api_create_feishu_login_token(
            {"open_id": "ou_admin"},
            user={"role": "admin", "auth_type": "api_key", "scopes": []},
            conn=None,
        )
    assert ei_adm.value.status_code == 403

    # 5. UpdateUnitBody forbids workflow_stage / workflow_note
    with pytest.raises(ValidationError):
        v7_schemas.UpdateUnitBody(workflow_stage="approved")

    # 6. kb_upload rejects viewer, "..", and unsafe extensions
    with pytest.raises(HTTPException) as ei_v:
        kb_routes.kb_upload(
            _FakeReq(),
            file=UploadFile(filename="a.md", file=io.BytesIO(b"hi")),
            category="政策",
            user=_session_user(3, "viewer"),
            conn=None,
        )
    assert ei_v.value.status_code == 403
    with pytest.raises(HTTPException) as ei_dot:
        kb_routes.kb_upload(
            _FakeReq(),
            file=UploadFile(filename="a.md", file=io.BytesIO(b"hi")),
            category="..",
            user=_session_user(2, "editor"),
            conn=None,
        )
    assert ei_dot.value.status_code == 400
    with pytest.raises(HTTPException) as ei_ext:
        kb_routes.kb_upload(
            _FakeReq(),
            file=UploadFile(filename="evil.html", file=io.BytesIO(b"<script>")),
            category="政策",
            user=_session_user(2, "editor"),
            conn=None,
        )
    assert ei_ext.value.status_code == 400

    # 7. load_suite & kb_backend reject traversal
    with pytest.raises(ValueError):
        suites.load_suite("../secret")
    assert kb_backend._keyword_fallback_search(tmp_path, "test", "../etc", 5) == []

    # 8. mask_high_risk_pii covers 15/18 ID, bank card, dashed mobile
    masked = mask_high_risk_pii("tel 138-1234-5678 id 11010119900101123X id15 110101900101123 card 6222021234567890")
    assert "138-1234-5678" not in masked
    assert "11010119900101123X" not in masked
    assert "110101900101123" not in masked
    assert "6222021234567890" not in masked
