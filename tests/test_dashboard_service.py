"""仪表盘服务化测试：缓存命中/失效、todos 优先级排序、无 PG 静默降级、权限隔离。"""
from __future__ import annotations

import os
from datetime import datetime, timedelta
from pathlib import Path

import yaml

os.environ.setdefault("SOCIALWORK_DB_DSN", "postgresql://test:test@127.0.0.1/test")

from api.shared import dashboard_svc as svc
from api.state import TZ


def _make_act(root: Path, proj: str, dirname: str, data: dict) -> Path:
    d = root / proj / "活动" / dirname
    d.mkdir(parents=True, exist_ok=True)
    (d / "activity.yaml").write_text(
        yaml.safe_dump(data, allow_unicode=True), encoding="utf-8"
    )
    return d


def test_dashboard_todos_priority_and_cache(tmp_path: Path, monkeypatch):
    svc.invalidate_dashboard_cache()
    now = datetime.now(TZ).date()
    old_date = (now - timedelta(days=10)).isoformat()

    _make_act(tmp_path, "甲项目", "01-被退回", {
        "status": "draft",
        "workflow": {"stage": "changes_requested"},
    })
    _make_act(tmp_path, "甲项目", "02-滞后活动", {
        "status": "draft",
        "活动时间": old_date,
    })
    _make_act(tmp_path, "甲项目", "03-待审阅", {
        "status": "submitted",
        "workflow": {"stage": "submitted"},
    })
    _make_act(tmp_path, "乙项目", "01-无权限活动", {
        "status": "draft",
        "workflow": {"stage": "changes_requested"},
    })

    calls = {"list": 0}

    def fake_list():
        calls["list"] += 1
        return [
            {"name": "甲项目", "short": "甲"},
            {"name": "乙项目", "short": "乙"},
        ]

    monkeypatch.setattr(svc._projects, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(svc._projects, "list_projects", fake_list)
    monkeypatch.setattr(
        svc._projects, "load_project",
        lambda n: {"project": {"name": n, "short": n[:1]}},
    )
    monkeypatch.setattr(svc, "_people_todos", lambda _u: [])

    user = {"id": 2, "username": "ed", "role": "editor", "projects": {"甲项目": "write"}}
    out1 = svc.build_dashboard(user)
    assert [p["name"] for p in out1["projects"]] == ["甲项目"]
    kinds = [t["kind"] for t in out1["todos"]]
    assert kinds[0] == "changes_requested"
    assert set(kinds) == {"changes_requested", "activity_lag", "pending_review"}
    assert out1["todos"][0]["priority"] == "high"

    # 第二次读取应命中缓存，不再扫 load_project（list_projects 仍用于构建可见项目键）
    loads = {"n": 0}

    def counting_load(n):
        loads["n"] += 1
        return {"project": {"name": n, "short": n[:1]}}

    monkeypatch.setattr(svc._projects, "load_project", counting_load)
    out2 = svc.build_dashboard(user)
    assert loads["n"] == 0
    assert out2["todos"] == out1["todos"]

    # 失效后重新计算
    svc.invalidate_dashboard_cache()
    svc.build_dashboard(user)
    assert loads["n"] == 1


def test_people_todos_silent_when_db_unavailable(monkeypatch):
    monkeypatch.setattr(svc, "PG_DSN", "postgresql://bad:bad@127.0.0.1:1/nope")
    assert svc._people_todos({"id": 1, "role": "admin", "projects": {}}) == []
    assert svc._people_todos({"id": 2, "role": "viewer", "projects": {}}) == []
