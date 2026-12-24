#!/usr/bin/env python3
"""用户管理的项目授权入参（api/admin._projects_payload）。

钉住：授权只认项目根目录里真实存在的名字（目录名或 short），
老英文键 / 拼错的名字必须 400，不能落进 user_projects。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
sys.path.insert(0, str(REPO))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api import admin  # noqa: E402

HUIMIN = "A社区保障资金项目"
FENSHUI = "C社区（自主实施）"


@pytest.fixture()
def projects(monkeypatch):
    items = [
        {"name": HUIMIN, "data": {"project": {"short": "A社区"}}},
        {"name": FENSHUI, "data": {"project": {"short": "C社区"}}},
    ]
    monkeypatch.setattr(admin._projects, "list_projects", lambda: items)
    return items


def test_accepts_full_name(projects):
    assert admin._projects_payload({HUIMIN: "write"}) == {HUIMIN: "write"}


def test_normalizes_short_to_full_name(projects):
    assert admin._projects_payload({"C社区": "readonly"}) == {FENSHUI: "readonly"}


def test_accepts_legacy_list_form(projects):
    assert admin._projects_payload([HUIMIN]) == {HUIMIN: "write"}


def test_rejects_unknown_project(projects):
    with pytest.raises(admin.HTTPException) as ei:
        admin._projects_payload({"community_a": "write"})
    assert ei.value.status_code == 400
    assert "未知项目" in ei.value.detail


def test_rejects_typo(projects):
    with pytest.raises(admin.HTTPException) as ei:
        admin._projects_payload({"A社区保障资金项": "write"})
    assert ei.value.status_code == 400


def test_rejects_bad_access(projects):
    with pytest.raises(admin.HTTPException) as ei:
        admin._projects_payload({HUIMIN: "owner"})
    assert ei.value.status_code == 400


def test_keeps_raw_when_no_projects_exist(monkeypatch):
    """全新安装（项目根还没建）无从判断，保持原样入库，不能拒收。"""
    monkeypatch.setattr(admin._projects, "list_projects", lambda: [])
    assert admin._projects_payload({"community_a": "write"}) == {"community_a": "write"}
