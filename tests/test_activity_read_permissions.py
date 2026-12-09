"""活动级读权限：user_projects 存项目全名时不能再 403。

2026-12-09 实测：pyy（editor，user_projects 存「分水惠和（自主实施）」write）
用自己签发的 API Key 调活动详情/文件列表/下载，全部 403「无项目 … 权限」，
但 GET /api/me 和项目详情都正常。

根因：activity_meta_or_404 用 `meta["short"] not in scopes_of(user)` 判读权限，
而 scopes_of 返回的是 user_projects 的项目名（全名）；分水惠和的 short 是
「分水惠和」，比不中 → 非 admin 账号一律 403。/check、/code 两个端点同病。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from fastapi import HTTPException  # noqa: E402

from api.routes import projects as project_routes  # noqa: E402
from api.shared.domain import activity_meta_or_404  # noqa: E402
from engine import projects as _projects  # noqa: E402

NAME = "分水惠和（自主实施）"
SHORT = "分水惠和"
ACT = "01-耕读记志愿传播服务-第一期"

RYAN = {"id": 433, "username": "pyy", "role": "editor",
        "projects": {NAME: "write"}, "auth_type": "api_key"}
OUTSIDER = {"id": 9, "username": "out", "role": "editor",
            "projects": {"惠民社区保障资金项目": "write"}, "auth_type": "api_key"}


@pytest.fixture
def env(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = root / NAME
    (project / "活动" / ACT).mkdir(parents=True)
    (project / f"{NAME}.yaml").write_text(
        yaml.safe_dump({"project": {"short": SHORT,
                                    "code_rules": {"establish_month": 7}}},
                       allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    (project / "活动" / ACT / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026007-C-1209001", "status": "created"},
                       allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    monkeypatch.setattr(_projects, "PROJECTS_ROOT", root)
    return root


def test_short_differs_from_full_name(env):
    """前提：这个项目的 short 和全名确实不同，否则测不出问题。"""
    assert _projects.project_meta(NAME)["short"] != NAME


def test_editor_with_full_name_can_read_activity(env):
    act_dir, meta = activity_meta_or_404(NAME, ACT, RYAN)
    assert act_dir.is_dir()
    assert meta["name"] == NAME


def test_editor_with_full_name_can_check_and_code(env):
    """同一条 scopes_of 误用也在 /check、/code 上。"""
    meta = project_routes.project_meta_or_404(NAME)
    assert project_routes.project_allowed(RYAN, meta) is True
    # 直接调编号预览：不应该 403
    out = project_routes.api_project_code(NAME, act_month=12, act_day=9,
                                          user=RYAN, conn=None)
    assert out["code"].startswith("CDYJR2026007-C-1209")


def test_editor_without_project_still_403(env):
    with pytest.raises(HTTPException) as exc:
        activity_meta_or_404(NAME, ACT, OUTSIDER)
    assert exc.value.status_code == 403


def test_short_authorization_still_works(env):
    """user_projects 存 short 的老数据也要认（_project_keys 双向）。"""
    by_short = {"id": 7, "username": "a", "role": "editor",
                "projects": {SHORT: "readonly"}, "auth_type": "session"}
    act_dir, _meta = activity_meta_or_404(NAME, ACT, by_short)
    assert act_dir.is_dir()


def test_admin_always_allowed(env):
    admin = {"id": 4, "username": "admin", "role": "admin",
             "projects": {}, "auth_type": "session"}
    act_dir, _meta = activity_meta_or_404(NAME, ACT, admin)
    assert act_dir.is_dir()
