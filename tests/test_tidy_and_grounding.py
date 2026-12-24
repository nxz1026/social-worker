#!/usr/bin/env python3
"""自动整理（tidy）与冷化（grounding）的回归测试。"""
from __future__ import annotations

from pathlib import Path

from engine import checks, grounding, tidy


def _act(tmp_path: Path) -> Path:
    d = tmp_path / "01-测试活动"
    d.mkdir(parents=True)
    return d


def test_tidy_moves_misplaced_signed_photo(tmp_path):
    """签到表放错在 11- 目录里 → 建议移到根目录并改名 03-签到表.pdf。"""
    d = _act(tmp_path)
    (d / "11-活动照片资料").mkdir()
    (d / "11-活动照片资料" / "签到表.pdf").write_bytes(b"x")
    (d / "11-活动照片资料" / "a.jpg").write_bytes(b"x")

    plan = tidy.plan(d)
    acts = [a for a in plan["actions"] if a["item"] == 3]
    assert len(acts) == 1
    assert acts[0]["from"] == "11-活动照片资料/签到表.pdf"
    assert acts[0]["to"] == "03-签到表.pdf"


def test_tidy_apply_moves_file(tmp_path):
    d = _act(tmp_path)
    (d / "11-活动照片资料").mkdir()
    (d / "11-活动照片资料" / "签到表.pdf").write_bytes(b"pdf")
    plan = tidy.plan(d)
    result = tidy.apply(d, plan["actions"])
    assert result["moved"] >= 1 and not result["errors"]
    assert (d / "03-签到表.pdf").is_file()
    assert not (d / "11-活动照片资料" / "签到表.pdf").exists()


def test_tidy_skips_extra_sequence_numbers(tmp_path):
    """25- 这类补充编号已经规范，不该被改成 10-。

    2026-11-24 起「物资照片」只认照片类关键词（原来含「领取表」会误认领
    25-物资领取表 为物资照片），所以这里改成直接验证跳过逻辑本身。
    """
    d = _act(tmp_path)
    (d / "25-物资领取表-测试.docx").write_bytes(b"x")
    plan = tidy.plan(d)
    moved = [a for a in plan["actions"] if a["from"].startswith("25-")]
    assert not moved, "补充编号的文件不该被整理"


def test_tidy_does_not_split_photo_set(tmp_path):
    """成套扫描件不拆：同目录多份同类图片时整体不动。"""
    d = _act(tmp_path)
    folder = d / "04-满意度调查表资料"
    folder.mkdir()
    for i in range(3):
        (folder / f"问卷{i}.jpg").write_bytes(b"x")
    plan = tidy.plan(d)
    moved = [a for a in plan["actions"] if "问卷" in a["from"]]
    assert not moved, "成套问卷不该被单独搬走"


def test_tidy_keeps_files_in_numbered_dir(tmp_path):
    """已经在 03-签到表/ 这样的编号目录里，文件不需要再带序号。"""
    d = _act(tmp_path)
    folder = d / "03-签到表"
    folder.mkdir()
    (folder / "签到表.jpg").write_bytes(b"x")
    plan = tidy.plan(d)
    moved = [a for a in plan["actions"] if "签到表" in a["from"]]
    assert not moved, "编号目录内的文件不该被搬到根目录"


def test_tidy_leaves_canonical_alone(tmp_path):
    d = _act(tmp_path)
    (d / "03-签到表.pdf").write_bytes(b"x")
    plan = tidy.plan(d)
    assert not [a for a in plan["actions"] if a["item"] == 3]


