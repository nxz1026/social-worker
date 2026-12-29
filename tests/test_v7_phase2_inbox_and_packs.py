"""v7 Phase 2 单元测试：本地 OCR、统一收件箱、三脉冲同源生成、WPS 锁与回滚、小组与个案引擎。"""
from __future__ import annotations

import sqlite3
from io import BytesIO
from pathlib import Path

import openpyxl
from docx import Document
from PIL import Image, ImageDraw

from engine.v7 import blob_store, db as v7_db, inbox_pipeline, local_ocr, pack_generator, repo, series_and_case


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    v7_db.init_sqlite_v7(conn)
    return conn


def _make_jpg(color: tuple[int, int, int] = (40, 120, 200)) -> bytes:
    img = Image.new("RGB", (200, 150), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([20, 20, 180, 130], outline=(255, 255, 255), width=4)
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_docx_tpl(path: Path, lines: list[str]) -> Path:
    doc = Document()
    for line in lines:
        doc.add_paragraph(line)
    doc.save(str(path))
    return path


def _docx_all_text(data: bytes) -> str:
    doc = Document(BytesIO(data))
    parts = [p.text for p in doc.paragraphs]
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                parts.append(cell.text)
    return "\n".join(parts)


def _make_invoice_detail_tpl(path: Path) -> Path:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["序号", "开票日期", "发票号码", "商户", "项目内容", "金额", "备注"])
    wb.save(str(path))
    wb.close()
    return path


def test_local_ocr_graceful_on_empty_and_corrupt():
    assert local_ocr.recognize_image_bytes(b"") == ""
    assert local_ocr.recognize_image_bytes(b"not-an-image") == ""


