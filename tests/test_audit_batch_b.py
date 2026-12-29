"""Batch B regressions: indicator diff, ignored photo dedup, inbox idempotency, case WPS lock, copilot imports, suites & ppt_jobs."""
from __future__ import annotations

import os
import sqlite3
from pathlib import Path

import pytest

os.environ.setdefault("SOCIALWORK_DB_DSN", "postgresql://localhost/test")

from engine import suites
from engine.copilot import tools as copilot_tools
from engine.v7 import audit_engine, blob_store, db as v7_db, inbox_pipeline, ppt_jobs, repo, series_and_case


def _sqlite_v7_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys = ON")
    v7_db.init_sqlite_v7(conn)
    return conn


def test_replace_indicators_preserves_unit_links():
    conn = _sqlite_v7_conn()
    proj = repo.create_project(conn, name="示范项目B1", slug="demo-b1")
    inds = repo.replace_indicators(conn, proj["id"], [{"id": "ind_keep", "name": "指标A", "target_units": 2}])
    assert inds[0]["id"] == "ind_keep"
    u = repo.create_unit(conn, project_id=proj["id"], title="活动一", indicator_id="ind_keep")
    assert u["indicator_id"] == "ind_keep"

    # 更新名称并新增指标，保留 ind_keep，不能清空 unit.indicator_id
    repo.replace_indicators(
        conn,
        proj["id"],
        [
            {"id": "ind_keep", "name": "指标A-修订", "target_units": 3},
            {"id": "ind_new", "name": "指标B", "target_units": 1},
        ],
    )
    u2 = repo.get_unit(conn, u["id"])
    assert u2 is not None and u2["indicator_id"] == "ind_keep"


def test_ignored_unbound_photo_does_not_trigger_cross_unit_duplicate(tmp_path):
    conn = _sqlite_v7_conn()
    proj = repo.create_project(conn, name="示范项目B2", slug="demo-b2")
    u1 = repo.create_unit(conn, project_id=proj["id"], title="活动一")
    a1 = blob_store.put_blob(
        conn, b"same-image-bytes", orig_filename="scene.jpg",
        project_id=proj["id"], unit_id=u1["id"], media_kind="photo", blobs_root=tmp_path,
    )
    # 模拟已忽略解绑的废片（unit_id = NULL）
    a2 = blob_store.put_blob(
        conn, b"same-image-bytes", orig_filename="waste.jpg",
        project_id=proj["id"], unit_id=None, media_kind="photo", blobs_root=tmp_path,
    )
    assert a2["unit_id"] is None
    assert blob_store.find_duplicate_photos(conn, "", sha256=a1["sha256"], exclude_unit_id=u1["id"]) == []
    lights = audit_engine._check_duplicate_photos(conn, u1["id"], [a1], None)
    assert lights == []


def test_resolve_inbox_item_is_idempotent_no_double_expense():
    conn = _sqlite_v7_conn()
    proj = repo.create_project(conn, name="示范项目B3", slug="demo-b3")
    u = repo.create_unit(conn, project_id=proj["id"], title="活动一")
    item = inbox_pipeline._create_inbox_row(
        conn,
        project_id=proj["id"],
        unit_id=u["id"],
        asset_id=None,
        raw_text="购纸杯 50 元",
        detected_kind="invoice",
        confidence=0.9,
        proposed_action={
            "expense_row": {"item_name": "纸杯", "quantity": 2, "unit_price": 0, "amount": 50},
            "note": {"content": "现场补充速记"},
        },
        created_by="tester",
    )
    r1 = inbox_pipeline.resolve_inbox_item(conn, item["id"], decision="apply", resolved_by="tester")
    assert r1["status"] == "applied"
    r2 = inbox_pipeline.resolve_inbox_item(conn, item["id"], decision="apply", resolved_by="tester")
    assert r2["status"] == "applied"
    exps = repo.list_unit_expenses(conn, u["id"])
    assert len(exps) == 1
    assert exps[0]["unit_price"] == 0.0
    assert len(repo.list_unit_notes(conn, u["id"])) == 1


def test_generate_case_deliverables_respects_wps_edited(tmp_path):
    from docx import Document

    conn = _sqlite_v7_conn()
    proj = repo.create_project(conn, name="示范项目B4", slug="demo-b4", suite_id="益嘉仁")
    u = repo.create_unit(conn, project_id=proj["id"], title="个案一", unit_kind="case", case_pseudonym="小A")
    tpl = tmp_path / "tpl.docx"
    d = Document()
    d.add_paragraph("案主：{{案主化名}}")
    d.save(str(tpl))

    # 获取当前模板套首个非 asset_collection 的 case deliverable key
    prof = suites.suite_unit_profile("益嘉仁", unit_kind="case")
    dkeys = [s["key"] for s in (prof.get("deliverables") or []) if s.get("kind") != "asset_collection"]
    assert dkeys
    first_key = dkeys[0]

    a_lock = blob_store.put_blob(
        conn, b"manual", orig_filename="manual.docx",
        project_id=proj["id"], unit_id=u["id"], media_kind="docx", blobs_root=tmp_path,
    )
    repo.upsert_deliverable(
        conn, project_id=proj["id"], unit_id=u["id"],
        deliverable_key=first_key, current_asset_id=a_lock["id"], source="wps_edited",
    )
    res = series_and_case.generate_case_deliverables(
        conn, u["id"], keys=[first_key],
        template_resolver=lambda _s, _t: tpl, blobs_root=tmp_path,
    )
    assert first_key in res["skipped_wps_edited"]
    assert res["rendered"] == []
    cur = repo.list_deliverables(conn, proj["id"], unit_id=u["id"])[0]
    assert cur["current_asset_id"] == a_lock["id"]


def test_copilot_tools_imports_and_ppt_job_id_validation(monkeypatch):
    # Confirm search_kb imports kb_search cleanly without ImportError
    import api.routes.kb as kb_mod
    monkeypatch.setattr(kb_mod, "kb_search", lambda q, limit, user: {"items": [{"title": q}]})
    tb = copilot_tools.CopilotToolbox(conn=None, user={"id": 1, "role": "admin"}, session={})
    out = tb._tool_search_kb({"query": "政策", "limit": 3})
    assert out["ok"] is True and out["items"][0]["title"] == "政策"

    # Invalid empty/traversal job_id rejected cleanly
    assert ppt_jobs.get_ppt_job("../../") is None
    assert ppt_jobs.get_ppt_job_file("") is None


def test_suites_default_library_dir_single_definition():
    # Regression: bottom-of-file duplicate must not shadow multi-path _default_library_dir
    src = Path(suites.__file__).read_text(encoding="utf-8")
    assert src.count("def _default_library_dir(") == 1