def test_tidy_classifies_loose_images_and_reuses_existing_dirs(tmp_path):
    """根目录散落图片按语义归类并复用已有同前缀目录，签字件/补充编号保持原位。"""
    d = _act(tmp_path)
    (d / "10-物资照片资料").mkdir()
    (d / "11-活动照片资料").mkdir()
    (d / "12-发票照片").mkdir()
    (d / "13-其他佐证").mkdir()

    (d / "02-活动通知.docx").write_bytes(b"doc")
    (d / "02-活动通知-截图1.jpg").write_bytes(b"img1")
    (d / "02-活动通知-截图2.jpg").write_bytes(b"img2")
    (d / "通知图片.jpg").write_bytes(b"img3")
    (d / "发票扫描.jpg").write_bytes(b"inv")
    (d / "宣传横幅.jpg").write_bytes(b"mat")
    (d / "七彩花郡1.jpg").write_bytes(b"act1")
    (d / "6.jpg").write_bytes(b"act2")
    # 保护项：不应搬走
    (d / "03-签到表.jpg").write_bytes(b"sign")
    (d / "25-物资领取表（签字）.jpg").write_bytes(b"ext")

    # check() 对 02-活动通知 应优先命中 .docx 而非截图 .jpg
    chk_before = checks.check(d)
    notice_item = next(i for i in chk_before["items"] if i["no"] == 2)
    assert notice_item["status"] == "ok"
    assert notice_item["path"] == "02-活动通知.docx"

    plan = tidy.plan(d)
    mapping = {a["from"]: a["to"] for a in plan["actions"]}
    assert mapping["02-活动通知-截图1.jpg"] == "13-其他佐证/02-活动通知-截图1.jpg"
    assert mapping["02-活动通知-截图2.jpg"] == "13-其他佐证/02-活动通知-截图2.jpg"
    assert mapping["通知图片.jpg"] == "13-其他佐证/通知图片.jpg"
    assert mapping["发票扫描.jpg"] == "12-发票照片/发票扫描.jpg"
    assert mapping["宣传横幅.jpg"] == "10-物资照片资料/宣传横幅.jpg"
    assert mapping["七彩花郡1.jpg"] == "11-活动照片资料/七彩花郡1.jpg"
    assert mapping["6.jpg"] == "11-活动照片资料/6.jpg"
    assert "03-签到表.jpg" not in mapping
    assert "25-物资领取表（签字）.jpg" not in mapping

    res = tidy.apply(d, plan["actions"])
    assert res["moved"] == len(plan["actions"]) and not res["errors"]
    chk_after = checks.check(d)
    notice_after = next(i for i in chk_after["items"] if i["no"] == 2)
    assert notice_after["status"] == "ok"
    assert (d / "03-签到表.jpg").is_file()
    assert (d / "25-物资领取表（签字）.jpg").is_file()


def test_activity_file_listing_hides_internal_and_md_files(tmp_path, monkeypatch):
    """客户端文件列表与目录计数均隐藏 _llm / .md / _索引 / activity.yaml / _photos.json / .bak*。"""
    from api.routes import activities as act_routes
    from api.routes import assets as asset_routes

    act_dir = _act(tmp_path)
    (act_dir / "01-计划书.docx").write_bytes(b"doc")
    (act_dir / "01-计划书.md").write_text("# md", encoding="utf-8")
    (act_dir / "01-计划书.docx.bak-20261211").write_bytes(b"bak")
    (act_dir / "_01-测试活动-资料索引.md").write_text("# idx", encoding="utf-8")
    (act_dir / "_photos.json").write_text("{}", encoding="utf-8")
    (act_dir / "activity.yaml").write_text("code: TEST\n", encoding="utf-8")
    (act_dir / "_llm").mkdir()
    (act_dir / "_llm" / "plan.json").write_text("{}", encoding="utf-8")
    (act_dir / "11-活动照片资料").mkdir()
    (act_dir / "11-活动照片资料" / "a.jpg").write_bytes(b"img")
    (act_dir / "11-活动照片资料" / "a.md").write_text("# sidecar", encoding="utf-8")
    (act_dir / "11-活动照片资料" / "Thumbs.db").write_bytes(b"db")

    monkeypatch.setattr(act_routes, "activity_meta_or_404", lambda n, d, u, write=False: (act_dir, {"name": n}))
    monkeypatch.setattr(asset_routes, "activity_meta_or_404", lambda n, d, u, write=False: (act_dir, {"name": n}))
    user = {"id": 1, "username": "admin", "role": "admin", "projects": {"p": "write"}}

    detail = act_routes.api_activity_detail("p", "01-测试活动", user=user)
    assert [f["name"] for f in detail["files"]] == ["01-计划书.docx"]
    assert detail["dirs"] == [{"name": "11-活动照片资料", "count": 1}]

    root_files = asset_routes.api_activity_files("p", "01-测试活动", "", user=user)
    assert sorted(f["name"] for f in root_files) == ["01-计划书.docx", "11-活动照片资料"]

    sub_files = asset_routes.api_activity_files("p", "01-测试活动", "11-活动照片资料", user=user)
    assert [f["name"] for f in sub_files] == ["a.jpg"]
    assert asset_routes._count_files(act_dir / "11-活动照片资料") == 1


