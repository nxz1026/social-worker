"""Wave 2 核心主干闭环测试：supervisor 角色/v7 授权、软删恢复、批量操作、项目级 19 项档案、
非活动支出与财务总台账、报销单/发票明细动态扩行、dHash 降级黄灯与 audit_summary_json 缓存。"""
from __future__ import annotations

import io
import sqlite3
import zipfile
from datetime import date
from pathlib import Path

import openpyxl
import pytest
from PIL import Image, ImageDraw

from api import admin as admin_mod
from api import deps, state as api_state
from api.app import app
from api.routes import v7_common, v7_projects
from engine import invoice_report
from engine.v7 import audit_engine, blob_store, db as v7_db, exporter, ledger, pack_generator, repo


def _img_bytes(seed: int) -> bytes:
    img = Image.new("RGB", (64, 64), (240, 240, 240))
    draw = ImageDraw.Draw(img)
    for x in range(0, 64, 8):
        shade = (x * 7 + seed * 17) % 255
        draw.rectangle([x, 0, x + 6, 64], fill=(shade, (shade + 40) % 255, (shade + 90) % 255))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    return conn


def test_supervisor_role_and_v7_project_auth():
    assert admin_mod.valid_role("supervisor") == "supervisor"
    with pytest.raises(Exception):
        admin_mod.valid_role("superadmin")

    conn = _make_conn()
    p = repo.create_project(conn, slug="示范项目Alpha", name="示范项目Alpha全称", short_name="Alpha")
    assert admin_mod._canonical_project(p["id"], conn) == "示范项目Alpha"
    assert admin_mod._canonical_project("示范项目Alpha全称", conn) == "示范项目Alpha"
    assert "示范项目Alpha" in admin_mod._known_project_names(conn)

    sup = {"id": 9, "role": "supervisor", "auth_type": "session", "projects": {"示范项目Alpha": "read"}}
    assert v7_common.can_review_project(conn, sup, p) is True
    p2 = repo.create_project(conn, slug="无关项目Beta", name="无关项目Beta")
    assert v7_common.can_review_project(conn, sup, p2) is False
    conn.close()


def test_soft_delete_restore_notes_participants_and_review_comments():
    conn = _make_conn()
    conn.execute("INSERT INTO people (id, name) VALUES (1, '张测试')")
    p = repo.create_project(conn, slug="P_SD", name="软删测试")
    u = repo.create_unit(conn, project_id=p["id"], title="测试活动", seq_no=1)

    assert len(repo.list_units(conn, p["id"])) == 1
    repo.soft_delete_unit(conn, u["id"])
    assert len(repo.list_units(conn, p["id"])) == 0
    assert len(repo.list_units(conn, p["id"], include_deleted=True)) == 1
    repo.restore_unit(conn, u["id"])
    assert len(repo.list_units(conn, p["id"])) == 1

    note = repo.add_unit_note(conn, u["id"], "现场反馈良好", author="worker")
    assert len(repo.list_unit_notes(conn, u["id"])) == 1
    assert repo.delete_unit_note(conn, u["id"], note["id"]) is True
    assert len(repo.list_unit_notes(conn, u["id"])) == 0

    repo.upsert_participant(conn, u["id"], 1, role="participant", attended=True)
    assert len(repo.list_participants(conn, u["id"])) == 1
    assert repo.delete_unit_participant(conn, u["id"], 1) is True
    assert len(repo.list_participants(conn, u["id"])) == 0

    c1 = repo.add_review_comment(conn, u["id"], "请补充签到表", author_name="sup", action="reject")
    c2 = repo.add_review_comment(conn, u["id"], "已补充通过", author_name="sup", action="approve")
    comments = repo.list_review_comments(conn, u["id"])
    assert len(comments) == 2
    assert {c["id"] for c in comments} == {c1["id"], c2["id"]}
    conn.close()


def test_project_expenses_included_in_ledger_and_status_updates():
    conn = _make_conn()
    p = repo.create_project(conn, slug="P_FIN", name="财务测试", total_budget=10000.0)
    repo.replace_budget_lines(
        conn,
        p["id"],
        [
            {"category": "人员薪酬", "planned_amount": 6000.0},
            {"category": "活动物资费", "planned_amount": 4000.0},
        ],
    )
    u = repo.create_unit(conn, project_id=p["id"], title="活动一", seq_no=1)
    uexp = repo.add_unit_expense(conn, u["id"], "牛奶", budget_category="活动物资费", amount=500.0)
    pexp = repo.create_project_expense(
        conn, p["id"], "1月社工薪酬", budget_category="人员薪酬", amount=3500.0, incurred_date="2026-01-31"
    )

    led = ledger.project_ledger(conn, p["id"], today=date(2026, 2, 1))
    assert led["total_spent"] == 4000.0
    cats = {b["category"]: b["spent_amount"] for b in led["budget_lines"]}
    assert cats["人员薪酬"] == 3500.0
    assert cats["活动物资费"] == 500.0

    upd_p = repo.update_project_expense(conn, p["id"], pexp["id"], {"reimbursement_status": "paid"})
    assert upd_p["reimbursement_status"] == "paid"
    upd_u = repo.update_unit_expense_status(conn, p["id"], uexp["id"], "submitted")
    assert upd_u["reimbursement_status"] == "submitted"
    assert repo.delete_project_expense(conn, p["id"], pexp["id"]) is True
    assert repo.list_project_expenses(conn, p["id"]) == []
    conn.close()


