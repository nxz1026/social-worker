"""v7 Phase 1 数据底座单元测试：SQLite/PG 迁移、Blob 资产池、suite v2、Repo、Exporter 与无损迁移器。"""
from __future__ import annotations

import sqlite3
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
import yaml
from PIL import Image, ImageDraw

from engine import suites
from engine.v7 import blob_store, db as v7_db, exporter, repo


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    v7_db.init_sqlite_v7(conn)
    return conn


def _make_image_bytes(pattern: str = "a", size: tuple[int, int] = (240, 180), quality: int = 92) -> bytes:
    img = Image.new("RGB", size, (240, 240, 240))
    draw = ImageDraw.Draw(img)
    if pattern == "a":
        draw.rectangle([10, 10, 110, 160], fill=(20, 90, 200))
        draw.ellipse([130, 30, 220, 140], fill=(230, 120, 40))
        draw.line([0, 0, 240, 180], fill=(10, 10, 10), width=6)
    elif pattern == "b":
        # 与 pattern a 视觉结构完全不同
        draw.rectangle([0, 0, 240, 80], fill=(10, 20, 30))
        draw.rectangle([0, 80, 120, 180], fill=(240, 240, 240))
        draw.rectangle([120, 80, 240, 180], fill=(220, 30, 50))
        draw.line([240, 0, 0, 180], fill=(255, 255, 0), width=8)
    else:
        draw.polygon([(20, 160), (120, 20), (220, 160)], fill=(30, 150, 90))
    buf = BytesIO()
    img.save(buf, format="JPEG", quality=quality)
    return buf.getvalue()


def test_sqlite_schema_and_deliverable_null_uniqueness():
    conn = _make_conn()
    tables = {
        r[0]
        for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    expected = {
        "v7_projects",
        "v7_project_aliases",
        "v7_project_budget_lines",
        "v7_project_indicators",
        "v7_service_units",
        "v7_unit_facts",
        "v7_assets",
        "v7_unit_notes",
        "v7_unit_expenses",
        "v7_unit_photo_slots",
        "v7_deliverables",
        "v7_inbox_items",
        "v7_audit_dismissals",
        "v7_unit_participants",
    }
    assert expected.issubset(tables)

    proj = repo.create_project(conn, slug="A社区保障资金项目", name="A社区保障资金项目")
    # 项目级（unit_id=None）重复插入同一 deliverable_key 必须触发唯一索引
    conn.execute(
        "INSERT INTO v7_deliverables (id, project_id, unit_id, deliverable_key) VALUES (?, ?, NULL, ?)",
        ("dlv_1", proj["id"], "proj_agreement"),
    )
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO v7_deliverables (id, project_id, unit_id, deliverable_key) VALUES (?, ?, NULL, ?)",
            ("dlv_2", proj["id"], "proj_agreement"),
        )