def test_tidy_root_notice_image_not_hijacked_by_item11(tmp_path):
    """无现成 13- 目录时，根目录「通知图片.jpg」仍应归入 13-其他佐证/ 而非被改成 11-活动照片.jpg。"""
    d = _act(tmp_path)
    (d / "02-活动通知.docx").write_bytes(b"doc")
    (d / "通知图片.jpg").write_bytes(b"img")
    plan = tidy.plan(d)
    mapping = {a["from"]: a["to"] for a in plan["actions"]}
    assert mapping.get("通知图片.jpg") == "13-其他佐证/通知图片.jpg"


def test_check_exposes_path(tmp_path):
    """check() 要带回命中路径，整理与排查都靠它。"""
    d = _act(tmp_path)
    (d / "06-总结报告.docx").write_bytes(b"x")
    item = next(i for i in checks.check(d)["items"] if i["no"] == 5)
    assert item["path"] == "06-总结报告.docx"


def test_grounding_reads_project_docs(tmp_path):
    """只读 方案/协议/报告，不读活动目录。"""
    proj = tmp_path / "项目"
    (proj / "方案").mkdir(parents=True)
    (proj / "活动").mkdir()
    (proj / "方案" / "申报书.md").write_text("项目背景：微网格治理", encoding="utf-8")
    (proj / "活动" / "x.md").write_text("活动材料不该进冷化", encoding="utf-8")

    docs = grounding.project_documents(proj)
    assert len(docs) == 1
    assert "微网格治理" in docs[0]["text"]
    assert "活动材料" not in docs[0]["text"]


def test_grounding_render_empty_when_no_material():
    assert grounding.render_prompt_block({"docs": [], "kb": ""}) == ""


def test_grounding_render_includes_docs():
    block = grounding.render_prompt_block(
        {"docs": [{"name": "方案/协议.md", "text": "服务对象为社区老人"}], "kb": ""})
    assert "方案/协议.md" in block
    assert "服务对象为社区老人" in block
    assert "不要编造" in block


def test_grounding_summarize():
    assert grounding.summarize([], "") == "无可用冷化材料"
    assert "1 份" in grounding.summarize([{"name": "a", "text": "x"}], "")


# ---------- 散落文件归集（2026-11-25） ----------

def test_tidy_collects_loose_files_into_dir(tmp_path):
    """根目录里 13- 开头的散文件，应归到 13-其他佐证/。

    实测问题：9 个「13-志愿者招募海报.pdf」这类文件平铺在活动根目录，
    第 13 项只认「13-」开头的**目录**，于是判 missing，
    而 tidy 只处理 ok/partial 的项，散文件永远没人管。
    """
    d = _act(tmp_path)
    for name in ("13-志愿者招募海报.pdf", "13-志愿者登记表.pdf",
                 "13-招募微信群宣传图.png"):
        (d / name).write_bytes(b"x")

    plan = tidy.plan(d)
    moves = [a for a in plan["actions"] if a["kind"] == "file_into_dir"]
    assert len(moves) == 3
    assert all(a["to"].startswith("13-其他佐证/") for a in moves)

    result = tidy.apply(d, plan["actions"])
    assert result["moved"] == 3 and not result["errors"]
    assert (d / "13-其他佐证" / "13-志愿者招募海报.pdf").is_file()
    assert not (d / "13-志愿者招募海报.pdf").exists()


def test_tidy_does_not_collect_non_dir_items(tmp_path):
    """非目录类项（如文件类）不该走散落归集。"""
    d = _act(tmp_path)
    (d / "06-总结报告.docx").write_bytes(b"x")
    plan = tidy.plan(d)
    assert not [a for a in plan["actions"] if a["kind"] == "file_into_dir"]


def test_tidy_collect_skips_when_dir_exists(tmp_path):
    """已有 13-其他佐证/ 目录时，再把散文件收进去（不重复建）。"""
    d = _act(tmp_path)
    folder = d / "13-其他佐证"
    folder.mkdir()
    (folder / "已有.pdf").write_bytes(b"x")
    (d / "13-新佐证.pdf").write_bytes(b"x")
    plan = tidy.plan(d)
    moves = [a for a in plan["actions"] if a["kind"] == "file_into_dir"]
    assert len(moves) == 1
