"""engine P1：项目主数据读取 + 活动拆分。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from engine import activities, projects  # noqa: E402

HUADU_JILI = os.environ.get("SOCIALWORK_REAL_HUADU_JILI", "B社区激励资金项目")
HUIMIN = os.environ.get("SOCIALWORK_REAL_HUIMIN", "A社区保障资金项目")
HUADU_BAOZHANG = os.environ.get("SOCIALWORK_REAL_HUADU_BAOZHANG", "B社区保障资金项目")

# 这两个用例读真实项目 yaml；测试机没有项目资料时跳过，不能 fail。
requires_community_b_jili = pytest.mark.skipif(
    not (projects.PROJECTS_ROOT / HUADU_JILI).is_dir(),
    reason=f"缺少项目资料 {projects.PROJECTS_ROOT / HUADU_JILI}")
requires_community_a = pytest.mark.skipif(
    not (projects.PROJECTS_ROOT / HUIMIN).is_dir(),
    reason=f"缺少项目资料 {projects.PROJECTS_ROOT / HUIMIN}")


def test_ordinal_basic():
    assert activities.ordinal(1) == "一"
    assert activities.ordinal(10) == "十"
    assert activities.ordinal(12) == "十二"


def test_ordinal_tens_and_out_of_range():
    assert activities.ordinal(11) == "十一"
    assert activities.ordinal(20) == "二十"
    assert activities.ordinal(21) == "二十一"
    assert activities.ordinal(0) == "0"
    assert activities.ordinal(100) == "100"


@requires_community_b_jili
def test_plan_activities_community_b_jili():
    data = projects.load_project(HUADU_JILI)
    acts = activities.plan_activities(data)
    assert len(acts) == 11
    assert acts[0]["dirname"].endswith("01-队伍招募与组建-第一期")
    assert acts[0]["seq"] == 1
    # count=3 的指标拆成三期的预算均摊
    assert acts[1]["dirname"].endswith("02-队伍赋能培训-第一期")
    assert acts[2]["dirname"].endswith("03-队伍赋能培训-第二期")
    assert acts[3]["dirname"].endswith("04-队伍赋能培训-第三期")
    assert acts[3]["activity_budget"] == round(4400 / 3, 2)


@requires_community_a
def test_plan_activities_community_a():
    data = projects.load_project(HUIMIN)
    acts = activities.plan_activities(data)
    assert len(acts) == 17
    assert acts[-1]["dirname"].endswith("17-项目成果展-第一期")
    assert [a["seq"] for a in acts] == list(range(1, 18))


def test_plan_activities_empty_indicators():
    assert activities.plan_activities({}) == []
    assert activities.plan_activities({"indicators": []}) == []


def test_load_project_rejects_traversal():
    with pytest.raises(ValueError):
        projects.load_project("..")
    with pytest.raises(ValueError):
        projects.load_project("../B社区激励资金项目")
    with pytest.raises(ValueError):
        projects.load_project("")
    with pytest.raises(ValueError):
        projects.load_project("/etc")


def test_list_projects_includes_dir_without_yaml(tmp_path, monkeypatch):
    """无 yaml 的项目目录也要出现在列表里（用 tmp 目录造，不依赖真实磁盘状态）。"""
    (tmp_path / "有配置的项目").mkdir()
    (tmp_path / "有配置的项目" / "有配置的项目.yaml").write_text(
        "project:\n  short: 有配置的项目\n", encoding="utf-8")
    (tmp_path / "无配置的项目").mkdir()
    monkeypatch.setattr(projects, "PROJECTS_ROOT", tmp_path)

    items = projects.list_projects()
    assert len(items) == 2
    by_name = {p["name"]: p for p in items}
    assert by_name["无配置的项目"]["has_config"] is False
    assert by_name["无配置的项目"]["data"] is None
    assert by_name["有配置的项目"]["has_config"] is True
    assert by_name["有配置的项目"]["data"]["project"]["short"] == "有配置的项目"


def test_list_existing_activities_missing_dir_returns_empty(tmp_path):
    assert activities.list_existing_activities(tmp_path) == []


def test_no_extras_strips():
    assert activities.no_extras("  CDYJR2026001  ") == "CDYJR2026001"