def test_blob_store_dedup_dhash_and_duplicate_invoices(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    p = repo.create_project(conn, slug="测试项目", name="测试项目")
    u1 = repo.create_unit(conn, project_id=p["id"], title="活动一", seq_no=1)
    u2 = repo.create_unit(conn, project_id=p["id"], title="活动二", seq_no=2)

    img_a = _make_image_bytes("a", (240, 180), quality=92)
    # 轻微重编码 + 缩放：模拟微信压缩转发的同一张照片
    img_a_scaled = BytesIO()
    with Image.open(BytesIO(img_a)) as im:
        im.resize((120, 90), Image.Resampling.LANCZOS).save(img_a_scaled, format="JPEG", quality=60)
    img_a_copy = img_a_scaled.getvalue()
    img_b = _make_image_bytes("b", (240, 180), quality=90)

    a1 = blob_store.put_blob(conn, img_a, orig_filename="a1.jpg", project_id=p["id"], unit_id=u1["id"], blobs_root=broot)
    a1_dup = blob_store.put_blob(conn, img_a, orig_filename="a1_again.jpg", project_id=p["id"], unit_id=u1["id"], blobs_root=broot)
    a2_sim = blob_store.put_blob(conn, img_a_copy, orig_filename="a2_wx.jpg", project_id=p["id"], unit_id=u2["id"], blobs_root=broot)
    a2_diff = blob_store.put_blob(conn, img_b, orig_filename="b.jpg", project_id=p["id"], unit_id=u2["id"], blobs_root=broot)

    # 内容寻址去重：物理文件完全一致且只存 1 份
    assert a1["sha256"] == a1_dup["sha256"]
    assert a1["blob_rel_path"] == a1_dup["blob_rel_path"]
    assert blob_store.read_blob(a1["blob_rel_path"], blobs_root=broot) == img_a
    physical_files = [x for x in broot.rglob("*") if x.is_file()]
    assert len(physical_files) == 3  # img_a / img_a_copy / img_b

    # dHash 相似图检出 & 不同图不误报
    assert blob_store.hamming_distance(a1["phash"], a2_sim["phash"]) <= 4
    assert blob_store.hamming_distance(a1["phash"], a2_diff["phash"]) > 4
    dups = blob_store.find_duplicate_photos(
        conn, a1["phash"], sha256=a1["sha256"], exclude_unit_id=u1["id"], max_hamming=4
    )
    dup_ids = [d["id"] for d in dups]
    assert a2_sim["id"] in dup_ids
    assert a2_diff["id"] not in dup_ids

    # 路径穿越防护
    with pytest.raises(ValueError):
        blob_store.blob_abs_path("../../etc/passwd", blobs_root=broot)

    # 跨活动发票号查重
    blob_store.put_blob(
        conn,
        b"%PDF-1.4 inv",
        orig_filename="inv1.pdf",
        project_id=p["id"],
        unit_id=u1["id"],
        invoice_no="26512000005052287086",
        blobs_root=broot,
    )
    inv_u2 = blob_store.put_blob(
        conn,
        b"%PDF-1.4 inv2",
        orig_filename="inv2.pdf",
        project_id=p["id"],
        unit_id=u2["id"],
        invoice_no="26512000005052287086",
        blobs_root=broot,
    )
    inv_hits = blob_store.find_duplicate_invoices(conn, "26512000005052287086", exclude_unit_id=u1["id"])
    assert [h["id"] for h in inv_hits] == [inv_u2["id"]]


def test_suite_v2_validation_and_polymorphic_profiles():
    all_suites = suites.load_all_suites()
    assert len(all_suites) >= 3
    for name, cfg in all_suites.items():
        assert cfg.get("version") == 2, f"{name} 未升级至 version: 2"
        assert suites.validate_suite_config(cfg) == []

        wl = suites.suite_consumable_whitelist(name)
        assert "打印" in wl and "胶带" in wl

        proj_dlvs = suites.suite_project_deliverables(name)
        assert len(proj_dlvs) == 19

        act_prof = suites.suite_unit_profile(name, "activity")
        assert len(act_prof["deliverables"]) == 15
        cat_spec = next((d for d in act_prof["deliverables"] if d["key"] == "catalog"), None)
        assert cat_spec is not None and cat_spec.get("export_pattern") == "活动目录.docx"
        assert set(act_prof["packs"].keys()) == {"pre_pack", "post_pack", "finance_pack"}

        grp_prof = suites.suite_unit_profile(name, "group")
        assert [d["key"] for d in grp_prof["deliverables"]] == [
            "plan", "settlement", "reimbursement", "invoices", "summary"
        ]

        sess_prof = suites.suite_unit_profile(name, "group_session")
        assert [d["key"] for d in sess_prof["deliverables"]] == ["signin", "photos_activity", "brief"]

        case_prof = suites.suite_unit_profile(name, "case")
        assert [d["key"] for d in case_prof["deliverables"]] == [
            "case_intake", "case_plan", "case_records", "case_closing"
        ]

    # 非法 v2 结构报错
    errs = suites.validate_suite_config({
        "version": 9,
        "reimburse_consumable_whitelist": [""],
        "project_deliverables": [{"name": "缺key"}],
        "unit_profiles": {
            "bogus_kind": {"deliverables": [{"key": "x", "kind": "invalid_kind"}]}
        },
    })
    assert len(errs) >= 4


def test_repo_aliases_facts_rev_and_deliverable_history(tmp_path: Path):
    conn = _make_conn()
    broot = tmp_path / "blobs"
    proj = repo.create_project(conn, slug="旧项目名", name="旧项目法定全称", short_name="旧简称")
    pid = proj["id"]

    # 改名不断主键，旧名入别名表仍可解析与鉴权匹配
    updated = repo.update_project(conn, pid, {"slug": "新项目名", "name": "新项目法定全称"})
    assert updated["id"] == pid
    assert repo.get_project(conn, "旧项目名")["id"] == pid
    assert repo.get_project(conn, "旧项目法定全称")["id"] == pid
    assert repo.get_project(conn, "新项目名")["id"] == pid
    assert [p["id"] for p in repo.list_projects(conn, allowed_projects=["旧项目名"])] == [pid]
    assert repo.list_projects(conn, allowed_projects=["无关项目"]) == []

    # 预算与指标
    bgt = repo.replace_budget_lines(conn, pid, [{"category": "活动物资费", "planned_amount": 5000}])
    assert len(bgt) == 1 and bgt[0]["planned_amount"] == 5000.0
    inds = repo.replace_indicators(conn, pid, [{"name": "老年小组", "unit_kind": "group", "target_units": 2, "target_sessions": 5}])
    assert len(inds) == 1 and inds[0]["unit_kind"] == "group"

    # 活动改标题/序号不断主键
    u = repo.create_unit(conn, project_id=pid, title="端午手工", seq_no=3, indicator_id=inds[0]["id"])
    u2 = repo.update_unit(conn, u["id"], {"title": "端午艾草手工", "seq_no": 5})
    assert u2["id"] == u["id"] and u2["seq_no"] == 5 and u2["title"] == "端午艾草手工"

    # facts_rev 仅实质变化时递增
    f0 = repo.get_unit_facts(conn, u["id"])
    assert f0["facts_rev"] == 1
    r_noop = repo.update_unit_facts(conn, u["id"], {"actual_count": None, "location": ""})
    assert r_noop["changed"] is False and r_noop["facts"]["facts_rev"] == 1

    r_chg = repo.update_unit_facts(conn, u["id"], {"actual_count": 32, "location": "党群室"}, updated_by="alice")
    assert r_chg["changed"] is True and r_chg["facts"]["facts_rev"] == 2
    assert r_chg["facts"]["actual_count"] == 32

    r_same = repo.update_unit_facts(conn, u["id"], {"actual_count": "32"})
    assert r_same["changed"] is False and r_same["facts"]["facts_rev"] == 2

    # 交付物 history_asset_ids 仅保留最近 5 条（真实 v7_assets 外键）
    aids = []
    for i in range(7):
        a = blob_store.put_blob(
            conn,
            f"brief-content-v{i}".encode("utf-8"),
            orig_filename=f"brief_v{i}.docx",
            project_id=pid,
            unit_id=u["id"],
            blobs_root=broot,
        )
        aids.append(a["id"])
        repo.upsert_deliverable(
            conn,
            project_id=pid,
            unit_id=u["id"],
            deliverable_key="brief",
            current_asset_id=a["id"],
            source="generated",
            based_on_facts_rev=i + 1,
        )
    dlv = repo.get_deliverable(conn, pid, "brief", unit_id=u["id"])
    assert dlv["current_asset_id"] == aids[6]
    assert dlv["history_asset_ids"] == [aids[5], aids[4], aids[3], aids[2], aids[1]]