def test_unified_inbox_multimodal_routing_and_apply(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    proj = repo.create_project(conn, slug="A社区保障资金项目", name="A社区保障资金项目", suite_id="益嘉仁")
    unit = repo.create_unit(
        conn,
        project_id=proj["id"],
        title="端午香囊手工",
        seq_no=1,
        initial_facts={"plan_payload": {"物资": [{"类别": "活动物资费", "名称": "纯牛奶", "规格": "5提", "单价": 50}]}},
    )

    # 1. 音频转写 -> 自动脱敏手机并提取实到人数与亮点
    aud_item = inbox_pipeline.ingest_inbox_item(
        conn,
        project_id=proj["id"],
        unit_id=unit["id"],
        data=b"FAKEAUDIO",
        orig_filename="field.m4a",
        auto_apply=True,
        blobs_root=broot,
        asr_fn=lambda _b, **_kw: {"text": "今天实到 29 位居民，志愿者 4 人，联系电话 13800001234。李阿姨反馈香囊活动很解压。"},
    )
    assert aud_item["detected_kind"] == "voice_note"
    assert aud_item["status"] == "applied"
    assert "138****1234" in aud_item["raw_text"]
    assert "13800001234" not in aud_item["raw_text"]
    facts = repo.get_unit_facts(conn, unit["id"])
    assert facts["actual_count"] == 29
    assert facts["volunteer_count"] == 4
    assert any("解压" in h for h in facts["highlights"])

    # 2. 照片经本地 OCR 命中计划拟购物资 -> 分流为 photo_material 并写 matched_items
    mat_item = inbox_pipeline.ingest_inbox_item(
        conn,
        project_id=proj["id"],
        unit_id=unit["id"],
        data=_make_jpg((10, 140, 80)),
        orig_filename="IMG_001.jpg",
        auto_apply=True,
        blobs_root=broot,
        ocr_fn=lambda _b: "伊利纯牛奶 整箱",
    )
    assert mat_item["detected_kind"] == "photo_material"
    mat_asset = blob_store.get_asset(conn, mat_item["asset_id"])
    assert mat_asset["extracted_meta"]["collection_key"] == "photos_material"
    assert "纯牛奶" in mat_asset["extracted_meta"]["matched_items"]

    # 3. 签字扫描件 -> 提议绑定 signed_asset_id
    sig_item = inbox_pipeline.ingest_inbox_item(
        conn,
        project_id=proj["id"],
        unit_id=unit["id"],
        data=_make_jpg((200, 200, 200)),
        orig_filename="scan_02.jpg",
        auto_apply=False,
        blobs_root=broot,
        ocr_fn=lambda _b: "活动签到表 序号 姓名",
    )
    assert sig_item["detected_kind"] == "signed_scan"
    assert sig_item["status"] == "pending"
    assert sig_item["proposed_action"]["bind_signed"]["deliverable_key"] == "signin"
    inbox_pipeline.resolve_inbox_item(conn, sig_item["id"], decision="apply")
    dlv_sig = repo.get_deliverable(conn, proj["id"], "signin", unit_id=unit["id"])
    assert dlv_sig["signed_asset_id"] == sig_item["asset_id"]

    # 4. 电子发票 PDF（规范文件名）-> 提取金额/票号/品名并标记非耗材
    inv_item = inbox_pipeline.ingest_inbox_item(
        conn,
        project_id=proj["id"],
        unit_id=unit["id"],
        data=b"%PDF-1.4 mock",
        orig_filename="2026-06-02_电子发票_250元_某超市_纯牛奶_26512000005052287088.pdf",
        auto_apply=True,
        blobs_root=broot,
    )
    assert inv_item["detected_kind"] == "invoice"
    exps = repo.list_unit_expenses(conn, unit["id"])
    assert len(exps) == 1
    assert exps[0]["item_name"] == "纯牛奶"
    assert exps[0]["amount"] == 250.0
    assert exps[0]["is_consumable"] is False


def test_three_pulse_packs_no_plan_leak_and_wps_lock_rollback(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    tpl_dir = tmp_path / "tpls"
    tpl_dir.mkdir()

    tpl_files = {
        "计划书.docx": _make_docx_tpl(tpl_dir / "plan.docx", ["项目：{{项目名称}}", "计划：{{活动背景内容}}", "拟购：{{物资名称_1}}"]),
        "活动通知.docx": _make_docx_tpl(tpl_dir / "notice.docx", ["通知：{{活动名称}}", "时间：{{活动时间}}", "地点：{{活动地点}}"]),
        "签到表.docx": _make_docx_tpl(tpl_dir / "signin.docx", ["{{活动名称}} 签到表", "编号：{{项目编号}}"]),
        "服务对象满意度调查表.docx": _make_docx_tpl(tpl_dir / "sat.docx", ["{{活动名称}} 满意度表", "日期：{{年月日}}"]),
        "简报.docx": _make_docx_tpl(tpl_dir / "brief.docx", ["{{活动名称}} 简报", "人数：{{实际人数}}", "导语：{{简报导语}}", "物资：{{已确认物资}}"]),
        "监督记录.docx": _make_docx_tpl(tpl_dir / "sup.docx", ["监督：{{活动名称}}", "实到：{{实际人数}}", "内容：{{活动内容}}"]),
        "总结报告.docx": _make_docx_tpl(tpl_dir / "sum.docx", ["总结：{{活动名称}}", "实到：{{实际人数}}", "结论：{{执行内容}}"]),
        "决算表.docx": _make_docx_tpl(tpl_dir / "settle.docx", ["决算：{{决算金额}}", "大写：{{人民币大写}}", "品名：{{支出名称_1}}"]),
    }
    inv_det_tpl = _make_invoice_detail_tpl(tpl_dir / "发票明细表.xlsx")
    resolver = lambda _suite, name: tpl_files.get(name)

    proj = repo.create_project(conn, slug="A社区", name="A社区保障资金项目", suite_id="益嘉仁")
    unit = repo.create_unit(
        conn,
        project_id=proj["id"],
        title="端午剪纸",
        seq_no=1,
        code="CDXXA2026001-C-0602001",
        initial_facts={
            "occurred_date": "2026-06-02",
            "location": "社区活动室",
            "actual_count": 31,
            "plan_payload": {"物资": [{"类别": "活动物资费", "名称": "进口新鲜水果", "规格": "5箱", "单价": 100}]},
        },
    )

    captured_llm_facts: dict[str, dict] = {}

    def fake_llm(task, facts, context_block=""):
        captured_llm_facts[task] = dict(facts)
        if task == "plan":
            return {"活动背景内容": "居民需要文化交流。"}
        if task == "brief":
            return {"简报导语": f"现场共有{facts.get('实际人数')}位居民参与剪纸。"}
        if task == "supervision":
            return {"活动内容": f"实到{facts.get('实际人数')}人，流程合规。"}
        if task == "summary":
            return {"执行内容": f"本次活动实到{facts.get('实际人数')}人。"}
        return {}

    # 1. 脉冲 1：备料包（允许使用计划拟购物资）
    pre = pack_generator.generate_pre_pack(
        conn, unit["id"], template_resolver=resolver, llm_fn=fake_llm, de_ai=False, blobs_root=broot
    )
    assert len(pre["generated"]) == 4
    plan_dlv = repo.get_deliverable(conn, proj["id"], "plan", unit_id=unit["id"])
    plan_text = _docx_all_text(blob_store.read_blob(blob_store.get_asset(conn, plan_dlv["current_asset_id"])["blob_rel_path"], blobs_root=broot))
    assert "进口新鲜水果" in plan_text

    # 2. 脉冲 2：交差包（此时无决算/发票，严禁将计划物资“进口新鲜水果”泄露进简报！）
    post = pack_generator.generate_post_pack(
        conn, unit["id"], template_resolver=resolver, llm_fn=fake_llm, de_ai=False, blobs_root=broot
    )
    assert post["used_plan_materials"] is False
    assert len(post["generated"]) == 3
    assert "物资名称_1" not in captured_llm_facts["brief"]

    brief_dlv = repo.get_deliverable(conn, proj["id"], "brief", unit_id=unit["id"])
    brief_text = _docx_all_text(blob_store.read_blob(blob_store.get_asset(conn, brief_dlv["current_asset_id"])["blob_rel_path"], blobs_root=broot))
    sup_dlv = repo.get_deliverable(conn, proj["id"], "supervision", unit_id=unit["id"])
    sup_text = _docx_all_text(blob_store.read_blob(blob_store.get_asset(conn, sup_dlv["current_asset_id"])["blob_rel_path"], blobs_root=broot))
    sum_dlv = repo.get_deliverable(conn, proj["id"], "summary", unit_id=unit["id"])
    sum_text = _docx_all_text(blob_store.read_blob(blob_store.get_asset(conn, sum_dlv["current_asset_id"])["blob_rel_path"], blobs_root=broot))
    assert "31" in brief_text and "31" in sup_text and "31" in sum_text
    assert "进口新鲜水果" not in brief_text

    # 3. WPS 精修保护锁：模拟桌面端回传修改简报
    wps_asset = blob_store.put_blob(conn, b"PK\x03\x04 wps-edited", orig_filename="07-简报.docx", project_id=proj["id"], unit_id=unit["id"], blobs_root=broot)
    repo.upsert_deliverable(
        conn, project_id=proj["id"], unit_id=unit["id"], deliverable_key="brief", current_asset_id=wps_asset["id"], source="wps_edited"
    )
    post2 = pack_generator.generate_post_pack(
        conn, unit["id"], template_resolver=resolver, llm_fn=fake_llm, de_ai=False, blobs_root=broot
    )
    assert "brief" in post2["skipped_wps_edited"]
    assert repo.get_deliverable(conn, proj["id"], "brief", unit_id=unit["id"])["current_asset_id"] == wps_asset["id"]

    # 强制覆盖后再回滚
    post3 = pack_generator.generate_post_pack(
        conn, unit["id"], force_overwrite_keys={"brief"}, template_resolver=resolver, llm_fn=fake_llm, de_ai=False, blobs_root=broot
    )
    assert "brief" not in post3["skipped_wps_edited"]
    assert repo.get_deliverable(conn, proj["id"], "brief", unit_id=unit["id"])["current_asset_id"] != wps_asset["id"]
    rolled, rb_meta = pack_generator.rollback_deliverable(conn, proj["id"], "brief", unit_id=unit["id"])
    assert rolled["current_asset_id"] == wps_asset["id"]
    assert rb_meta["deliverable_key"] == "brief"

    # 4. 脉冲 3：后置报账包
    repo.add_unit_expense(conn, unit["id"], "剪纸工具", amount=320.5, unit_price=320.5, merchant="文具店", invoice_no="26512000000000000001", invoice_date="2026-06-15")
    fin = pack_generator.generate_finance_pack(
        conn, unit["id"], template_resolver=resolver, invoice_detail_template=inv_det_tpl, blobs_root=broot
    )
    assert fin["total_amount"] == 320.5
    assert repo.get_unit_facts(conn, unit["id"])["settled_amount"] == 320.5
    assert {g["deliverable_key"] for g in fin["generated"]} == {"settlement", "invoice_detail"}


def test_group_series_and_case_anonymization(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    conn.execute("INSERT INTO people (id, name) VALUES (1, '张三')")
    conn.execute("INSERT INTO people (id, name) VALUES (2, '李四')")
    conn.execute("INSERT INTO people (id, name) VALUES (3, '王真实')")
    conn.execute("CREATE TABLE person_notes (id INTEGER PRIMARY KEY, person_id INTEGER, noted_at TEXT, content TEXT)")
    conn.execute("INSERT INTO person_notes VALUES (1, 3, '2026-05-10', '入户走访王真实，电话 13900008888，身份证 510101199001011234。')")
    conn.commit()

    proj = repo.create_project(conn, slug="A社区", name="A社区保障资金项目")

    # 5 节小组创建与名单级联
    created = series_and_case.create_group_with_sessions(
        conn, project_id=proj["id"], title="银龄支持小组", session_count=5, member_person_ids=[1, 2]
    )
    grp = created["group"]
    sessions = created["sessions"]
    assert len(sessions) == 5
    for s in sessions:
        assert [p["person_id"] for p in repo.list_participants(conn, s["id"])] == [1, 2]

    # 第 1 节记录请假 + 速记；新增组员 3 同步补录不覆盖请假状态
    repo.upsert_participant(conn, sessions[0]["id"], 2, role="group_member", attended=False)
    repo.add_unit_note(conn, sessions[0]["id"], "第1节破冰大家略显拘谨")
    repo.upsert_participant(conn, grp["id"], 3, role="group_member", attended=True)
    added = series_and_case.sync_group_roster_to_sessions(conn, grp["id"])
    assert added == 5
    s1_parts = {p["person_id"]: p["attended"] for p in repo.list_participants(conn, sessions[0]["id"])}
    assert s1_parts == {1: True, 2: False, 3: True}

    # 第 3 节和父容器都能读到前序上下文
    ctx_s3 = series_and_case.build_series_context_block(conn, sessions[2]["id"])
    assert "第1节" in ctx_s3 and "略显拘谨" in ctx_s3
    ctx_grp = series_and_case.build_series_context_block(conn, grp["id"])
    assert "平均出席率" in ctx_grp

    # 个案全量匿名化套表
    tpl = _make_docx_tpl(tmp_path / "case.docx", ["案主：{{案主化名}}", "记录：{{跟进记录}}"])
    case_unit = repo.create_unit(
        conn,
        project_id=proj["id"],
        title="王真实高龄独居个案",
        unit_kind="case",
        case_person_id=3,
        case_pseudonym="王阿姨（化名）",
    )
    res = series_and_case.generate_case_deliverables(
        conn, case_unit["id"], keys=["case_records"], template_resolver=lambda _s, _t: tpl, blobs_root=broot
    )
    assert len(res["rendered"]) == 1
    out_text = _docx_all_text(
        blob_store.read_blob(
            blob_store.get_asset(conn, res["rendered"][0]["asset_id"])["blob_rel_path"], blobs_root=broot
        )
    )
    assert "王阿姨（化名）" in out_text
    assert "王真实" not in out_text
    assert "13900008888" not in out_text
    assert "510101199001011234" not in out_text


def test_compress_image_exif_transpose():
    from io import BytesIO
    from PIL import Image

    img = Image.new("RGB", (120, 60), color=(47, 125, 109))
    exif = img.getexif()
    exif[274] = 6  # 90° clockwise rotation flag (portrait photo shot on phone)
    buf = BytesIO()
    img.save(buf, format="JPEG", exif=exif.tobytes())
    raw = buf.getvalue()

    out_bytes, w, h = inbox_pipeline._compress_image(raw)
    assert (w, h) == (60, 120)
    with Image.open(BytesIO(out_bytes)) as transposed:
        assert transposed.size == (60, 120)
        assert transposed.getexif().get(274, 1) in (1, None)
