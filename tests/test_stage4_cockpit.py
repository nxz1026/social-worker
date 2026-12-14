"""Stage 4 管理驾驶舱、整项目验收包导出、LLM 质量账本与模板套自检单元测试。"""
from __future__ import annotations

import asyncio
import io
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import docx
import yaml

from api import state as api_state
from api.routes import misc as misc_routes
from api.routes import projects as proj_routes
from engine import llm_metrics
from engine import projects as eng_projects


def test_llm_metrics_record_and_summarize():
    llm_metrics._MEM_ROWS.clear()
    llm_metrics.record_llm_metric(task="brief", duration_ms=1200, self_check_score=96, status="ok")
    llm_metrics.record_llm_metric(task="brief", duration_ms=1800, self_check_score=84, status="ok")
    llm_metrics.record_llm_metric(task="plan", duration_ms=500, status="failed", error="timeout")

    s = llm_metrics.summarize_llm_metrics(days=30)
    assert s["total_calls"] == 3
    assert s["success_calls"] == 2
    assert s["avg_self_check_score"] == 90.0
    assert s["by_task"]["brief"]["count"] == 2
    assert s["by_task"]["plan"]["success_rate"] == 0.0


def test_dashboard_alerts_and_export_pack(tmp_path: Path, monkeypatch):
    tz = timezone(timedelta(hours=8))
    now = datetime.now(tz)
    end_soon = (now + timedelta(days=10)).strftime("%Y-%m-%d")
    lag_day = (now - timedelta(days=12)).strftime("%Y-%m-%d")

    pdir = tmp_path / "驾驶舱演示项目"
    adir = pdir / "活动" / "01-社区议事"
    adir.mkdir(parents=True)
    (adir / "_llm").mkdir()
    (adir / "_llm" / "cache.json").write_text("{}", encoding="utf-8")
    (adir / "01-计划书.docx").write_bytes(b"PK\x03\x04demo")
    (pdir / "project.yaml").write_text(
        yaml.safe_dump({
            "project": {
                "name": "驾驶舱演示项目",
                "short": "驾驶舱演示",
                "period": {"start": "2026-01-01", "end": end_soon},
            },
            "budget": {"total": 50000},
            "parties": {"executer": {"name": "成都市益嘉仁社会工作服务中心"}},
        }, allow_unicode=True),
        encoding="utf-8",
    )
    (adir / "activity.yaml").write_text(
        yaml.safe_dump({
            "code": "CDYJR2026006-C-1201001",
            "活动时间": lag_day,
            "workflow": {"stage": "submitted"},
        }, allow_unicode=True),
        encoding="utf-8",
    )

    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", tmp_path)
    user = {"id": 1, "username": "admin", "role": "admin", "projects": {"驾驶舱演示项目": "write"}}

    # 1. Dashboard 返回预算、剩余天数与三类预警
    dash = misc_routes.api_dashboard(user=user)
    assert len(dash["projects"]) == 1
    pinfo = dash["projects"][0]
    assert pinfo["budget_total"] == 50000
    assert pinfo["submitted_count"] == 1
    assert pinfo["days_left"] == 10
    kinds = {a["kind"] for a in dash["alerts"]}
    assert {"project_deadline", "activity_lag", "pending_review"}.issubset(kinds)

    # 2. 一键导出整项目验收包 ZIP，含自评报告且排除 _llm
    resp = proj_routes.api_export_project_pack("驾驶舱演示项目", user=user)

    async def _collect():
        chunks = []
        async for ch in resp.body_iterator:
            chunks.append(ch if isinstance(ch, bytes) else ch.encode("utf-8"))
        return b"".join(chunks)

    raw_zip = asyncio.run(_collect())
    with zipfile.ZipFile(io.BytesIO(raw_zip), "r") as zf:
        names = set(zf.namelist())
        assert "00-项目材料完备度自评报告.md" in names
        assert "活动/01-社区议事/01-计划书.docx" in names
        assert not any("_llm/" in n for n in names)
        report = zf.read("00-项目材料完备度自评报告.md").decode("utf-8")
        assert "驾驶舱演示项目" in report
        assert "50000" in report
        assert "01-社区议事" in report
        assert "submitted" in report


def test_template_suite_schema_endpoint(tmp_path: Path, monkeypatch):
    sdir = tmp_path / "templates" / "library" / "益嘉仁"
    sdir.mkdir(parents=True)
    d = docx.Document()
    d.add_paragraph("{{活动名称}} - {{活动编号}}")
    d.save(str(sdir / "计划书.docx"))

    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setenv("SOCIAL_WORK_ROOT", str(tmp_path))
    res = misc_routes.api_template_suite_schema("益嘉仁", _user={"id": 1, "role": "admin"})
    assert res["suite"] == "益嘉仁"
    assert res["validation_errors"] == []
    assert len(res["templates"]) == 1
    assert set(res["templates"][0]["placeholders"]) == {"{{活动名称}}", "{{活动编号}}"} or set(res["templates"][0]["placeholders"]) == {"活动名称", "活动编号"}
