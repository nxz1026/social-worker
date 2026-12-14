"""昱辰模板套与 API 整改回归测试（T1–T7, A1–A4）。"""
from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from engine import activity, coding, fill


# ---------- A1: 动态机构前缀 & 显式活动编号不被覆盖 ----------

def test_prefix_for_project_priority():
    assert coding.prefix_for_project({"project": {"code_rules": {"prefix": "CDYC"}}}) == "CDYC"
    assert coding.prefix_for_project({}, suite="昱辰") == "CDYC"
    assert coding.prefix_for_project(
        {"parties": {"executer": {"name": "成都市昱辰社会工作服务中心"}}}
    ) == "CDYC"
    assert coding.prefix_for_project(
        {"parties": {"executer": {"name": "成都市益嘉仁社会工作服务中心"}}}
    ) == "CDYJR"
    assert coding.prefix_for_project({}) == "CDYJR"


def test_make_and_parse_cdyc_code():
    code = coding.make_code(year=2026, establish_month=8, act_month=12, act_day=14,
                            serial=1, prefix="CDYC")
    assert code == "CDYC2026008-C-1214001"
    parsed = coding.parse_code(code)
    assert parsed["prefix"] == "CDYC"
    assert parsed["year"] == 2026
    assert parsed["establish_month"] == 8
    assert parsed["act_month"] == 12
    assert parsed["act_day"] == 14
    assert parsed["serial"] == 1

    legacy = coding.parse_code("CDYC2026008-C-16110001")
    assert legacy["prefix"] == "CDYC"
    assert legacy["act_day"] is None


def test_build_data_preserves_explicit_activity_code(tmp_path):
    act_dir = tmp_path / "01-测试活动"
    act_dir.mkdir()
    (act_dir / "activity.yaml").write_text("code: CDYC2026008-C-16110001\n", encoding="utf-8")

    data = activity.build_data(
        "不存在的项目", str(act_dir),
        extra={"活动编号": "CDYC-EXPLICIT-999"},
    )
    assert data["活动编号"] == "CDYC-EXPLICIT-999"

    data_default = activity.build_data("不存在的项目", str(act_dir))
    assert data_default["活动编号"] == "CDYC2026008-C-16110001"


# ---------- A2: 昱辰安排表 10 行 & 物资 11 行展开 + unused_data_keys ----------

def test_expand_plan_rows_yuchen_plan_aliases(tmp_path):
    stages = [
        {"阶段": f"阶段{i}", "时间": f"10:{i:02d}", "内容": f"内容{i}",
         "物资": f"物资{i}", "人员": f"人员{i}", "备注": f"备注{i}"}
        for i in range(1, 9)
    ]
    mats = [
        {"类别": "活动物资", "名称": f"物品{i}", "规格": "2个", "单价": "10"}
        for i in range(1, 8)
    ]
    notes: list[str] = []
    data = activity.build_data(
        "不存在的项目", str(tmp_path),
        extra={"环节": stages, "物资": mats},
        notes=notes,
        template="01计划书",
    )
    assert not notes
    assert data["安排阶段_8"] == "阶段8"
    assert data["安排时间_8"] == "10:08"
    assert data["安排内容_8"] == "内容8"
    assert data["安排内容_9"] == ""
    assert data["物资类别_7"] == "活动物资"
    assert data["物资名称_7"] == "物品7"
    assert data["合计金额"] == "140"


def test_unused_data_keys(tmp_path):
    from docx import Document
    tpl = tmp_path / "t.docx"
    doc = Document()
    doc.add_paragraph("{{项目名称}} {{安排内容_1}}")
    doc.save(str(tpl))

    unused = fill.unused_data_keys(
        tpl, {"项目名称": "A", "环节": [], "不存在字段": "X"}
    )
    assert unused == ["不存在字段"]


# ---------- A4: 套名逻辑映射与反向归一 ----------

def test_canonical_template_name():
    from api.shared.domain import canonical_template_name
    assert canonical_template_name("01计划书") == "计划书"
    assert canonical_template_name("02活动通知") == "活动通知"
    assert canonical_template_name("08新闻稿模板") == "简报"
    assert canonical_template_name("09总结报告") == "总结报告"
    assert canonical_template_name("11决算表") == "决算表"
    assert canonical_template_name("简报") == "简报"


# ---------- T1–T7: 生产昱辰模板回归检查 ----------

_YUCHEN_DIR = Path(os.environ.get("SOCIAL_WORK_ROOT", "/srv/social-work")) / "templates" / "library" / "昱辰"


@pytest.mark.skipif(not _YUCHEN_DIR.is_dir(), reason="无本地昱辰模板库")
def test_yuchen_templates_aligned_with_yijiaren():
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    ph_re = re.compile(r"\{\{([^{}]+)\}\}")

    for docx_path in sorted(_YUCHEN_DIR.glob("*.docx")):
        with zipfile.ZipFile(docx_path) as z:
            headers = [n for n in z.namelist() if re.match(r"word/header\d+\.xml$", n)]
            for h in headers:
                root = ET.fromstring(z.read(h))
                txt = "".join(t.text or "" for t in root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")).strip()
                assert "永宁路" not in txt, f"{docx_path.name} {h} 残留永宁路"
                assert txt != "2019", f"{docx_path.name} {h} 残留 2019"

            # 编号行右对齐 + 小四 (sz=24)
            doc_root = ET.fromstring(z.read("word/document.xml"))
            for p in doc_root.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}p"):
                txt = "".join(t.text or "" for t in p.iter("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}t")).strip()
                if "编号" in txt[:10] and "{{活动编号}}" in txt:
                    pPr = p.find("w:pPr", ns)
                    jc = pPr.find("w:jc", ns).attrib.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val")
                    assert jc == "right", f"{docx_path.name} 编号行未右对齐"
                    for r in p.findall("w:r", ns):
                        rPr = r.find("w:rPr", ns)
                        if rPr is not None and rPr.find("w:sz", ns) is not None:
                            assert rPr.find("w:sz", ns).attrib.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val") == "24"

    plan_phs = set(ph_re.findall("\n".join(fill.scan_placeholders(_YUCHEN_DIR / "01计划书.docx"))))
    for req in ("活动背景内容", "活动目的内容", "活动目标内容",
                "安排阶段_1", "安排阶段_10", "安排时间_5", "安排时间_10",
                "物资类别_1", "物资类别_11", "合计金额"):
        assert req in plan_phs, f"01计划书缺少 {req}"

    brief_phs = set(ph_re.findall("\n".join(fill.scan_placeholders(_YUCHEN_DIR / "08新闻稿模板.docx"))))
    for req in ("活动编号", "项目名称", "活动名称", "活动时间_cn", "诉求描述",
                "简报导语", "达到目标", "图注_1", "图注_8", "物资图注_1", "物资图注_3"):
        assert req in brief_phs, f"08新闻稿模板缺少 {req}"

    sum_phs = set(ph_re.findall("\n".join(fill.scan_placeholders(_YUCHEN_DIR / "09总结报告.docx"))))
    for req in ("策划目标", "准备行动", "执行内容", "宣传成效", "总结行动",
                "工作员表现", "工作员反思", "跟进工作", "项目负责人", "图注_1"):
        assert req in sum_phs, f"09总结报告缺少 {req}"
