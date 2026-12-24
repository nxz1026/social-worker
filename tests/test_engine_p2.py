"""engine P2：编号生成/解析 + 活动目录建改。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from engine import activities, coding, projects  # noqa: E402

HUADU_JILI = os.environ.get("SOCIALWORK_REAL_HUADU_JILI", "B社区激励资金项目")
HUIMIN = os.environ.get("SOCIALWORK_REAL_HUIMIN", "A社区保障资金项目")

# 这两个用例读真实项目 yaml；测试机没有项目资料时跳过，不能 fail。
requires_community_b_jili = pytest.mark.skipif(
    not (projects.PROJECTS_ROOT / HUADU_JILI).is_dir(),
    reason=f"缺少项目资料 {projects.PROJECTS_ROOT / HUADU_JILI}")
requires_community_a = pytest.mark.skipif(
    not (projects.PROJECTS_ROOT / HUIMIN).is_dir(),
    reason=f"缺少项目资料 {projects.PROJECTS_ROOT / HUIMIN}")


def test_make_code_sample():
    code = coding.make_code(year=2026, establish_month=5, act_month=12,
                            act_day=8, serial=1)
    assert code == "CDYJR2026005-C-1208001"


def test_make_code_pads_fields():
    assert coding.make_code(year=2026, establish_month=12, act_month=1,
                            act_day=1, serial=999) == "CDYJR2026012-C-0101999"


def test_make_code_rejects_out_of_range():
    ok = dict(year=2026, establish_month=5, act_month=12, act_day=8, serial=1)
    for field, bad in (("year", 1999), ("year", 2101),
                       ("establish_month", 0), ("establish_month", 13),
                       ("act_month", 0), ("act_month", 13),
                       ("act_day", 0), ("act_day", 32),
                       ("serial", 0), ("serial", 1000)):
        with pytest.raises(ValueError):
            coding.make_code(**{**ok, field: bad})


def test_make_code_rejects_impossible_date():
    with pytest.raises(ValueError):
        coding.make_code(year=2026, establish_month=5, act_month=2,
                         act_day=30, serial=1)
    # 2026 不是闰年但校验用闰年，2 月 29 日放行（活动日期不绑定年份）
    assert coding.make_code(year=2026, establish_month=5, act_month=2,
                            act_day=29, serial=1).endswith("-0229001")


def test_parse_code_roundtrip():
    code = "CDYJR2026005-C-1208001"
    assert coding.parse_code(code) == {
        "prefix": "CDYJR",
        "year": 2026,
        "establish_month": 5,
        "act_month": 12,
        "act_day": 8,
        "serial": 1,
    }
    p = coding.parse_code(code)
    assert coding.make_code(year=p["year"],
                            establish_month=p["establish_month"],
                            act_month=p["act_month"],
                            act_day=p["act_day"],
                            serial=p["serial"]) == code


def test_parse_code_rejects_bad_format():
    for bad in ("abc", "", "CDYJR2026005-C-120800", "CDYJR2026005-1208001"):
        with pytest.raises(ValueError):
            coding.parse_code(bad)


def test_parse_legacy_lowercase_seven_digit_tail():
    """7 位尾巴旧编号与新格式同形，按新格式解释：月 11 日 05 流水 001。"""
    parsed = coding.parse_code("CDYJR2026005-c-1105001")
    assert parsed["year"] == 2026
    assert parsed["establish_month"] == 5
    assert parsed["act_month"] == 11
    assert parsed["act_day"] == 5
    assert parsed["serial"] == 1


def test_parse_legacy_eight_digit_tail():
    """2026-11-18 方案 B 的 8 位尾巴仍可解析，活动日丢失。"""
    p = coding.parse_code("CDYJR2026008-C-16110001")
    assert p["act_type"] == 1 and p["act_year"] == 6
    assert p["act_month"] == 11 and p["serial"] == 1
    assert p["act_day"] is None


@pytest.mark.parametrize("raw,want", [
    ("2026-12-08 10:00-12:30", (12, 8)),
    ("2026年12月8日", (12, 8)),
    ("2026/12/08", (12, 8)),
    ("12月8日", (12, 8)),
    ("2026-12-01 下午", (12, 1)),
    ("2026-13-01", None),
    ("2026-02-30", None),
    ("", None),
    ("待定", None),
])
def test_activity_date(raw, want):
    assert coding.activity_date(raw) == want


def test_next_serial_counts_only_same_date():
    codes = [
        "CDYJR2026005-C-1208001",    # 同立项年月同日：最大
        "CDYJR2026005-C-1208002",
        "CDYJR2026005-C-1209001",    # 不同活动日
        "CDYJR2026006-C-1208001",    # 不同签约月
        "CDYJR2025005-C-1208009",    # 不同立项年
        "CDYJR2026005-C-16010017",   # 旧 8 位尾巴，无活动日，跳过
        "随手起的目录名",
    ]
    assert coding.next_serial(codes, year=2026, establish_month=5,
                              act_month=12, act_day=8) == 3


def test_next_serial_starts_at_one():
    assert coding.next_serial([], year=2026, establish_month=5,
                              act_month=12, act_day=8) == 1


def test_bump_serial():
    assert coding.bump_serial("CDYJR2026005-C-1208009") == "CDYJR2026005-C-1208010"
    assert coding.bump_serial("垃圾") == "垃圾"


@requires_community_b_jili
def test_project_meta_community_b_jili():
    meta = projects.project_meta(HUADU_JILI)
    assert meta["name"] == HUADU_JILI
    assert meta["short"] == HUADU_JILI
    assert meta["has_config"] is True
    assert meta["establish_month"] == 8
    assert meta["act_types"]["情境式游园会"] == 3
    assert meta["code"] == ""


@requires_community_a
def test_project_meta_community_a():
    meta = projects.project_meta(HUIMIN)
    assert meta["establish_month"] == 6
    assert meta["act_types"] == {
        "走访调研": 1, "联盟成立大会": 2, "街区氛围营造": 3,
        "爱邻议事会": 4, "共治行动": 5, "志愿服务": 6, "项目成果展": 7,
    }


def test_project_meta_without_yaml(tmp_path, monkeypatch):
    """无 yaml 的项目：project_meta 返回空配置（用 tmp 目录造）。"""
    (tmp_path / "无配置的项目").mkdir()
    monkeypatch.setattr(projects, "PROJECTS_ROOT", tmp_path)
    meta = projects.project_meta("无配置的项目")
    assert meta["has_config"] is False
    assert meta["establish_month"] is None
    assert meta["act_types"] == {}


def test_project_meta_rejects_traversal():
    with pytest.raises(ValueError):
        projects.project_meta("..")


def test_activity_dirs_only_top_level(tmp_path):
    act = tmp_path / "活动"
    act.mkdir()
    (act / "01-甲-第一期").mkdir()
    (act / "02-乙-第一期").mkdir()
    (act / "01-甲-第一期" / "子目录").mkdir()
    (act / "散文件.txt").write_text("x", encoding="utf-8")
    dirs = activities.activity_dirs(tmp_path)
    assert set(dirs) == {"01-甲-第一期", "02-乙-第一期"}
    assert all(p.is_absolute() for p in dirs.values())


def test_activity_dirs_missing_dir(tmp_path):
    assert activities.activity_dirs(tmp_path) == {}


def test_create_activity_dirs_idempotent(tmp_path):
    planned = [
        {"dirname": "01-走访调研-第一期"},
        {"dirname": "02-联盟成立大会-第一期"},
    ]
    first = activities.create_activity_dirs(tmp_path, planned)
    assert first == ["01-走访调研-第一期", "02-联盟成立大会-第一期"]
    assert (tmp_path / "活动" / "01-走访调研-第一期").is_dir()
    # 第二次全部已存在，返回空列表
    assert activities.create_activity_dirs(tmp_path, planned) == []
    # 只建目录，不写文件
    assert list((tmp_path / "活动" / "01-走访调研-第一期").iterdir()) == []


def test_create_activity_dirs_rejects_traversal(tmp_path):
    with pytest.raises(ValueError):
        activities.create_activity_dirs(tmp_path, [{"dirname": "../逃逸"}])


def test_rename_activity_dir(tmp_path):
    act = tmp_path / "活动"
    act.mkdir()
    (act / "10-矛盾闭环处置运行-第一期").mkdir()
    activities.rename_activity_dir(tmp_path, "10-矛盾闭环处置运行-第一期",
                                  "10-矛盾闭环处置-第一期")
    assert (act / "10-矛盾闭环处置-第一期").is_dir()
    assert not (act / "10-矛盾闭环处置运行-第一期").exists()


def test_rename_activity_dir_missing_old(tmp_path):
    with pytest.raises(FileNotFoundError):
        activities.rename_activity_dir(tmp_path, "不存在-第一期", "新名字-第一期")


def test_rename_activity_dir_target_exists(tmp_path):
    act = tmp_path / "活动"
    act.mkdir()
    (act / "甲-第一期").mkdir()
    (act / "乙-第一期").mkdir()
    with pytest.raises(ValueError):
        activities.rename_activity_dir(tmp_path, "甲-第一期", "乙-第一期")


def test_rename_activity_dir_rejects_path_chars(tmp_path):
    act = tmp_path / "活动"
    act.mkdir()
    (act / "甲-第一期").mkdir()
    with pytest.raises(ValueError):
        activities.rename_activity_dir(tmp_path, "甲-第一期", "../乙")
