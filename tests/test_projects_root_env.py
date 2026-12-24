"""验证 engine/projects.py 的 _default_projects_root 优先级。"""

from __future__ import annotations

from pathlib import Path

from engine import projects as proj_mod


def test_projects_root_priority(monkeypatch):
    monkeypatch.delenv("SOCIAL_WORK_PROJECTS", raising=False)
    monkeypatch.delenv("SOCIAL_WORK_ROOT", raising=False)
    assert proj_mod._default_projects_root() == Path("/srv/social-work/projects")

    monkeypatch.setenv("SOCIAL_WORK_ROOT", "/tmp/custom-root")
    assert proj_mod._default_projects_root() == Path("/tmp/custom-root/projects")

    monkeypatch.setenv("SOCIAL_WORK_PROJECTS", "/tmp/explicit-projects")
    assert proj_mod._default_projects_root() == Path("/tmp/explicit-projects")
