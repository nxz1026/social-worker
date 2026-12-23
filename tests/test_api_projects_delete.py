"""项目管理页配套：DELETE /api/projects/{name}（2026-12-07）。

规则：仅 admin；confirm 必须等于项目名；不物理删除，整目录移到
<root>/.trash/projects/<项目名>-<时间戳>/，yaml 与原件一起搬走。
"""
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

import app  # noqa: E402
from engine import projects as _projects  # noqa: E402

ADMIN = {"id": 1, "username": "admin", "role": "admin", "projects": {}, "auth_type": "session"}
EDITOR = {"id": 2, "username": "editor", "role": "editor", "projects": {}}


class _Req:
    client = types.SimpleNamespace(host="127.0.0.1")
    headers: dict = {}


@pytest.fixture(autouse=True)
def _silent_audit(monkeypatch):
    monkeypatch.setattr("api.shared.audit.audit", lambda *a, **k: None)


@pytest.fixture
def projects_root(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    proj = root / "惠民社区保障资金项目"
    (proj / "活动").mkdir(parents=True)
    (proj / "惠民社区保障资金项目.yaml").write_text(
        yaml.safe_dump({"project": {"short": "惠民社区保障资金项目"}},
                       allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    monkeypatch.setattr(_projects, "PROJECTS_ROOT", root)
    return root


def _delete(name="惠民社区保障资金项目", confirm=None, user=ADMIN):
    return app.api_delete_project(name, _Req(),
                                 confirm=name if confirm is None else confirm,
                                 user=user, conn=None)


def test_delete_moves_project_to_trash(projects_root):
    src = projects_root / "惠民社区保障资金项目"
    r = _delete()
    assert r["ok"] is True and r["name"] == "惠民社区保障资金项目"
    assert not src.exists()
    dest = Path(r["moved_to"])
    assert dest.is_dir() and dest.parent.name == "projects"
    assert dest.parent.parent.name == ".trash"
    assert (dest / "惠民社区保障资金项目.yaml").is_file()
    assert (dest / "活动").is_dir()


def test_delete_requires_matching_confirm(projects_root):
    with pytest.raises(HTTPException) as exc:
        _delete(confirm="别的名字")
    assert exc.value.status_code == 400
    assert (projects_root / "惠民社区保障资金项目").is_dir()


def test_delete_requires_admin(projects_root):
    with pytest.raises(HTTPException) as exc:
        _delete(user=EDITOR)
    assert exc.value.status_code == 403
    assert (projects_root / "惠民社区保障资金项目").is_dir()


def test_delete_missing_project_404(projects_root):
    with pytest.raises(HTTPException) as exc:
        _delete(name="不存在的项目")
    assert exc.value.status_code == 404


def test_delete_rejects_path_traversal(projects_root):
    with pytest.raises(HTTPException) as exc:
        _delete(name="../projects/惠民社区保障资金项目")
    assert exc.value.status_code in (400, 404)
    assert (projects_root / "惠民社区保障资金项目").is_dir()
