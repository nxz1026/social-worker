"""回归测试：图片插入时保留列表型图注（{{图注_N}}）+ 优先从 10-物资照片资料/ 选物资照。"""
from __future__ import annotations

from pathlib import Path

import docx
from PIL import Image

from engine import caption, fill


def _make_png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (64, 48), color=(30, 110, 90))
    img.save(str(path), format="PNG")
    return path


def test_insert_image_resolves_indexed_list_captions(tmp_path: Path):
    """data={'图注': ['图1 ...', '图2 ...']} 传入 fill.render(images=...) 时图注必须渲染到单元格内。"""
    tpl = tmp_path / "tpl.docx"
    out = tmp_path / "out.docx"
    d = docx.Document()
    tbl = d.add_table(rows=1, cols=2)
    tbl.rows[0].cells[0].text = "{{图注_1}}"
    tbl.rows[0].cells[1].text = "{{物资图注_1}}"
    d.save(str(tpl))

    p1 = _make_png(tmp_path / "p1.png")
    p2 = _make_png(tmp_path / "p2.png")

    fill.render(
        tpl,
        out,
        data={"图注": ["图1 居民积极参与社区整治"], "物资图注": ["图1 劳保手套与矿泉水物资"]},
        images={"图注_1": p1, "物资图注_1": p2},
    )

    rendered = docx.Document(str(out))
    assert len(rendered.inline_shapes) == 2
    c0 = rendered.tables[0].rows[0].cells[0].text
    c1 = rendered.tables[0].rows[0].cells[1].text
    assert "图1 居民积极参与社区整治" in c0
    assert "图1 劳保手套与矿泉水物资" in c1


def test_pick_material_photos_prefers_dedicated_dir_then_falls_back(tmp_path: Path):
    act_dir = tmp_path / "01-演示活动"
    m1 = _make_png(act_dir / "10-物资照片资料" / "物资实物照-劳保手套.png")
    m2 = _make_png(act_dir / "10-物资照片资料" / "宣传牌.png")
    f1 = _make_png(act_dir / "11-活动照片资料" / "现场发放水果.png")

    picked = caption.pick_material_photos(act_dir, limit=3)
    assert picked == [m1, m2, f1]

    # 显式指定 sub 时仍保持兼容
    picked_sub = caption.pick_material_photos(act_dir, sub="11-活动照片资料", limit=3)
    assert picked_sub == [f1]
