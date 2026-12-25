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
from scripts import migrate_v6_to_v7 as migrator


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
        assert len(act_prof["deliverables"]) == 14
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


def test_migrate_v6_to_v7_idempotent_and_export_zip(tmp_path: Path):
    # 构造完整模拟 v6 根目录
    root = tmp_path / "sw_root"
    pdir = root / "projects" / "A社区保障资金项目"
    (pdir / "协议").mkdir(parents=True)
    (pdir / "方案").mkdir(parents=True)
    (pdir / "报告").mkdir(parents=True)
    adir = pdir / "活动" / "01-端午剪纸-第一期"
    (adir / "11-活动照片资料").mkdir(parents=True)
    (adir / "12-发票").mkdir(parents=True)

    (pdir / "A社区保障资金项目.yaml").write_text(
        yaml.safe_dump(
            {
                "project": {
                    "name": "A社区保障资金项目（全称）",
                    "short": "A社区",
                    "period": "2026-01-01 至 2026-12-31",
                    "budget": 50000,
                    "suite": "益嘉仁",
                },
                "staff": {"leader": {"name": "张负责人"}, "sw1": {"name": "李社工"}},
                "indicators": [{"name": "社区文娱活动", "count": 4, "people": 120, "budget": 4000}],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (pdir / "协议" / "服务协议.pdf").write_bytes(b"%PDF-1.4 agreement")
    (pdir / "方案" / "项目方案书.docx").write_bytes(b"PK\x03\x04 plan")
    (pdir / "报告" / "中期评估报告.pdf").write_bytes(b"%PDF-1.4 eval")

    (adir / "activity.yaml").write_text(
        yaml.safe_dump(
            {
                "code": "CDXXA2026001-C-0601001",
                "活动时间": "2026-06-01 14:00-16:00",
                "活动地点": "社区活动室",
                "实际人数": 28,
                "workflow": {"stage": "approved", "comment": "核验通过", "updated_by": "admin"},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (adir / "_notes").mkdir(parents=True)
    (adir / "_notes" / "field_notes.yaml").write_text(
        yaml.safe_dump(
            {
                "notes": [
                    {
                        "id": "n1",
                        "text": "实到 28 位居民，张阿姨反馈活动很解压",
                        "source": "feishu_voice",
                        "author": "李社工",
                        "ts": "2026-06-01T15:30:00+08:00",
                    }
                ]
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    (adir / "01-计划书.docx").write_bytes(b"PK\x03\x04 act-plan")
    (adir / "07-简报.docx").write_bytes(b"PK\x03\x04 act-brief")
    (adir / "03-签到表.jpg").write_bytes(_make_image_bytes("c"))
    (adir / "11-活动照片资料" / "20260601_001.jpg").write_bytes(_make_image_bytes("a"))
    (adir / "12-发票" / "2026-06-01_电子发票_180元_文具店_剪纸材料_26512000005052287086.pdf").write_bytes(b"%PDF-1.4 inv")
    # 干扰临时文件必须被跳过
    (adir / "~$07-简报.docx").write_bytes(b"lock")
    (adir / "scores.json").write_text("{}", encoding="utf-8")

    # 1. dry-run 不建 blobs 目录
    broot = tmp_path / "blobs"
    dry = migrator.migrate_v6_to_v7(root, blobs_root=broot, dry_run=True)
    assert dry["projects"] == 1 and dry["units"] == 1
    assert dry["project_deliverables"] == 3
    assert dry["unit_deliverables"] == 3  # plan + brief + signin(signed)
    assert not broot.exists()

    # 2. 正式迁移 + 人员关联表
    conn = _make_conn()
    conn.execute("INSERT INTO people (id, name) VALUES (101, '王阿姨')")
    conn.execute(
        """
        CREATE TABLE person_activities (
            person_id INTEGER, project TEXT, activity_dir TEXT, role TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO person_activities VALUES (101, 'A社区保障资金项目', '01-端午剪纸-第一期', 'participant')"
    )
    conn.commit()

    res1 = migrator.migrate_v6_to_v7(root, conn=conn, blobs_root=broot, dry_run=False, enrich_docx_facts=False)
    assert res1["projects"] == 1 and res1["units"] == 1
    assert res1["participants_synced"] == 1

    # 二次运行完全幂等，不产生重复数据
    migrator.migrate_v6_to_v7(root, conn=conn, blobs_root=broot, dry_run=False, enrich_docx_facts=False)
    assert conn.execute("SELECT COUNT(*) FROM v7_projects").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM v7_service_units").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM v7_unit_notes").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM v7_unit_expenses").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM v7_unit_participants").fetchone()[0] == 1
    assert conn.execute("SELECT COUNT(*) FROM v7_assets").fetchone()[0] == 8  # 3 proj + 5 act

    # 验证事实已固化
    proj = repo.get_project(conn, "A社区保障资金项目")
    unit = repo.get_unit_by_legacy(conn, proj["id"], "01-端午剪纸-第一期")
    facts = repo.get_unit_facts(conn, unit["id"])
    assert facts["occurred_date"] == "2026-06-01"
    assert facts["actual_count"] == 28
    assert unit["workflow_stage"] == "approved"

    # 3. export_project_zip 实时物化标准目录树
    zip_path = tmp_path / "export.zip"
    exp = exporter.export_project_zip(conn, proj["id"], zip_path, blobs_root=broot)
    assert exp["unit_count"] == 1
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
        report = zf.read("00-项目材料完备度自评报告.md").decode("utf-8")
    assert "00-项目材料完备度自评报告.md" in names
    assert "协议/服务协议.pdf" in names
    assert "方案/项目方案书.docx" in names
    assert "报告/中期评估报告.pdf" in names
    assert "活动/01-端午剪纸-第一期/01-活动计划书.docx" in names
    assert "活动/01-端午剪纸-第一期/07-简报.docx" in names
    assert "活动/01-端午剪纸-第一期/03-签到表-签字件.jpg" in names
    assert "活动/01-端午剪纸-第一期/11-活动照片资料/20260601_001.jpg" in names
    assert any(n.startswith("活动/01-端午剪纸-第一期/12-发票/") for n in names)
    assert "3/19 项已归档" in report

    # 4. materialize_unit_dir 落盘测试
    out_dir = tmp_path / "mat_unit"
    written = exporter.materialize_unit_dir(conn, unit["id"], out_dir, blobs_root=broot)
    assert len(written) == 5
    assert (out_dir / "07-简报.docx").is_file()


def test_migrate_parses_dict_period_and_infers_suite_from_code_prefix(tmp_path: Path):
    import datetime

    pdir = tmp_path / "projects" / "B社区激励项目"
    pdir.mkdir(parents=True)
    (pdir / "B社区激励项目.yaml").write_text(
        yaml.safe_dump(
            {
                "project": {
                    "name": "B社区激励项目",
                    "short": "B激励",
                    "period": {
                        "start": datetime.date(2026, 10, 1),
                        "end": datetime.date(2027, 5, 31),
                    },
                    "code_rules": {"prefix": "CDYC"},
                },
                "budget": {"total": 30000},
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    warns: list[str] = []
    meta = migrator._parse_project_meta(pdir, warns)
    assert meta["suite_id"] == "昱辰"
    assert meta["code_prefix"] == "CDYC"
    assert meta["period_start"] == "2026-10-01"
    assert meta["period_end"] == "2027-05-31"
    assert meta["total_budget"] == 30000.0
    assert warns == []
