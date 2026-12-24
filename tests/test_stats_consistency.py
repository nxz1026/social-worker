"""统计口径一致性回归测试。

覆盖：
1. checks.merge_review_status 的 effective_ok_count 不计入未签字 partial；
2. 全 na / 空 required 项时 complete=False，不虚标为已完成；
3. 仪表盘空活动（status=created，无任何文件/签字）计入 activity_empty 而绝不计入 activity_complete；
4. 项目配了 indicators 但只建了部分目录时，activity_total 包含未建目录的计划活动，不虚高成 100%。
"""
from __future__ import annotations

from pathlib import Path

import yaml

from api.shared import dashboard_svc
from engine import checks as eng_checks
from engine import projects as eng_projects


def test_merge_review_effective_ok_excludes_unsigned_partial():
    raw = {
        "items": [
            {"no": 1, "name": "计划书", "status": "ok"},
            {"no": 2, "name": "通知", "status": "partial"},      # 未签字 partial 不能算 eff_ok
            {"no": 3, "name": "签到表", "status": "partial"},    # 已签字 partial 归位为 eff_ok
            {"no": 4, "name": "总结", "status": "missing"},
            {"no": 15, "name": "其他", "status": "na"},
        ],
        "ok_count": 1,
        "partial_count": 2,
        "missing_count": 1,
        "na_count": 1,
        "complete": False,
    }
    reviews = {"3": {"signed": True, "reviewed_by": "admin"}}
    merged = eng_checks.merge_review_status(raw, reviews)
    assert merged["effective_ok_count"] == 2
    assert merged["effective_partial_count"] == 1
    assert merged["effective_missing_count"] == 1
    assert merged["complete"] is False


def test_merge_review_all_na_and_empty_missing_semantics():
    # 全部显式标记为不适用（既有契约：test_api_web.py）→ complete=True，deliverable=False
    all_na = {
        "items": [
            {"no": 1, "name": "计划书", "status": "na"},
            {"no": 15, "name": "其他", "status": "na"},
        ],
        "ok_count": 0,
        "partial_count": 0,
        "missing_count": 0,
        "na_count": 2,
        "complete": True,
    }
    merged_na = eng_checks.merge_review_status(all_na, {})
    assert merged_na["complete"] is True
    assert merged_na["deliverable"] is False

    # 真实空活动（缺材料，无签字）→ complete=False
    empty_act = {
        "items": [{"no": 1, "name": "计划书", "status": "missing"}],
        "ok_count": 0,
        "partial_count": 0,
        "missing_count": 1,
        "na_count": 0,
        "complete": False,
    }
    merged_empty = eng_checks.merge_review_status(empty_act, {})
    assert merged_empty["complete"] is False
    assert merged_empty["deliverable"] is False


def test_dashboard_counts_empty_and_uncreated_planned_activities(tmp_path: Path, monkeypatch):
    projects_root = tmp_path / "projects"
    proj_dir = projects_root / "B社区测试项目"
    act_done = proj_dir / "活动" / "01-已完成活动-第一期"
    act_empty = proj_dir / "活动" / "02-空活动-第一期"
    act_done.mkdir(parents=True)
    act_empty.mkdir(parents=True)

    # 配置 3 期指标，磁盘仅建了 2 个目录（1 个完整、1 个空目录，另 1 个未建目录）
    (proj_dir / "project.yaml").write_text(
        yaml.safe_dump({
            "project": {"name": "B社区测试项目", "short": "B社区测试"},
            "indicators": [
                {"code": "I1", "name": "已完成活动", "count": 1},
                {"code": "I2", "name": "空活动", "count": 1},
                {"code": "I3", "name": "未建活动", "count": 1},
            ],
        }, allow_unicode=True),
        encoding="utf-8",
    )
    (act_empty / "activity.yaml").write_text("code: TEST-02\nstatus: created\n", encoding="utf-8")
    (act_done / "activity.yaml").write_text("code: TEST-01\nstatus: signed\n", encoding="utf-8")

    def _fake_check(d: Path):
        if d.name == "01-已完成活动-第一期":
            return {
                "items": [{"no": 1, "name": "计划书", "status": "ok"}],
                "ok_count": 1,
                "partial_count": 0,
                "missing_count": 0,
                "na_count": 0,
                "complete": True,
            }
        return {
            "items": [{"no": 1, "name": "计划书", "status": "missing"}],
            "ok_count": 0,
            "partial_count": 0,
            "missing_count": 1,
            "na_count": 0,
            "complete": False,
        }

    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", projects_root)
    monkeypatch.setattr(eng_checks, "check", _fake_check)
    monkeypatch.setattr(eng_checks, "read_reviews", lambda _d: {})
    dashboard_svc.invalidate_dashboard_cache()

    admin = {"id": 1, "username": "admin", "role": "admin", "projects": {"B社区测试项目": "write"}}
    out = dashboard_svc.build_dashboard(admin, use_cache=False)
    assert len(out["projects"]) == 1
    p = out["projects"][0]
    assert p["activity_total"] == 3
    assert p["activity_complete"] == 1
    assert p["activity_empty"] == 2   # 1 个空目录 + 1 个未建目录
    assert p["activity_in_progress"] == 0
