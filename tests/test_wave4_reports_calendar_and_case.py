"""Wave 4 增量闭环测试：阶段 Word/Excel 汇报、跨项目日历与签名 .ics 订阅、持久站内通知、
小组动态节次与考勤矩阵、个案保密隔离与 6 阶段、PPT 口径防污染。"""
from __future__ import annotations

import io
import sqlite3
from pathlib import Path

import openpyxl
import pytest
from docx import Document
from fastapi import HTTPException

from api.routes import client_ops, v7_calendar, v7_units
from engine.v7 import db as v7_db, ppt_builder, repo, series_and_case, stage_reports


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    return conn


def test_stage_reports_docx_and_xlsx_and_case_privacy(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    p = repo.create_project(conn, slug="P_RPT", name="阶段汇报测试项目", short_name="RPT", total_budget=20000.0)
    repo.replace_budget_lines(conn, p["id"], [{"category": "人员薪酬", "planned_amount": 12000.0}, {"category": "活动物资费", "planned_amount": 8000.0}])
    repo.create_unit(conn, project_id=p["id"], title="端午社区活动", unit_kind="activity", seq_no=1, initial_facts={"occurred_date": "2026-06-10", "actual_count": 30, "highlights": ["居民满意度高"]})
    repo.create_unit(conn, project_id=p["id"], title="保密个案张三", unit_kind="case", seq_no=2, case_pseudonym="案主A", case_owner_id=10, initial_facts={"occurred_date": "2026-06-12"})
    repo.create_project_expense(conn, p["id"], "6月薪酬", budget_category="人员薪酬", amount=5000.0, incurred_date="2026-06-30")

    q = stage_reports.generate_stage_report(conn, p["id"], "quarterly", date_start="2026-04-01", date_end="2026-06-30", blobs_root=broot, uploaded_by="tester")
    assert q["filename"].endswith(".docx")
    assert q["asset_id"]
    doc = Document(io.BytesIO(q["data"]))
    text = "\n".join(pa.text for pa in doc.paragraphs)
    assert "端午社区活动" in text or any("端午社区活动" in c.text for t in doc.tables for r in t.rows for c in r.cells)
    assert "5000.00" in text
    assert "保密个案张三" not in text  # 严禁泄漏保密个案标题

    pt = stage_reports.generate_stage_report(conn, p["id"], "progress_table", blobs_root=broot, save_as_deliverable=False)
    assert pt["filename"].endswith(".xlsx")
    wb = openpyxl.load_workbook(io.BytesIO(pt["data"]))
    ws = wb.active
    vals = " ".join(str(c.value or "") for row in ws.iter_rows() for c in row)
    assert "端午社区活动" in vals
    assert "保密个案张三" not in vals
    wb.close()
    conn.close()


def test_group_add_session_and_attendance_matrix():
    conn = _make_conn()
    conn.execute("INSERT INTO people (id, name) VALUES (1, '王组员'), (2, '李组员')")
    p = repo.create_project(conn, slug="P_GRP", name="小组测试")
    res = series_and_case.create_group_with_sessions(conn, project_id=p["id"], title="银龄互助", session_count=2, member_person_ids=[1, 2])
    gid = res["group"]["id"]
    s_new = series_and_case.add_group_session(conn, gid, title="银龄互助·加开节", occurred_date="2026-07-01")
    assert s_new["synced_members"] == 2

    # 标记第1节 1 出勤、2 缺席
    s1 = res["sessions"][0]["id"]
    repo.upsert_participant(conn, s1, 1, attended=True)
    repo.upsert_participant(conn, s1, 2, attended=False)

    mat = series_and_case.build_group_attendance_matrix(conn, gid)
    assert len(mat["sessions"]) == 3
    assert len(mat["matrix"]) == 2
    xlsx = series_and_case.render_group_attendance_xlsx(mat)
    assert len(xlsx) > 500
    wb = openpyxl.load_workbook(io.BytesIO(xlsx))
    assert wb.active.title == "小组考勤矩阵"
    wb.close()
    conn.close()


def test_case_confidentiality_guard():
    conn = _make_conn()
    p = repo.create_project(conn, slug="P_CASE", name="个案保密项目")
    u = repo.create_unit(conn, project_id=p["id"], title="隐私个案", unit_kind="case", case_owner_id=10, case_stage="intake")

    owner = {"id": 10, "role": "editor", "projects": {"P_CASE": "write"}}
    other_ed = {"id": 11, "role": "editor", "projects": {"P_CASE": "write"}}
    sup = {"id": 12, "role": "supervisor", "projects": {"P_CASE": "read"}}
    adm = {"id": 1, "role": "admin", "projects": {}}

    v7_units._check_case_confidentiality(conn, owner, u, p)
    v7_units._check_case_confidentiality(conn, sup, u, p)
    v7_units._check_case_confidentiality(conn, adm, u, p)
    with pytest.raises(HTTPException) as ei:
        v7_units._check_case_confidentiality(conn, other_ed, u, p)
    assert ei.value.status_code == 403
    conn.close()


def test_ppt_collector_excludes_cases_and_group_container():
    conn = _make_conn()
    p = repo.create_project(conn, slug="P_PPT", name="PPT口径测试")
    repo.create_unit(conn, project_id=p["id"], title="公开活动", unit_kind="activity", seq_no=1, initial_facts={"occurred_date": "2026-06-01", "actual_count": 20})
    repo.create_unit(conn, project_id=p["id"], title="绝密个案", unit_kind="case", seq_no=2, initial_facts={"occurred_date": "2026-06-02", "actual_count": 1})
    series_and_case.create_group_with_sessions(conn, project_id=p["id"], title="互助小组", session_count=2, initial_facts={"occurred_date": "2026-06-03", "actual_count": 8})

    mat = ppt_builder.collect_project_ppt_materials(conn, p["id"])
    titles = [u["title"] for u in mat["included"]]
    assert "公开活动" in titles
    assert "绝密个案" not in titles
    assert "互助小组" not in titles  # 父容器不得与分节重复统计
    conn.close()


def test_calendar_ics_token_and_persistent_notifications(tmp_path: Path, monkeypatch):
    from api import state as api_state
    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    tok = v7_calendar._sign_ics_token(7)
    assert v7_calendar._verify_ics_token(tok) == 7
    assert v7_calendar._verify_ics_token("7.deadbeef") is None

    # 内存模式测试非破坏性通知列表与标已读
    monkeypatch.setattr(client_ops, "_use_pg", lambda: (False, ""))
    client_ops._MEM_EVENTS.clear()
    client_ops.push_desktop_event(7, kind="review_submitted", title="待审活动", body="测试通知", route="#/units/u1")
    lst = client_ops.api_list_notifications(limit=10, unread_only=False, user={"id": 7})
    assert lst["unread_count"] == 1
    assert lst["items"][0]["title"] == "待审活动"
    client_ops.api_mark_notifications_read({"all": True}, user={"id": 7})
    lst2 = client_ops.api_list_notifications(limit=10, unread_only=False, user={"id": 7})
    assert lst2["unread_count"] == 0
    assert len(lst2["items"]) == 1  # 非破坏性：已读后仍在历史中
