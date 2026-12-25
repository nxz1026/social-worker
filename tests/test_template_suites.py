"""多套模板（template suites）与 admin 录入权限测试（纯 v7）。"""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

os.environ.setdefault("SOCIALWORK_DB_DSN", "postgresql://localhost/test")

import pytest
from fastapi import HTTPException, UploadFile

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from api.deps import require_admin  # noqa: E402
from api.routes import templates as tpl_routes  # noqa: E402
from engine import suites  # noqa: E402


@pytest.fixture()
def suite_root(tmp_path, monkeypatch):
    lib = tmp_path / "templates" / "library"
    yjr = lib / "益嘉仁"
    yjr.mkdir(parents=True)
    (yjr / "简报.docx").write_bytes(b"PK\x03\x04dummy-docx")
    monkeypatch.setattr(suites, "_default_library_dir", lambda: lib)
    monkeypatch.setattr(tpl_routes, "_lib_dir", lambda: lib)
    return lib


def test_list_and_find_template_suites(suite_root):
    assert suites.list_template_suites() == ["益嘉仁"]
    p = suites.find_template("简报")
    assert p.parent.name == "益嘉仁"
    assert suites.find_template("简报", suite="益嘉仁") == p

    with pytest.raises(ValueError):
        suites.find_template("简报", suite="../etc")


def test_find_template_tolerates_trailing_space_in_stem(suite_root):
    (suite_root / "益嘉仁" / "对公付款申请单 .docx").write_bytes(b"PK\x03\x04dummy")
    p = suites.find_template("对公付款申请单", suite="益嘉仁")
    assert p.name == "对公付款申请单 .docx"
    assert suites.find_template("对公付款申请单").name == "对公付款申请单 .docx"


def test_api_template_suites_and_admin_only(suite_root, monkeypatch):
    monkeypatch.setattr(tpl_routes._audit_mod, "audit", lambda *a, **kw: None)
    editor = {"id": "u1", "username": "editor1", "role": "editor", "auth_type": "session"}
    admin = {"id": "a1", "username": "admin1", "role": "admin", "auth_type": "session"}

    with pytest.raises(HTTPException) as exc_info:
        require_admin(editor)
    assert exc_info.value.status_code == 403
    assert require_admin(admin)["role"] == "admin"

    suites_res = tpl_routes.api_template_suites(_user=editor)
    assert suites_res["default"] == "益嘉仁"
    assert "益嘉仁" in suites_res["suites"]

    tpls_res = tpl_routes.api_templates(suite="益嘉仁", _user=editor)
    assert [x["name"] for x in tpls_res] == ["简报"]

    created = tpl_routes.api_create_template_suite({"name": "第二套"}, user=admin, conn=None)
    assert created == {"ok": True, "suite": "第二套"}
    assert (suite_root / "第二套").is_dir()

    up = UploadFile(filename="新简报.docx", file=io.BytesIO(b"PK\x03\x04new"))
    uploaded = tpl_routes.api_upload_template("第二套", file=up, user=admin, conn=None)
    assert uploaded["ok"] is True
    assert uploaded["suite"] == "第二套"
    assert uploaded["name"] == "新简报"

    tpls2 = tpl_routes.api_templates(suite="第二套", _user=editor)
    assert [x["name"] for x in tpls2] == ["新简报"]
    assert suites.find_template("新简报", suite="第二套").is_file()
