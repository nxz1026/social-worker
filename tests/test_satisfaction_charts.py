"""scripts/satisfaction.py 的图表与占位图替换（05 汇总表图卡）。

覆盖三件事：
1. 三张图都能用 Pillow 现画出非空 PNG，尺寸 = 毫米尺寸换算；
2. 分数为 None 时维度图仍出图（画空条、写「—」），不编数；
3. 占位图替换认得出表格单元格里的内联图，换图后 r:embed 变、extent 不变。
"""
from __future__ import annotations

import io
import sys
from pathlib import Path

import pytest
from docx import Document
from docx.shared import Cm, Pt
from PIL import Image

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from scripts import satisfaction  # noqa: E402

# 图卡默认尺寸从模块常量取：模板改版时只改一处，测试跟着走，不写死 54.5×15.1
W_MM, H_MM = satisfaction.CHART_W_MM, satisfaction.CHART_H_MM

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
R_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"

# 6 份：1 个 70 分、2 个 85 分、3 个 95 分——五档里只有三档有数，
# 正好检查 0 份的档位也画出来
SCORES = [70, 85, 85, 95, 95, 95]


def _stats() -> dict:
    return satisfaction.summarize(
        [{"file": f"p{index}.jpg", "score": score}
         for index, score in enumerate(SCORES)])


def _open_png(stream: io.BytesIO) -> Image.Image:
    """PNG 字节流 → PIL 图；顺手断言是 PNG（别拿 JPEG 冒充）。"""
    assert stream.getvalue()[:8] == b"\x89PNG\r\n\x1a\n"
    image = Image.open(io.BytesIO(stream.getvalue()))
    image.load()
    return image


def _pixels(image: Image.Image) -> list[int]:
    """灰度像素列表；Pillow 14 要弃用 getdata，统一走 tobytes。"""
    return list(image.convert("L").tobytes())


def _expected_px(mm: float) -> int:
    """按模块自己的换算口径算成品像素（_px() 的 3.7795 px/mm，96dpi 基准）。

    注意：PNG 里写的 dpi 标称 200，但像素尺寸是 3.7795px/mm；Word 按
    cx/cy 显示，标称 dpi 只影响「原始尺寸」提示，不影响版面。
    """
    return satisfaction._px(mm)


# --------------------------------------------------------------------------
# 三张图
# --------------------------------------------------------------------------

@pytest.mark.parametrize("builder, width_mm, height_mm", [
    (lambda stats: satisfaction._chart_score_bands(stats["分数段"]), W_MM, H_MM),
    (lambda stats: satisfaction._chart_grade_bars(stats["定级"]), W_MM, H_MM),
    (lambda stats: satisfaction._chart_dimensions(stats["平均分"]), W_MM, H_MM),
])
def test_charts_render_png(builder, width_mm, height_mm):
    """三张图都能出非空 PNG，尺寸等于默认毫米尺寸换算的像素。"""
    image = _open_png(builder(_stats()))

    assert image.format == "PNG"
    assert image.size == (_expected_px(width_mm), _expected_px(height_mm))


def test_charts_follow_custom_size():
    """显式给毫米尺寸时按尺寸出图（Word 换图后要保留模板里的显示宽高）。"""
    image = _open_png(satisfaction._chart_score_bands(
        _stats()["分数段"], width_mm=40, height_mm=10))

    assert image.size == (_expected_px(40), _expected_px(10))


def test_score_bands_chart_has_no_title():
    """图内不画标题：标题写在 Word 图卡里，图里只有图形本体。

    做法是量顶部留白：标题版会在顶部画一整行 8.5pt 大字，这里顶部也应
    留出足够的空白（前 2mm 内几乎无深色像素）。
    """
    image = _open_png(satisfaction._chart_score_bands(_stats()["分数段"])).convert("L")
    top = image.crop((0, 0, image.width, _expected_px(2)))
    dark = sum(1 for value in _pixels(top) if value < 128)

    assert dark < top.width * 2 * 0.01, "图顶部不该有标题文字"


def test_score_bands_counts_match():
    """0 份的档位画浅灰细条、有份数的档位画实心柱：深浅像素都要有。"""
    image = _open_png(satisfaction._chart_score_bands(_stats()["分数段"])).convert("L")
    values = set(_pixels(image))

    assert min(values) < 100, "实心柱应该是深色"
    assert any(120 < value < 200 for value in values), "0 份柱的浅灰细条不见了"


def test_grade_chart_accepts_empty():
    """没有任何定级数据时也要出图（五档全空），不能抛异常。"""
    image = _open_png(satisfaction._chart_grade_bars([]))

    assert image.size == (_expected_px(W_MM), _expected_px(H_MM))


def test_dimensions_without_average():
    """总分缺失时维度图仍出图：画空条，不编造分数。"""
    image = _open_png(satisfaction._chart_dimensions(None))

    assert image.size == (_expected_px(W_MM), _expected_px(H_MM))


