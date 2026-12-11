from __future__ import annotations

import os
import sys
import types
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api.routes import docs as docs_route  # noqa: E402
from api.shared import domain as domain_mod  # noqa: E402

ADMIN = {"id": 1, "username": "admin", "role": "admin", "projects": {}}
REQ = types.SimpleNamespace(client=types.SimpleNamespace(host="127.0.0.1"))


@pytest.fixture()
def doc_env(tmp_path: Path, monkeypatch):
    (tmp_path / "state").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    (tmp_path / "config" / "feishu-flow.yaml").write_text(
        yaml.safe_dump({
            "categories": ["活动", "财务", "督导"],
            "projects": {
                "huimin": {"label": "惠民项目", "vault": "vault-huimin"},
                "huadu": {"label": "花都项目", "vault": "vault-huadu"},
            },
        }, allow_unicode=True),
        encoding="utf-8",
    )
    md_file = tmp_path / "vault-huimin" / "md" / "活动" / "doc1.md"
    md_file.parent.mkdir(parents=True, exist_ok=True)
    md_file.write_text("原始内容", encoding="utf-8")

    src_file = tmp_path / "sources" / "projects" / "huimin" / "活动" / "doc1.docx"
    src_file.parent.mkdir(parents=True, exist_ok=True)
    src_file.write_bytes(b"dummy")

    manifest = {
        "files": {
            "tok-123": {
                "token": "tok-123",
                "project": "huimin",
                "category": "活动",
                "name": "doc1.docx",
                "title": "原标题",
                "summary": "原摘要",
                "md": "vault-huimin/md/活动/doc1.md",
                "source": "sources/projects/huimin/活动/doc1.docx",
            }
        }
    }
    (tmp_path / "state" / "manifest.yaml").write_text(
        yaml.safe_dump(manifest, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    monkeypatch.setattr(docs_route, "ROOT", tmp_path)
    monkeypatch.setattr(domain_mod, "_root", lambda: tmp_path)
    monkeypatch.setattr(docs_route, "_flow", lambda: {
        "categories": ["活动", "财务", "督导"],
        "projects": {
            "huimin": {"label": "惠民项目", "vault": "vault-huimin"},
            "huadu": {"label": "花都项目", "vault": "vault-huadu"},
        },
    })
    monkeypatch.setattr(docs_route, "_dynamic_projects", lambda: {})
    monkeypatch.setattr(docs_route, "audit", lambda *a, **kw: None)
    monkeypatch.setattr(
        docs_route.subprocess,
        "run",
        lambda *a, **kw: types.SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    return tmp_path


def test_patch_doc_title_summary_content(doc_env: Path):
    res = docs_route.update_doc(
        "tok-123",
        {"title": "新标题", "summary": "新摘要", "content": "新内容"},
        REQ,
        user=ADMIN,
        conn=None,
    )
    assert res["ok"] is True
    assert (doc_env / "vault-huimin" / "md" / "活动" / "doc1.md").read_text(encoding="utf-8") == "新内容"
    mf = yaml.safe_load((doc_env / "state" / "manifest.yaml").read_text(encoding="utf-8"))
    e = mf["files"]["tok-123"]
    assert e["title"] == "新标题"
    assert e["summary"] == "新摘要"


def test_patch_doc_move_category(doc_env: Path):
    res = docs_route.update_doc(
        "tok-123",
        {"category": "财务"},
        REQ,
        user=ADMIN,
        conn=None,
    )
    assert res["ok"] is True
    assert not (doc_env / "vault-huimin" / "md" / "活动" / "doc1.md").exists()
    assert (doc_env / "vault-huimin" / "md" / "财务" / "doc1.md").is_file()
    assert not (doc_env / "sources" / "projects" / "huimin" / "活动" / "doc1.docx").exists()
    assert (doc_env / "sources" / "projects" / "huimin" / "财务" / "doc1.docx").is_file()
    mf = yaml.safe_load((doc_env / "state" / "manifest.yaml").read_text(encoding="utf-8"))
    assert "tok-123" in mf["files"]
    assert mf["files"]["tok-123"]["category"] == "财务"


def test_patch_doc_move_project_and_permission(doc_env: Path):
    limited_user = {"id": 2, "username": "u1", "role": "editor", "projects": {"惠民项目": "write"}}
    with pytest.raises(HTTPException) as exc:
        docs_route.update_doc("tok-123", {"project": "huadu"}, REQ, user=limited_user, conn=None)
    assert exc.value.status_code == 403

    res = docs_route.update_doc("tok-123", {"project": "huadu"}, REQ, user=ADMIN, conn=None)
    assert res["ok"] is True
    assert (doc_env / "vault-huadu" / "md" / "活动" / "doc1.md").is_file()
    assert (doc_env / "sources" / "projects" / "huadu" / "活动" / "doc1.docx").is_file()
    mf = yaml.safe_load((doc_env / "state" / "manifest.yaml").read_text(encoding="utf-8"))
    assert mf["files"]["tok-123"]["project"] == "huadu"


@pytest.mark.parametrize("payload", [
    {},
    {"title": "  "},
    {"category": "不存在类别"},
    {"project": "不存在项目"},
])
def test_patch_doc_invalid_400(doc_env: Path, payload: dict):
    with pytest.raises(HTTPException) as exc:
        docs_route.update_doc("tok-123", payload, REQ, user=ADMIN, conn=None)
    assert exc.value.status_code == 400