def test_invoice_detail_and_reimbursement_dynamic_rows(tmp_path: Path):
    inv_tpl = Path("/srv/social-work/templates/library/益嘉仁/发票明细表.xlsx")
    reimb_tpl = Path("/srv/social-work/templates/library/益嘉仁/报销单.xlsx")
    if not (inv_tpl.is_file() and reimb_tpl.is_file()):
        pytest.skip("production templates missing")

    # 25 rows in invoice_report must NOT be truncated at 20
    items = [
        {"date": f"2026-05-{(i % 28) + 1:02d}", "invoice_no": f"INV{i:03d}", "merchant": "商店", "item": f"品{i}", "amount": 10.0}
        for i in range(1, 26)
    ]
    out_inv = tmp_path / "inv_25.xlsx"
    invoice_report.render_detail(items, out_inv, template=inv_tpl)
    wb = openpyxl.load_workbook(str(out_inv), data_only=False)
    ws = wb.active
    assert ws.cell(26, 3).value == "INV025"
    assert ws.cell(27, 1).value == "合计"
    assert ws.cell(27, 6).value == "=SUM(F2:F26)"
    wb.close()

    # 9 rows in reimbursement must expand dynamically beyond 6 slots
    exps = [{"budget_category": "活动物资费", "item_name": f"物品{i}", "amount": 100.0, "invoice_no": f"F{i}"} for i in range(1, 10)]
    out_reimb = tmp_path / "reimb_9.xlsx"
    pack_generator._render_reimbursement_xlsx(
        reimb_tpl,
        out_reimb,
        dept_name="测试项目部",
        fill_date="2026-05-20",
        expenses=exps,
        total_amount=900.0,
        rmb_upper="玖佰元整",
    )
    wb2 = openpyxl.load_workbook(str(out_reimb), data_only=False)
    ws2 = wb2.active
    assert ws2.cell(14, 2).value == "物品9"
    assert ws2.cell(15, 3).value == "=SUM(C6:C14)"
    assert ws2.cell(16, 3).value == "玖佰元整"
    wb2.close()


def test_audit_downgrades_similar_photo_and_caches_summary(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    p = repo.create_project(conn, slug="P_AUD", name="审计降级测试", short_name="AUD")
    u1 = repo.create_unit(conn, project_id=p["id"], title="第一场", seq_no=1)
    u2 = repo.create_unit(conn, project_id=p["id"], title="第二场", seq_no=2)

    img1 = _img_bytes(1)
    # 构造仅轻微调亮/裁剪、sha256 不同但感知哈希接近的图
    with Image.open(io.BytesIO(img1)) as im:
        im2 = im.point(lambda v: min(255, v + 3))
        b2 = io.BytesIO()
        im2.save(b2, format="JPEG", quality=85)
        img2 = b2.getvalue()

    blob_store.put_blob(conn, img1, orig_filename="scene1.jpg", project_id=p["id"], unit_id=u1["id"], media_kind="photo", blobs_root=broot)
    blob_store.put_blob(conn, img2, orig_filename="scene2.jpg", project_id=p["id"], unit_id=u2["id"], media_kind="photo", blobs_root=broot)

    rep = audit_engine.run_unit_audit(conn, u2["id"], blobs_root=broot)
    assert rep["red_lights"] == []
    assert any(a["rule_code"].startswith("SIMILAR_PHOTO_CROSS_UNIT:") for a in rep["amber_lights"])
    sim_warn = next(a for a in rep["amber_lights"] if a["rule_code"].startswith("SIMILAR_PHOTO_CROSS_UNIT:"))
    assert "AUD / 第一场" in sim_warn["detail"]
    assert "dismiss" in sim_warn["actions"]

    # 验证 audit_summary_json 已持久化缓存
    u2_fresh = repo.get_unit(conn, u2["id"])
    cached = repo.parse_unit_audit_summary(u2_fresh)
    assert cached["red_count"] == 0
    assert cached["amber_count"] == rep["summary"]["amber_count"]
    conn.close()


def test_stage_filtered_export_pack_zip(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    p = repo.create_project(conn, slug="P_EXP", name="阶段导出测试")
    u1 = repo.create_unit(conn, project_id=p["id"], title="一月活动", seq_no=1, initial_facts={"occurred_date": "2026-01-15"})
    u2 = repo.create_unit(conn, project_id=p["id"], title="七月活动", seq_no=2, initial_facts={"occurred_date": "2026-07-15"})
    a1 = blob_store.put_blob(conn, b"hello", orig_filename="01.txt", project_id=p["id"], unit_id=u1["id"], blobs_root=broot)
    a2 = blob_store.put_blob(conn, b"world", orig_filename="02.txt", project_id=p["id"], unit_id=u2["id"], blobs_root=broot)
    repo.upsert_deliverable(conn, project_id=p["id"], deliverable_key="brief", unit_id=u1["id"], current_asset_id=a1["id"])
    repo.upsert_deliverable(conn, project_id=p["id"], deliverable_key="brief", unit_id=u2["id"], current_asset_id=a2["id"])

    buf = io.BytesIO()
    exporter.export_project_zip(conn, p["id"], buf, blobs_root=broot, date_start="2026-01-01", date_end="2026-06-30")
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf:
        names = "\n".join(zf.namelist())
        assert "一月活动" in names
        assert "七月活动" not in names
    conn.close()
