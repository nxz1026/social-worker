"""engine：整段占位符插图（简报 {{图注_N}} / 监督记录 {{活动图片_N}}）。

2026-12-10 需求：归档件只有图注文字、没有图片。插图逻辑放在 fill 层：
整段就是一个占位符、且该 key 在 images 里时才插图，正文中间的占位符不动。
"""
from __future__ import annotations

import re
import sys
import zipfile
from pathlib import Path

import pytest
from docx import Document
from docx.oxml.ns import qn
from docx.shared import Cm
from PIL import Image

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from engine import caption, fill  # noqa: E402


def _photo(path: Path, size=(320, 240), color=(200, 120, 90)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _docx(tmp_path: Path, paragraphs, table_cells=None) -> Path:
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    if table_cells:
        table = doc.add_table(rows=1, cols=len(table_cells))
        for cell, text in zip(table.rows[0].cells, table_cells):
            cell.paragraphs[0].text = text
    src = tmp_path / "tpl.docx"
    doc.save(src)
    return src


def _doc_xml(path: Path) -> str:
    with zipfile.ZipFile(path) as z:
        return z.read("word/document.xml").decode("utf8")


def test_整段占位符插图并写图注(tmp_path):
    src = _docx(tmp_path, ["正文 {{活动名称}}", "{{图注_1}}"])
    img = _photo(tmp_path / "11-活动照片资料" / "a.jpg")
    dst = tmp_path / "out.docx"

    result = fill.render(src, dst, {"活动名称": "志愿服务", "图注_1": "图1 现场"},
                         images={"图注_1": img})

    xml = _doc_xml(dst)
    assert xml.count("<w:drawing>") == 1
    doc = Document(str(dst))
    assert "图1 现场" in "\n".join(p.text for p in doc.paragraphs)
    assert result["missing"] == []


def test_正文中间占位符不插图(tmp_path):
    """「{{图注_1}}」夹在句子里不是图位，只做文本替换，不能塞图。"""
    src = _docx(tmp_path, ["前面{{图注_1}}后面"])
    img = _photo(tmp_path / "a.jpg")
    dst = tmp_path / "out.docx"

    fill.render(src, dst, {"图注_1": "图1"}, images={"图注_1": img})

    assert "<w:drawing>" not in _doc_xml(dst)
    assert "前面图1后面" in _doc_xml(dst)


def test_图片缺失不报错_退化成文字(tmp_path):
    src = _docx(tmp_path, ["{{图注_1}}"])
    dst = tmp_path / "out.docx"

    fill.render(src, dst, {"图注_1": "图1"}, images={"图注_1": tmp_path / "没有.jpg"})

    xml = _doc_xml(dst)
    assert "<w:drawing>" not in xml
    assert "图1" in xml


def test_表格单元格内插图用窄宽度(tmp_path):
    """监督记录的活动图片格只有 6.8cm，12cm 的图会撑破版面。"""
    src = _docx(tmp_path, [], table_cells=["活动图片", "{{活动图片_1}}"])
    img = _photo(tmp_path / "a.jpg")
    dst = tmp_path / "out.docx"

    fill.render(src, dst, {"活动图片_1": "图1"}, images={"活动图片_1": img})

    from lxml import etree
    root = etree.fromstring(_doc_xml(dst).encode())
    ns = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
    width_cm = int(root.find(f".//{ns}extent").get("cx")) / 360000
    assert 6.0 < width_cm <= 6.6


def test_build_image_map按序号对应且不多塞(tmp_path):
    tpl = _docx(tmp_path, ["{{活动图片_1}}", "{{活动图片_2}}", "{{活动图片_3}}"])
    photos = [_photo(tmp_path / f"p{i}.jpg") for i in range(5)]

    images = caption.build_image_map(tpl, photos)

    assert list(images) == ["活动图片_1", "活动图片_2", "活动图片_3"]
    assert images["活动图片_1"] == photos[0]


def test_build_image_map区分活动照与物资照(tmp_path):
    tpl = _docx(tmp_path, ["{{图注_1}}", "{{图注_2}}", "{{物资图注_1}}"])
    acts = [_photo(tmp_path / "a1.jpg"), _photo(tmp_path / "a2.jpg")]
    mats = [_photo(tmp_path / "物资1.jpg")]

    images = caption.build_image_map(tpl, acts, mats)

    assert images["图注_1"] == acts[0]
    assert images["图注_2"] == acts[1]
    assert images["物资图注_1"] == mats[0]


def test_pick_material_photos只挑物资关键词(tmp_path):
    act = tmp_path / "act"
    _photo(act / caption.PHOTO_SUBDIR / "20261209_001.jpg")
    _photo(act / caption.PHOTO_SUBDIR / "爱心物资发放.jpg")
    _photo(act / caption.PHOTO_SUBDIR / "劳保手套.jpg")

    picked = caption.pick_material_photos(act)

    assert {p.name for p in picked} == {"爱心物资发放.jpg", "劳保手套.jpg"}


@pytest.mark.parametrize("stem", ["简报", "监督记录"])
def test_真实模板带图生成_字体字号规范(stem, tmp_path):
    """回归：插图不额外引入字体字号。

    模板本身允许：仿宋_GB2312 / 宋体 / 华文行楷（简报标题），字号 32（正文）、
    44（监督记录标题）、144（简报标题 72 磅，2026-12-22 起）。
    """
    tpl = Path("/srv/social-work/templates/library/益嘉仁") / f"{stem}.docx"
    if not tpl.is_file():
        pytest.skip(f"缺少真实模板 {tpl}")
    import re
    img = _photo(tmp_path / "a.jpg")
    data = {"图注_1": "图1 现场", "图注_2": "图2 现场",
            "活动图片_1": "图1 现场", "活动图片_2": "图2 现场"}
    images = {key: img for key in ("图注_1", "图注_2",
                                   "活动图片_1", "活动图片_2")}
    dst = tmp_path / "out.docx"

    fill.render(tpl, dst, data, images=images)

    xml = _doc_xml(dst)
    fonts = set(re.findall(r'w:eastAsia="([^"]+)"', xml)) - {"zh-CN"}
    sizes = set(re.findall(r'<w:sz w:val="(\d+)"', xml))
    assert fonts <= {"仿宋_GB2312", "宋体", "华文行楷"}, fonts
    assert sizes <= {"32", "44", "144"}, sizes
    assert xml.count("<w:drawing>") >= 1


def test_模板旁layout配置改图幅尺寸(tmp_path):
    """2026-12-11：图片尺寸由 <模板名>.layout.json 决定，用来把简报排成网格。"""
    src = _docx(tmp_path, ["{{图注_1}}"])
    (tmp_path / "tpl.layout.json").write_text(
        '{"body_w_cm": 6.0, "body_h_cm": 4.0, "cell_w_cm": 3.0, "cell_h_cm": 2.0}',
        encoding="utf8")
    img = _photo(tmp_path / "a.jpg", size=(400, 300))       # 4:3
    dst = tmp_path / "out.docx"

    fill.render(src, dst, {"图注_1": "图1"}, images={"图注_1": img})

    xml = _doc_xml(dst)
    extent = re.search(r'<wp:extent cx="(\d+)" cy="(\d+)"', xml)
    assert extent, xml[:500]
    cx, cy = int(extent.group(1)), int(extent.group(2))
    # 6cm 宽会算出 4.5cm 高，超过配置的 4cm 上限 → 按高反推宽 = 4cm × 4/3
    assert abs(cx / 360000 - 4.0 * 4 / 3) < 0.05, cx / 360000
    assert abs(cy / 360000 - 4.0) < 0.05, cy / 360000


def test_图注沿用占位符字体(tmp_path):
    """2026-12-11：插图后图片和图注都沿用模板占位符的 rPr，不能掉回默认字体。"""
    doc = Document()
    para = doc.add_paragraph()
    run = para.add_run("{{图注_1}}")
    run.font.name = "仿宋_GB2312"
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(qn("w:eastAsia"), "仿宋_GB2312")
    size = rpr.makeelement(qn("w:sz"), {qn("w:val"): "28"})
    rpr.append(size)
    src = tmp_path / "tpl.docx"
    doc.save(src)
    img = _photo(tmp_path / "a.jpg")
    dst = tmp_path / "out.docx"

    fill.render(src, dst, {"图注_1": "图1 现场"}, images={"图注_1": img})

    xml = _doc_xml(dst)
    assert xml.count('w:eastAsia="仿宋_GB2312"') == 2       # 图片 run + 图注 run
    assert xml.count('<w:sz w:val="28"') == 2
