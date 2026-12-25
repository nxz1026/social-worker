"""Stage 3 督导审阅批注流与前端模块化语法检查单元测试。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException

from api.routes import activities as act_routes
from engine import projects as eng_projects


def _make_activity(tmp_path: Path) -> Path:
    pdir = tmp_path / "演示项目"
    adir = pdir / "活动" / "01-测试活动"
    adir.mkdir(parents=True)
    (pdir / "project.yaml").write_text(
        yaml.safe_dump({"project": {"name": "演示项目", "short": "演示"}}, allow_unicode=True),
        encoding="utf-8",
    )
    (adir / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026006-C-1214001", "status": "generated"}, allow_unicode=True),
        encoding="utf-8",
    )
    return adir


def test_supervisor_workflow_transitions_and_permissions(tmp_path: Path, monkeypatch):
    _make_activity(tmp_path)
    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", tmp_path)

    editor = {"id": 2, "username": "ed", "real_name": "小李", "role": "editor", "projects": {"演示项目": "write"}}
    admin = {"id": 1, "username": "adm", "real_name": "督导王", "role": "admin", "projects": {"演示项目": "write"}}

    class _Req:
        client = type("C", (), {"host": "127.0.0.1"})()

    # 初始为 draft，且活动详情附带 workflow
    init = act_routes.api_get_activity_workflow("演示项目", "01-测试活动", user=editor)
    assert init["stage"] == "draft"
    detail = act_routes.api_activity_detail("演示项目", "01-测试活动", user=editor)
    assert detail["workflow"]["stage"] == "draft"

    # editor 提交审阅
    r1 = act_routes.api_transition_activity_workflow(
        "演示项目", "01-测试活动", {"action": "submit"}, request=_Req(), user=editor, conn=None
    )
    assert r1["workflow"]["stage"] == "submitted"

    # editor 不能自行通过或驳回（403）
    with pytest.raises(HTTPException) as ei:
        act_routes.api_transition_activity_workflow(
            "演示项目", "01-测试活动", {"action": "approve"}, request=_Req(), user=editor, conn=None
        )
    assert ei.value.status_code == 403

    # admin 驳回但不填批注 → 400
    with pytest.raises(HTTPException) as ei2:
        act_routes.api_transition_activity_workflow(
            "演示项目", "01-测试活动", {"action": "request_changes", "comment": ""}, request=_Req(), user=admin, conn=None
        )
    assert ei2.value.status_code == 400

    # admin 驳回并填批注
    r2 = act_routes.api_transition_activity_workflow(
        "演示项目", "01-测试活动",
        {"action": "request_changes", "comment": "请补齐第 7 项简报照片图注"},
        request=_Req(), user=admin, conn=None,
    )
    assert r2["workflow"]["stage"] == "changes_requested"
    assert "照片图注" in r2["workflow"]["comment"]
    assert len(r2["workflow"]["history"]) == 2

    # admin 审阅通过
    r3 = act_routes.api_transition_activity_workflow(
        "演示项目", "01-测试活动", {"action": "approve"}, request=_Req(), user=admin, conn=None
    )
    assert r3["workflow"]["stage"] == "approved"

    # editor 可退回草稿
    r4 = act_routes.api_transition_activity_workflow(
        "演示项目", "01-测试活动", {"action": "reopen"}, request=_Req(), user=editor, conn=None
    )
    assert r4["workflow"]["stage"] == "draft"


def test_web_esm_modules_syntax_valid():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    repo = Path(__file__).resolve().parent.parent
    assets = sorted((repo / "web" / "assets").glob("*.js"))
    assert assets, "web/assets/*.js missing (run pnpm --dir web-src build)"
    for asset in assets:
        r = subprocess.run([node, "--check", str(asset)], capture_output=True, text=True)
        assert r.returncode == 0, f"{asset.name} syntax error: {r.stderr}"
