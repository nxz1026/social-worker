#!/usr/bin/env python3
"""活动列表配对：计划序号与磁盘历史序号不一致时按活动名对齐。

2026-12-07 用户反馈：活动列表同时出现「18-爱邻议事会-第一期 未建目录」
和「— 13-爱邻议事会-第一期 已入库」。根因是计划（indicators 顺序）与
磁盘历史目录只差序号前缀，列表却按全名比对。这里锁住配对口径。
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "api"))

from engine import activities  # noqa: E402


def _plan(*names):
    return [{"seq": i + 1, "dirname": n} for i, n in enumerate(names)]


def test_pair_drifted_seq_prefix():
    planned = _plan("12-安全隐患专项排查-七彩花都B1",
                    "18-爱邻议事会-第一期")
    existing = ["12-安全隐患专项排查-七彩花都B1", "13-爱邻议事会-第一期"]
    out, missing, extra = activities.pair_planned(planned, existing)
    assert missing == [] and extra == []
    assert out[1]["existing"] == "13-爱邻议事会-第一期"


def test_pair_truly_missing_keeps_plan_dirname():
    out, missing, extra = activities.pair_planned(
        _plan("23-微创投公益行动-第一期"), [])
    assert out[0]["existing"] is None
    assert missing == ["23-微创投公益行动-第一期"]
    assert extra == []


def test_pair_extra_dir_not_in_plan():
    planned = _plan("18-爱邻议事会-第一期")
    existing = ["18-爱邻议事会-第一期", "99-临时活动-第一期"]
    out, missing, extra = activities.pair_planned(planned, existing)
    assert extra == ["99-临时活动-第一期"]
    assert out[0]["existing"] == "18-爱邻议事会-第一期"


def test_pair_duplicate_key_on_disk_first_wins():
    existing = ["13-爱邻议事会-第一期", "18-爱邻议事会-第一期"]
    out, missing, extra = activities.pair_planned(
        _plan("18-爱邻议事会-第一期"), existing)
    assert out[0]["existing"] == "13-爱邻议事会-第一期"
    assert missing == []
    assert extra == []


def test_split_match_consistent_with_pairing():
    planned_names = ["18-爱邻议事会-第一期", "21-微创投公益行动-第一期"]
    existing = ["13-爱邻议事会-第一期", "16-微创投公益行动-第一期"]
    to_create, to_skip = activities.match_existing(planned_names, existing)
    assert to_create == []
    assert to_skip == planned_names
