"""engine.activity：活动日期兜底（activity.yaml 没写活动时间时用编号里的日期）。

2026-12-10 实测：15-志愿服务-第二期的 activity.yaml 只有 code 与 status，
活动时间_cn 渲染成空串 → 简报机构行日期消失、监督记录日期格空白。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from engine import activity  # noqa: E402


@pytest.mark.parametrize("code,expect", [
    ("CDYJR2026006-C-1209001", "2026年12月9日"),
    ("cdyjr2026006-c-1209001", "2026年12月9日"),
    ("CDYJR2027001-C-0115002", "2027年1月15日"),
])
def test_编号反推活动日期(code, expect):
    assert activity._code_date_cn(code) == expect


@pytest.mark.parametrize("code", [
    None, "", "随便写的编号", "CDYJR2026006-C-1232001",   # 12月32日不存在
    "C-1209001", "CDYJR2026006-C-120900",
])
def test_编号不合格不猜日期(code):
    assert activity._code_date_cn(code) is None


def test_活动时间文本只取日期部分():
    """「2026-12-09 14:00-16:30」这类要裁成 2026年12月9日。"""
    assert activity._cn_date_only("2026-12-09 14:00-16:30") == "2026年12月9日"
    assert activity._cn_date_only("2026/12/9") == "2026年12月9日"
    assert activity._cn_date_only("没有日期") is None


def test_build_data_没有活动时间时用编号日期(tmp_path):
    """activity.yaml 只写 code + status 时，活动时间_cn 不能是 None。"""
    (tmp_path / "activity.yaml").write_text(
        "code: CDYJR2026006-C-1209001\nstatus: imported\n", encoding="utf8")

    data = activity.build_data("不存在的项目", str(tmp_path))

    assert data["活动时间_cn"] == "2026年12月9日"
