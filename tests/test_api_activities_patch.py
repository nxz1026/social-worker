from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api.routes import activities as act_route  # noqa: E402
from engine import projects as _projects  # noqa: E402

ADMIN = {"id": 1, "username": "admin", "role": "admin", "projects": {}}


@pytest.fixture()
def act_env(tmp_path: Path, monkeypatch):
    proj_dir = tmp_path / "proj1"
    act_dir = proj_dir / "活动" / "01_破冰活动"
    act_dir.mkdir(parents=True, exist_ok=True)
    (act_dir / "activity.yaml").write_text(
        yaml.safe_dump({"code": "A01", "status": "created"}, allow_unicode=True),
        encoding="utf-8",
    )
    monkeypatch.setattr(_projects, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(
        act_route,
        "project_meta_or_404",
        lambda name: {"name": name, "short": name, "dir": proj_dir},
    )
    return proj_dir


def test_patch_activity_fields_only(act_env: Path):
    res = act_route.api_rename_activity(
        "proj1",
        "01_破冰活动",
        {"fields": {"活动时间": "2026-12-01 下午", "活动地点": "社区中心", "参与人数": 30}},
        user=ADMIN,
    )
    assert res["ok"] is True
    assert res["new"] == "01_破冰活动"
    data = yaml.safe_load((act_env / "活动" / "01_破冰活动" / "activity.yaml").read_text(encoding="utf-8"))
    assert data["code"] == "A01"
    assert data["活动时间"] == "2026-12-01 下午"
    assert data["活动地点"] == "社区中心"
    assert data["参与人数"] == 30


def test_patch_activity_rename_and_fields(act_env: Path):
    res = act_route.api_rename_activity(
        "proj1",
        "01_破冰活动",
        {"new_name": "01-迎新活动-社区", "fields": {"活动地点": "二楼会议室"}},
        user=ADMIN,
    )
    assert res["ok"] is True
    assert res["old"] == "01_破冰活动"
    assert res["new"] == "01-迎新活动-社区"
    assert not (act_env / "活动" / "01_破冰活动").exists()
    data = yaml.safe_load((act_env / "活动" / "01-迎新活动-社区" / "activity.yaml").read_text(encoding="utf-8"))
    assert data["活动地点"] == "二楼会议室"


def test_patch_activity_unknown_field_400(act_env: Path):
    with pytest.raises(HTTPException) as exc:
        act_route.api_rename_activity(
            "proj1",
            "01_破冰活动",
            {"foo": "bar"},
            user=ADMIN,
        )
    assert exc.value.status_code == 400
