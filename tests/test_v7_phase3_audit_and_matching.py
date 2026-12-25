"""v7 Phase 3 单元测试：红黄灯体检引擎、后置报销物资黄灯+指纹忽略、九宫格闭卷匹配与项目活账本。"""
from __future__ import annotations

import sqlite3
from datetime import date
from io import BytesIO
from pathlib import Path

import openpyxl
from docx import Document
from PIL import Image, ImageDraw

from engine.v7 import audit_engine, blob_store, contact_sheet_matcher, db as v7_db, ledger, repo


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    v7_db.init_sqlite_v7(conn)
    return conn


def _docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _reimburse_xlsx_bytes(total: float, upper: str) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["合计金额", total])
    ws.append(["人民币大写", upper])
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _make_img(pattern: str = "a") -> bytes:
    im = Image.new("RGB", (200, 150), (235, 235, 235))
    draw = ImageDraw.Draw(im)
    if pattern == "a":
        draw.rectangle([10, 10, 100, 140], fill=(20, 80, 210))
        draw.line([0, 0, 200, 150], fill=(0, 0, 0), width=5)
    elif pattern == "b":
        draw.rectangle([0, 0, 200, 75], fill=(200, 40, 40))
        draw.ellipse([120, 80, 190, 140], fill=(30, 160, 70))
    else:
        draw.polygon([(10, 140), (100, 10), (190, 140)], fill=(120, 50, 180))
    buf = BytesIO()
    im.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def test_audit_red_lights_block_submit(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    proj = repo.create_project(
        conn,
        slug="A社区",
        name="A社区保障资金项目",
        period_start="2026-01-01",
        period_end="2026-12-31",
    )
    u1 = repo.create_unit(
        conn,
        project_id=proj["id"],
        title="活动一",
        seq_no=1,
        initial_facts={"occurred_date": "2027-02-01", "settled_amount": 300.0},
    )
    u2 = repo.create_unit(conn, project_id=proj["id"], title="活动二", seq_no=2)

    # 1. 三表不平 + 大写错误
    repo.add_unit_expense(conn, u1["id"], "纯牛奶", amount=250.0, invoice_no="26512000000000000099")
    reimb_ast = blob_store.put_blob(
        conn,
        _reimburse_xlsx_bytes(250.0, "叁佰元整"),
        orig_filename="21-报销单.xlsx",
        project_id=proj["id"],
        unit_id=u1["id"],
        blobs_root=broot,
    )
    repo.upsert_deliverable(conn, project_id=proj["id"], unit_id=u1["id"], deliverable_key="reimbursement", current_asset_id=reimb_ast["id"])

    # 2. 跨活动重复发票号
    blob_store.put_blob(conn, b"%PDF-1.4 x", orig_filename="inv1.pdf", project_id=proj["id"], unit_id=u1["id"], invoice_no="26512000000000000099", blobs_root=broot)
    blob_store.put_blob(conn, b"%PDF-1.4 y", orig_filename="inv2.pdf", project_id=proj["id"], unit_id=u2["id"], invoice_no="26512000000000000099", blobs_root=broot)

    # 3. 跨活动相似照片
    img_a = _make_img("a")
    blob_store.put_blob(conn, img_a, orig_filename="p1.jpg", project_id=proj["id"], unit_id=u1["id"], blobs_root=broot)
    blob_store.put_blob(conn, img_a, orig_filename="p2.jpg", project_id=proj["id"], unit_id=u2["id"], blobs_root=broot)

    rep = audit_engine.run_unit_audit(conn, u1["id"], blobs_root=broot)
    assert rep["can_submit_review"] is False
    codes = [r["rule_code"] for r in rep["red_lights"]]
    assert "FINANCE_THREE_TABLE_MISMATCH" in codes
    assert "DUPLICATE_INVOICE_NO:26512000000000000099" in codes
    assert any(c.startswith("DUPLICATE_PHOTO_CROSS_UNIT:") for c in codes)
    assert "DATE_OUT_OF_CONTRACT" in codes


def test_audit_amber_expense_in_brief_consumables_and_fingerprint_dismiss(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    proj = repo.create_project(
        conn,
        slug="A社区",
        name="A社区保障资金项目",
        suite_id="益嘉仁",
        period_start="2026-01-01",
        period_end="2026-12-31",
    )
    u = repo.create_unit(
        conn,
        project_id=proj["id"],
        title="重阳慰问活动",
        seq_no=1,
        initial_facts={"occurred_date": "2026-10-10", "actual_count": 20, "questionnaire_count": 28},
    )
    # 简报里只有横幅、实到 20 人，没有提到纯牛奶，也没提打印耗材
    brief_v1 = blob_store.put_blob(
        conn,
        _docx_bytes(["重阳慰问活动简报", "2026年10月10日", "现场悬挂主题横幅，实到20人参与。"]),
        orig_filename="07-简报.docx",
        project_id=proj["id"],
        unit_id=u["id"],
        blobs_root=broot,
    )
    repo.upsert_deliverable(
        conn,
        project_id=proj["id"],
        unit_id=u["id"],
        deliverable_key="brief",
        current_asset_id=brief_v1["id"],
        based_on_facts_rev=1,
        facts_snapshot={"occurred_date": "2026-10-10", "location": "", "actual_count": 20, "expected_count": None, "questionnaire_count": 28, "settled_amount": None},
    )
    # 更新事实卡人数为 25 -> 触发 facts_rev 过期黄灯
    repo.update_unit_facts(conn, u["id"], {"actual_count": 25})

    # 添加：1 条非耗材已出现(横幅)、1 条非耗材未出现(纯牛奶)、1 条免检耗材(打印复印费)、1 条晚于活动 >30 天发票
    repo.add_unit_expense(conn, u["id"], "宣传横幅", amount=80.0, invoice_date="2026-10-12")
    e_milk = repo.add_unit_expense(conn, u["id"], "纯牛奶", amount=240.0, invoice_date="2026-11-25")
    repo.add_unit_expense(conn, u["id"], "打印复印费", amount=30.0, invoice_date="2026-10-12")

    rep = audit_engine.run_unit_audit(conn, u["id"], blobs_root=broot)
    # 关键：全为黄灯，绝对不阻断提交！
    assert rep["red_lights"] == []
    assert rep["can_submit_review"] is True
    amber_codes = {a["rule_code"] for a in rep["amber_lights"]}
    assert "EXPENSE_MISSING_IN_BRIEF:纯牛奶" in amber_codes
    assert "EXPENSE_MISSING_IN_BRIEF:宣传横幅" not in amber_codes
    assert "EXPENSE_MISSING_IN_BRIEF:打印复印费" not in amber_codes
    assert "HEADCOUNT_MISMATCH" in amber_codes
    assert "DATE_SEQUENCE_WARN" in amber_codes
    assert "DELIVERABLE_OUT_OF_SYNC:brief" in amber_codes

    # 忽略纯牛奶黄灯 -> 进入 dismissed
    milk_warn = next(a for a in rep["amber_lights"] if a["rule_code"] == "EXPENSE_MISSING_IN_BRIEF:纯牛奶")
    assert set(milk_warn["actions"]) == {"dismiss", "match_photos", "open_wps"}
    audit_engine.dismiss_audit_warning(
        conn, u["id"], milk_warn["rule_code"], fingerprint=milk_warn["fingerprint"], reason="已发放在现场照片中", dismissed_by="admin"
    )
    rep2 = audit_engine.run_unit_audit(conn, u["id"], blobs_root=broot)
    assert "EXPENSE_MISSING_IN_BRIEF:纯牛奶" not in {a["rule_code"] for a in rep2["amber_lights"]}
    assert "EXPENSE_MISSING_IN_BRIEF:纯牛奶" in {d["rule_code"] for d in rep2["dismissed"]}

    # 金额变更 -> 指纹失效，黄灯自动重新亮起
    conn.execute("UPDATE v7_unit_expenses SET amount = 300.0 WHERE id = ?", (e_milk["id"],))
    conn.commit()
    rep3 = audit_engine.run_unit_audit(conn, u["id"], blobs_root=broot)
    assert "EXPENSE_MISSING_IN_BRIEF:纯牛奶" in {a["rule_code"] for a in rep3["amber_lights"]}


def test_contact_sheet_closed_set_matcher_and_fallback(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    proj = repo.create_project(conn, slug="A社区", name="A社区保障资金项目")
    u = repo.create_unit(conn, project_id=proj["id"], title="社区茶话会", seq_no=1)
    p1 = blob_store.put_blob(conn, _make_img("a"), orig_filename="img1.jpg", project_id=proj["id"], unit_id=u["id"], ocr_text="纯牛奶 整提", blobs_root=broot)
    p2 = blob_store.put_blob(conn, _make_img("b"), orig_filename="img2.jpg", project_id=proj["id"], unit_id=u["id"], ocr_text="活动合影", blobs_root=broot)

    # 1. 验证拼图生成正常（JPEG 合法）
    sheet = contact_sheet_matcher.build_numbered_contact_sheet([(1, _make_img("a")), (2, _make_img("b"))])
    assert len(sheet) > 500
    with Image.open(BytesIO(sheet)) as sim:
        assert max(sim.size) <= 1280

    # 2. 注入模拟 VLM（故意塞入越界编号 99 和幻觉品名“茅台”，验证严格闭卷过滤）
    res = contact_sheet_matcher.match_expenses_on_contact_sheet(
        conn,
        u["id"],
        ["纯牛奶", "水果果盘"],
        blobs_root=broot,
        vlm_fn=lambda _b, _items: {"matches": {"纯牛奶": [1, 99], "水果果盘": [], "茅台": [2]}, "missing": ["水果果盘"]},
        apply_tags=True,
    )
    assert res["used_fallback"] is False
    assert res["matches"] == {"纯牛奶": [p1["id"]], "水果果盘": []}
    assert res["missing"] == ["水果果盘"]
    assert "纯牛奶" in blob_store.get_asset(conn, p1["id"])["extracted_meta"]["matched_items"]
    assert "茅台" not in blob_store.get_asset(conn, p2["id"])["extracted_meta"].get("matched_items", [])

    # 3. 视觉调用异常 -> 自动降级本地 ocr_text 关键词匹配
    def _boom(_b, _i):
        raise RuntimeError("no vision")

    res_fb = contact_sheet_matcher.match_expenses_on_contact_sheet(
        conn, u["id"], ["纯牛奶", "水果果盘"], blobs_root=broot, vlm_fn=_boom, apply_tags=False
    )
    assert res_fb["used_fallback"] is True
    assert res_fb["matches"]["纯牛奶"] == [p1["id"]]
    assert res_fb["missing"] == ["水果果盘"]


def test_project_live_ledger():
    conn = _make_conn()
    proj = repo.create_project(
        conn, slug="A社区", name="A社区保障资金项目", total_budget=1000.0, period_end="2026-12-31"
    )
    repo.replace_budget_lines(
        conn,
        proj["id"],
        [
            {"category": "活动物资费", "planned_amount": 600.0},
            {"category": "广告宣传费", "planned_amount": 400.0},
        ],
    )
    inds = repo.replace_indicators(
        conn,
        proj["id"],
        [{"name": "社区活动", "unit_kind": "activity", "target_units": 4, "target_people": 100}],
    )
    u1 = repo.create_unit(
        conn, project_id=proj["id"], title="活动一", indicator_id=inds[0]["id"], workflow_stage="approved", initial_facts={"actual_count": 30}
    )
    u2 = repo.create_unit(
        conn, project_id=proj["id"], title="活动二", indicator_id=inds[0]["id"], workflow_stage="draft", initial_facts={"actual_count": 25}
    )
    repo.add_unit_expense(conn, u1["id"], "牛奶", budget_category="活动物资费", amount=450.0)
    repo.add_unit_expense(conn, u2["id"], "横幅", budget_category="广告宣传费", amount=200.0)

    rep = ledger.project_ledger(conn, proj["id"], today=date(2026, 12, 20))
    assert rep["total_budget"] == 1000.0
    assert rep["total_spent"] == 650.0
    assert rep["total_remaining"] == 350.0
    assert rep["budget_execution_rate"] == 65.0
    assert rep["days_until_end"] == 11
    assert any("11 天" in w for w in rep["warnings"])
    ind = rep["indicators"][0]
    assert ind["created_units"] == 2 and ind["approved_units"] == 1
    assert ind["actual_people"] == 55 and ind["people_rate"] == 55.0


def test_form_scans_skip_dhash_but_keep_exact_sha256_and_scene_dhash(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    proj = repo.create_project(conn, slug="A社区", name="A社区保障资金项目")
    u1 = repo.create_unit(conn, project_id=proj["id"], title="活动甲", seq_no=1)
    u2 = repo.create_unit(conn, project_id=proj["id"], title="活动乙", seq_no=2)

    # 同一张基础图案做轻微字节差异，确保 dHash 汉明距离 = 0 但 sha256 不同
    base_a = _make_img("a")
    buf_a2 = BytesIO()
    with Image.open(BytesIO(base_a)) as im:
        im.save(buf_a2, format="JPEG", quality=82)
    base_a2 = buf_a2.getvalue()
    buf_a3 = BytesIO()
    with Image.open(BytesIO(base_a)) as im:
        im.save(buf_a3, format="JPEG", quality=75)
    base_a3 = buf_a3.getvalue()
    assert len({base_a, base_a2, base_a3}) == 3

    # 1. 表单/扫描件（含 legacy_rel='04-满意度调查表资料/...'）跨活动 dHash 相同但 sha256 不同 -> 不误报红灯
    blob_store.put_blob(conn, base_a, orig_filename="04-满意度调查表-01.png", project_id=proj["id"], unit_id=u1["id"], blobs_root=broot)
    blob_store.put_blob(conn, base_a2, orig_filename="03-签到表.jpg", project_id=proj["id"], unit_id=u1["id"], blobs_root=broot)
    blob_store.put_blob(conn, base_a2, orig_filename="物资领取表.jpg", project_id=proj["id"], unit_id=u1["id"], blobs_root=broot)
    blob_store.put_blob(
        conn, base_a3, orig_filename="20261208_010.jpg", project_id=proj["id"], unit_id=u2["id"],
        extracted_meta={"legacy_rel": "04-满意度调查表资料/20261208_010.jpg", "collection_key": "photos_activity"},
        blobs_root=broot,
    )
    rep_forms = audit_engine.run_unit_audit(conn, u1["id"], blobs_root=broot)
    dup_reds_forms = [r for r in rep_forms["red_lights"] if r["rule_code"].startswith("DUPLICATE_PHOTO_CROSS_UNIT:")]
    assert dup_reds_forms == []

    # 2. 完全相同字节（sha256 一致）的表单文件跨活动重复 -> 仍报红灯
    exact_form = _make_img("b")
    blob_store.put_blob(conn, exact_form, orig_filename="03-签到表-原件.jpg", project_id=proj["id"], unit_id=u1["id"], blobs_root=broot)
    blob_store.put_blob(conn, exact_form, orig_filename="03-签到表-重复.jpg", project_id=proj["id"], unit_id=u2["id"], blobs_root=broot)
    rep_exact = audit_engine.run_unit_audit(conn, u1["id"], blobs_root=broot)
    dup_reds_exact = [r for r in rep_exact["red_lights"] if r["rule_code"].startswith("DUPLICATE_PHOTO_CROSS_UNIT:")]
    assert len(dup_reds_exact) == 1
    assert "sha256" in dup_reds_exact[0]["detail"]

    # 3. 真实活动现场照片跨活动 dHash 相似 -> 仍报红灯
    scene_a = _make_img("c")
    buf_s2 = BytesIO()
    with Image.open(BytesIO(scene_a)) as im:
        im.save(buf_s2, format="JPEG", quality=82)
    scene_a2 = buf_s2.getvalue()
    blob_store.put_blob(conn, scene_a, orig_filename="活动现场-01.jpg", project_id=proj["id"], unit_id=u1["id"], blobs_root=broot)
    blob_store.put_blob(conn, scene_a2, orig_filename="活动现场-02.jpg", project_id=proj["id"], unit_id=u2["id"], blobs_root=broot)
    rep_scene = audit_engine.run_unit_audit(conn, u1["id"], blobs_root=broot)
    dup_reds_scene = [r for r in rep_scene["red_lights"] if r["rule_code"].startswith("DUPLICATE_PHOTO_CROSS_UNIT:")]
    assert any("活动现场-01.jpg" in r["detail"] for r in dup_reds_scene)
