"""Word/Excel 模板自愈填充引擎单元测试（Phase 4）。"""
from __future__ import annotations

from pathlib import Path

import openpyxl
from docx import Document
from docx.shared import Pt
from PIL import Image

from engine import fill


def test_multi_syntax_and_synonyms_keep_ordinary_brackets(tmp_path: Path):
    src = tmp_path / "tpl.docx"
    dst = tmp_path / "out.docx"
    doc = Document()
    doc.add_paragraph("主题：【活动主题】；人数：[服务人次]；机构：__承接机构__；备注：[内部留档]。")
    doc.save(str(src))

    res = fill.render_docx(src, dst, {
        "活动名称": "重阳茶话会",
        "参与人数": 38,
        "执行机构": "A社区社工站",
    })
    assert res["filled"] == 3
    text = Document(str(dst)).paragraphs[0].text
    assert "重阳茶话会" in text
    assert "38" in text
    assert "A社区社工站" in text
    # 非字段普通方括号原样保留
    assert "[内部留档]" in text


def test_docx_dynamic_row_expansion_preserves_style(tmp_path: Path):
    src = tmp_path / "plan.docx"
    dst = tmp_path / "plan_out.docx"
    doc = Document()
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "阶段"
    tbl.cell(0, 1).text = "内容"
    r0 = tbl.cell(1, 0).paragraphs[0].add_run("{{环节阶段_1}}")
    r0.bold = True
    r0.font.size = Pt(11)
    tbl.cell(1, 1).text = "{{环节内容_1}}"
    doc.save(str(src))

    fill.render_docx(src, dst, {
        "环节阶段": ["签到", "破冰", "讨论"],
        "环节内容": ["入场登记", "自我介绍", "议题协商"],
    })
    out_tbl = Document(str(dst)).tables[0]
    assert len(out_tbl.rows) == 4
    assert out_tbl.cell(1, 0).text == "签到"
    assert out_tbl.cell(2, 0).text == "破冰"
    assert out_tbl.cell(3, 1).text == "议题协商"
    assert out_tbl.cell(3, 0).paragraphs[0].runs[0].bold is True


def test_docx_blank_table_autofill(tmp_path: Path):
    src = tmp_path / "blank.docx"
    dst = tmp_path / "blank_out.docx"
    doc = Document()
    tbl = doc.add_table(rows=2, cols=2)
    tbl.cell(0, 0).text = "活动主题："
    tbl.cell(0, 1).text = ""
    tbl.cell(1, 0).text = "开展时间"
    tbl.cell(1, 1).text = ""
    doc.save(str(src))

    res = fill.render_docx(src, dst, {"活动名称": "安全排查", "活动时间": "2026-12-24"})
    assert res["filled"] == 2
    out_tbl = Document(str(dst)).tables[0]
    assert out_tbl.cell(0, 1).text == "安全排查"
    assert out_tbl.cell(1, 1).text == "2026-12-24"


def test_xlsx_merged_cell_dynamic_rows_and_sum_rewrite(tmp_path: Path):
    src = tmp_path / "budget.xlsx"
    dst = tmp_path / "budget_out.xlsx"
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.merge_cells("A1:B1")
    ws["A1"] = "{{活动名称}}"
    ws["A2"] = "项目"
    ws["B2"] = "金额"
    ws["A3"] = "{{明细名称_1}}"
    ws["B3"] = "{{明细金额_1}}"
    ws["A4"] = "合计"
    ws["B4"] = "=SUM(B3:B3)"
    wb.save(str(src))

    fill.render_xlsx(src, dst, {
        "活动名称": "冬至包饺子",
        "明细名称": ["食材", "餐具", "宣传单"],
        "明细金额": [200, 50, 30],
    })
    out = openpyxl.load_workbook(str(dst))
    ows = out.active
    assert ows["A1"].value == "冬至包饺子"
    assert ows["A3"].value == "食材"
    assert ows["A4"].value == "餐具"
    assert ows["A5"].value == "宣传单"
    assert ows["A6"].value == "合计"
    assert ows["B6"].value == "=SUM(B3:B5)"
    val = fill.validate_filled_file(dst)
    assert val["ok"] is True
    assert val["formula_errors"] == []


def test_exif_transpose_and_validate_and_inspect(tmp_path: Path):
    # 生成一张带 EXIF Orientation=6（旋转90度）的测试图
    img_path = tmp_path / "rot.jpg"
    im = Image.new("RGB", (40, 20), color=(255, 0, 0))
    exif = im.getexif()
    exif[274] = 6
    im.save(str(img_path), exif=exif)
    fixed = fill._maybe_exif_transpose(img_path)
    assert fixed != img_path
    with Image.open(str(fixed)) as fim:
        assert fim.size == (20, 40)
    fixed.unlink(missing_ok=True)

    # inspect_template 识别空白标签格与同义词映射
    tpl = tmp_path / "new_street.docx"
    doc = Document()
    tbl = doc.add_table(rows=1, cols=2)
    tbl.cell(0, 0).text = "经费预算："
    tbl.cell(0, 1).text = ""
    doc.save(str(tpl))
    info = fill.inspect_template(tpl)
    assert info["has_placeholders"] is False
    assert "经费预算" in info["blank_labels"]
    assert info["auto_mappings"]["经费预算"] == "预算总额"

    # validate_filled_file 能检出残留占位符
    dirty = tmp_path / "dirty.docx"
    d2 = Document()
    d2.add_paragraph("残留 {{未填字段}}")
    d2.save(str(dirty))
    rep = fill.validate_filled_file(dirty)
    assert rep["ok"] is False
    assert "{{未填字段}}" in rep["leftover_placeholders"]
