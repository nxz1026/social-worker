"""授权边界、审计脱敏、布尔/角色解析。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

import app  # noqa: E402
from api.admin import valid_role
from api.deps import scopes_of
from api.shared.audit import safe_detail  # noqa: E402


def _user(projects=None, role="editor"):
    # projects 现在是 {项目: 'readonly'|'write'}，不再是列表
    return {"id": 1, "username": "u", "role": role, "projects": projects or {}}


def test_scopes_of_zero_projects_is_empty():
    assert scopes_of(_user({})) == []
    assert scopes_of(_user({"community_b": "write"})) == ["community_b"]


def test_scopes_of_rejects_foreign_project():
    with pytest.raises(app.HTTPException) as exc:
        scopes_of(_user({"community_a": "write"}), "community_b")
    assert exc.value.status_code == 403








def test_safe_detail_redacts_secrets_and_case_text():
    out = safe_detail({
        "password": "<占位口令>", "token": "abc", "context": "个案正文",
        "role": "admin", "projects": ["community_b"],
    })
    assert out["password"] == "<redacted>"
    assert out["token"] == "<redacted>"
    assert out["context"] == "<redacted>"
    assert out["role"] == "admin"
    assert out["projects"] == ["community_b"]