def test_dimensions_without_average_has_no_data_ink():
    """空维度图里不该出现深色实心条（空条只能是浅灰刻度轨道）。"""
    blank = satisfaction._chart_dimensions(None)
    filled = satisfaction._chart_dimensions(_stats()["平均分"])

    blank_dark = sum(1 for value in _pixels(_open_png(blank)) if value < 90)
    filled_dark = sum(1 for value in _pixels(_open_png(filled)) if value < 90)
    assert filled_dark > blank_dark * 2


# --------------------------------------------------------------------------
# 占位图替换（单元格内联图）
# --------------------------------------------------------------------------

def _placeholder_stream(size=(360, 100)) -> io.BytesIO:
    buf = io.BytesIO()
    Image.new("RGBA", size, (255, 255, 255, 0)).save(buf, "PNG")
    buf.seek(0)
    return buf


def _template_with_cell_picture(path: Path) -> Path:
    """造一份「表格单元格里是内联占位图」的模板，和 05 模板同一种做法。"""
    doc = Document()
    doc.add_paragraph("{{项目名称}}")
    table = doc.add_table(rows=1, cols=2)
    cell = table.cell(0, 0)
    para = cell.paragraphs[0]
    run = para.add_run("{{图:分数段}}")
    run.font.size = Pt(1)
    para.add_run().add_picture(_placeholder_stream(), width=Cm(5.45), height=Cm(1.51))
    table.cell(0, 1).text = "{{图:维度}}"
    table.cell(0, 1).paragraphs[0].add_run().add_picture(
        _placeholder_stream(), width=Cm(5.45), height=Cm(1.51))
    doc.save(str(path))
    return path


def _drawings(root):
    return list(root.iter(W + "drawing"))


def _blip_rid(drawing) -> str:
    blip = next(drawing.iter(A + "blip"))
    return blip.get(R_EMBED)


def _extent(drawing) -> tuple[int, int]:
    extent = next(drawing.iter(WP + "extent"))
    return int(extent.get("cx")), int(extent.get("cy"))


def test_replace_pictures_in_table_cells(tmp_path: Path):
    """表格单元格里的内联占位图能被换掉：r:embed 变、extent 原样保留。"""
    doc = Document(str(_template_with_cell_picture(tmp_path / "tpl.docx")))
    before = [(d, _blip_rid(d), _extent(d)) for d in _drawings(doc._element.body)]
    assert len(before) == 2

    replaced = satisfaction._replace_placeholder_pictures(doc, {
        "{{图:分数段}}": satisfaction._chart_score_bands(_stats()["分数段"]),
        "{{图:维度}}": satisfaction._chart_dimensions(None),
    })

    assert replaced == 2
    after = [(d, _blip_rid(d), _extent(d)) for d in _drawings(doc._element.body)]
    assert len(after) == 2
    for (_, old_rid, old_size), (_, new_rid, new_size) in zip(before, after):
        assert new_rid != old_rid, "图没被换掉"
        assert new_size == old_size, "显示宽高必须沿用模板里的 cx/cy"


def test_replace_pictures_drops_placeholder_text(tmp_path: Path):
    """换完图，段落里不能残留 {{图:xx}} 字面量（成品里出现就是事故）。"""
    doc = Document(str(_template_with_cell_picture(tmp_path / "tpl.docx")))

    satisfaction._replace_placeholder_pictures(doc, {
        "{{图:分数段}}": satisfaction._chart_score_bands(_stats()["分数段"]),
        "{{图:维度}}": satisfaction._chart_dimensions(None),
    })

    texts = "".join(node.text or "" for node in doc._element.iter(W + "t"))
    assert "{{图:" not in texts


def test_replace_pictures_ignores_unknown_tokens(tmp_path: Path):
    """没有对应数据的占位图原样留着，不误删（模板改坏了要看得见）。"""
    doc = Document(str(_template_with_cell_picture(tmp_path / "tpl.docx")))

    replaced = satisfaction._replace_placeholder_pictures(doc, {})

    assert replaced == 0
    assert len(_drawings(doc._element.body)) == 2


def test_replace_pictures_walks_nested_tables(tmp_path: Path):
    """嵌套在单元格子表里的占位图也要扫到（模板的主观题栏就是嵌套表）。"""
    doc = Document()
    outer = doc.add_table(rows=1, cols=1)
    inner = outer.cell(0, 0).add_table(rows=1, cols=1)
    para = inner.cell(0, 0).paragraphs[0]
    para.add_run("{{图:等第}}")
    para.add_run().add_picture(_placeholder_stream(), width=Cm(5.45), height=Cm(1.51))
    before_rid = _blip_rid(_drawings(doc._element.body)[0])

    replaced = satisfaction._replace_placeholder_pictures(doc, {
        "{{图:等第}}": satisfaction._chart_grade_bars(_stats()["定级"]),
    })

    assert replaced == 1
    assert _blip_rid(_drawings(doc._element.body)[0]) != before_rid
