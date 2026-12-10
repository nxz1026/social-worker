#!/usr/bin/env python3
"""生成 05《满意度测评汇总表》模板（A4 单页、图表为主、填满整页）。

    python3 scripts/build_sat_summary_template.py --out /tmp/满意度测评汇总表.docx

版面自上而下（A4 纵向 21×29.7cm，上下页边距 1.0，左右 1.2，版心 18.6）：

    +--------------------------------------------------------------+
    | [LOGO]                        满意度测评汇总表（16pt 白）      | 标题条 深蓝
    |                               项目名称·活动名称（8pt 浅蓝）     |
    +--------------------------------------------------------------+
    | 时间 … ｜ 地点 … ｜ 执行社工 … ｜ 实际参与 … ｜ 回收问卷 …     | 元信息
    +-----------+-----------+-----------+--------------------------+
    | 份数      | 平均分    | 总得分    | 满意率                   | KPI ×4
    +-----------+-----------+-----------+--------------------------+
    | 分数段分布（份）        | 等第分布（份）                       | 图卡 8.85×4.4
    +-------------------------+------------------------------------+
    | 5 个维度得分率          | 参加活动收获分布                     | 图卡 8.85×4.4
    +-------------------------+------------------------------------+
    | 分数明细 6×6            | 测评概览 3×2                        | 明细区
    +-------------------------+------------------------------------+
    | 测评结论 平均分 … 评定为 … ；图述                              | 深蓝结论条
    +--------------------------------------------------------------+
    | 隐藏取数表（白字 1pt，给 06 总结报告解析）                      |
    +--------------------------------------------------------------+

图表不是 Word 图表对象，而是 1×1 透明的**内联占位图**：段落文字写
{{图:xx}}，satisfaction.render_summary 生成时换成 Pillow 画的 PNG。
不碰 VBA，也没有图表字段刷新问题，拷走一个 docx 带走全部图。

模板只在版面改动时重跑一次，日常生成汇总表不需要它。
"""
from __future__ import annotations

import argparse
import io
from pathlib import Path

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

# ---- 配色（PowerBI 常用的一套）------------------------------------------
INK = RGBColor(0x1A, 0x23, 0x2E)
MUTED = RGBColor(0x6E, 0x7A, 0x86)
FAINT = RGBColor(0xB8, 0xC4, 0xD0)
WHITE = RGBColor(0xFF, 0xFF, 0xFF)
DATA_BLUE = RGBColor(0x2B, 0x78, 0xC8)
HERO_BG = "17446F"          # 深蓝强调色（只用于细线/竖条，不做大块底）
HERO_INK = RGBColor(0x17, 0x44, 0x6F)   # 深蓝字（白底上）
CARD_BG = "F5F8FB"          # KPI 卡浅灰蓝
HEAD_BG = "E8EFF7"          # 表头浅蓝
LINE = "D7DEE7"             # 分隔线
FAINT_LINE = "E4E9F0"       # 手填写线

CONTENT_CM = 18.6           # 版心宽（21 - 1.2×2）
CHART_W_CM, CHART_H_CM = 8.85, 5.9   # 图卡内宽 = 9.15 - 0.15×2；图高按行反推
FONT = "微软雅黑"


# --------------------------------------------------------------------------
# 低层：shading / 边框 / 单元格内边距
# --------------------------------------------------------------------------

def _shade(pr, fill: str) -> None:
    for old in pr.findall(qn("w:shd")):
        pr.remove(old)
    shd = OxmlElement("w:shd")
    shd.set(qn("w:val"), "clear")
    shd.set(qn("w:color"), "auto")
    shd.set(qn("w:fill"), fill)
    pr.append(shd)


def cell_shade(cell, fill: str) -> None:
    _shade(cell._tc.get_or_add_tcPr(), fill)


def para_shade(para, fill: str) -> None:
    _shade(para._p.get_or_add_pPr(), fill)


def set_cell_margins(cell, top=0.06, bottom=0.06, left=0.16, right=0.16) -> None:
    """单元格内边距（cm）。比 Word 默认窄一截，一页才塞得下。"""
    tcPr = cell._tc.get_or_add_tcPr()
    mar = tcPr.find(qn("w:tcMar"))
    if mar is None:
        mar = OxmlElement("w:tcMar")
        tcPr.append(mar)
    for tag, value in (("w:top", top), ("w:bottom", bottom),
                       ("w:left", left), ("w:right", right)):
        node = mar.find(qn(tag))
        if node is None:
            node = OxmlElement(tag)
            mar.append(node)
        node.set(qn("w:w"), str(int(Cm(value).twips)))
        node.set(qn("w:type"), "dxa")


EDGE_TAGS = ("w:top", "w:left", "w:bottom", "w:right", "w:insideH", "w:insideV")


def table_borders(table, spec: dict | None = None) -> None:
    """整表边框；spec 只给要描的边，其余置 nil。spec 值 = (颜色, 1/8 磅)。"""
    spec = spec or {}
    tblPr = table._tbl.tblPr
    for old in tblPr.findall(qn("w:tblBorders")):
        tblPr.remove(old)
    borders = OxmlElement("w:tblBorders")
    for tag in EDGE_TAGS:
        node = OxmlElement(tag)
        if tag in spec:
            color, size = spec[tag]
            node.set(qn("w:val"), "single")
            node.set(qn("w:sz"), str(size))
            node.set(qn("w:space"), "0")
            node.set(qn("w:color"), color)
        else:
            node.set(qn("w:val"), "nil")
        borders.append(node)
    tblPr.append(borders)


def cell_borders(cell, **spec) -> None:
    """单元格外框；spec: top=(颜色, 1/8 磅)，不给的边置 nil。"""
    tcPr = cell._tc.get_or_add_tcPr()
    for old in tcPr.findall(qn("w:tcBorders")):
        tcPr.remove(old)
    borders = OxmlElement("w:tcBorders")
    for tag in ("w:top", "w:left", "w:bottom", "w:right"):
        node = OxmlElement(tag)
        value = spec.get(tag[2:].lower())
        if value is None:
            node.set(qn("w:val"), "nil")
        else:
            color, size = value
            node.set(qn("w:val"), "single")
            node.set(qn("w:sz"), str(size))
            node.set(qn("w:color"), color)
        borders.append(node)
    tcPr.append(borders)


def fix_layout(table, widths_cm: list[float]) -> None:
    """固定列宽 + 固定布局（不固定的话 Word 会按内容重排，卡片会歪）。"""
    table.autofit = False
    tblPr = table._tbl.tblPr
    # autofit=False 已经写过一条 tblLayout，再 append 会重复，Word 会判无效
    for old in tblPr.findall(qn("w:tblLayout")):
        tblPr.remove(old)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblPr.append(layout)
    table_width = tblPr.find(qn("w:tblW"))
    if table_width is not None:
        table_width.set(qn("w:type"), "dxa")
        table_width.set(qn("w:w"), str(int(Cm(sum(widths_cm)).twips)))
    for row in table.rows:
        for cell, width in zip(row.cells, widths_cm):
            cell.width = Cm(width)
    for column, width in zip(table.columns, widths_cm):
        column.width = Cm(width)


def _row_height(row, cm: float) -> None:
    """固定行高（cm），配合 line=1.0 的段落压紧明细行。"""
    trPr = row._tr.get_or_add_trPr()
    height = OxmlElement("w:trHeight")
    height.set(qn("w:val"), str(int(Cm(cm).twips)))
    height.set(qn("w:hRule"), "atLeast")
    trPr.append(height)


def no_split(table) -> None:
    """表格不跨页拆行。"""
    for row in table.rows:
        trPr = row._tr.get_or_add_trPr()
        if trPr.find(qn("w:cantSplit")) is None:
            # cantSplit 在 schema 里排在 trHeight 前面，插最前才不会被 Word 忽略
            trPr.insert(0, OxmlElement("w:cantSplit"))


def spacing(para, before=0, after=0, line=None) -> None:
    pf = para.paragraph_format
    pf.space_before = Pt(before)
    pf.space_after = Pt(after)
    if line is not None:
        pf.line_spacing = line


def text(container, value="", size=9, bold=False, color=INK, *, new=False,
         before=0, after=0, align=None, line=1.0):
    """往段落或单元格里写一段文字，返回该段落。

    container 是单元格时，默认复用单元格自带的空段（不多出空行）。
    """
    if hasattr(container, "paragraphs"):          # _Cell
        existing = container.paragraphs
        if not new and existing and not existing[0].runs:
            para = existing[0]                    # 复用单元格自带的空段
        else:
            para = container.add_paragraph()
    else:                                          # Document / _Cell 的段落上下文
        para = container.add_paragraph()
    spacing(para, before=before, after=after, line=line)
    if align is not None:
        para.alignment = align
    r = para.add_run(value)
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.color.rgb = color
    rPr = r._element.get_or_add_rPr()
    fonts = rPr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rPr.append(fonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia"):
        fonts.set(qn(attr), FONT)
    return para


def gap(doc, size=1.5) -> None:
    """竖向间距：一个指定字号空行。

    空段的高度由段落标记的字号决定，光把 run 设小没用（Word 仍按正文
    9pt 撑开一行）；这里把行距设成固定值、段落标记也压到 size，才真的
    只占 3 磅。
    """
    p = doc.add_paragraph()
    spacing(p, after=0, line=Pt(size))
    r = p.add_run("")
    r.font.size = Pt(size)
    pPr = p._p.get_or_add_pPr()
    rPr = pPr.find(qn("w:rPr"))
    if rPr is None:
        rPr = OxmlElement("w:rPr")
        pPr.append(rPr)
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(int(size * 2)))
    rPr.append(sz)


def card_header(cell, title: str, right: str = "") -> None:
    """卡内小标题：深蓝粗体；右侧可放一句灰色注解。"""
    p = text(cell, "", after=1)
    r = p.add_run(title)
    r.font.size = Pt(9)
    r.font.bold = True
    r.font.color.rgb = RGBColor(0x16, 0x4C, 0x94)
    rPr = r._element.get_or_add_rPr()
    fonts = rPr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rPr.append(fonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia"):
        fonts.set(qn(attr), FONT)
    if right:
        r2 = p.add_run("   " + right)
        r2.font.size = Pt(6.5)
        r2.font.color.rgb = FAINT


def placeholder_chart(cell, token: str, width_cm: float = CHART_W_CM,
                      height_cm: float = CHART_H_CM, after=1):
    """往单元格里插一张透明内联占位图，段落文字就是占位符 {{图:xx}}。

    占位图画布按显示比例定（100px/cm），生成时只换图片二进制、保留宽高。
    生成时 satisfaction._replace_placeholder_pictures 同时认表格单元格里
    的段落，按段落文字找到它，只换图片二进制、保留这里的宽高。
    """
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (int(width_cm * 100), int(height_cm * 100)),
              (255, 255, 255, 0)).save(buf, "PNG")
    buf.seek(0)
    p = text(cell, "", after=after)
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(token)
    r.font.size = Pt(1)
    r.font.color.rgb = WHITE
    p.add_run().add_picture(buf, width=Cm(width_cm), height=Cm(height_cm))


# --------------------------------------------------------------------------
# 版面
# --------------------------------------------------------------------------

def hero(doc, logo: Path | None = None) -> None:
    """白底标题区：表名 + 项目 · 活动名。

    不用深色底：黑白打印时深底 + 深字会糊成一片，所以标题区一律白底、
    深蓝字，只靠一条细线分隔。也不放机构 LOGO（用户要求），`logo` 参数
    保留仅为兼容旧调用。
    """
    text(doc, "满意度测评汇总表", size=16, bold=True, color=INK, after=0,
         align=WD_ALIGN_PARAGRAPH.CENTER)
    p = text(doc, "{{项目名称}}·{{活动名称}}", size=8.5, color=MUTED, new=True,
             align=WD_ALIGN_PARAGRAPH.CENTER)
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "12")
    bottom.set(qn("w:space"), "4")
    bottom.set(qn("w:color"), "17446F")
    pBdr.append(bottom)
    pPr.append(pBdr)


def meta(doc) -> None:
    """一行元信息：时间 | 地点 | 执行社工 | 实际参与 | 回收问卷。"""
    table = doc.add_table(rows=1, cols=1)
    table_borders(table, {"w:top": (LINE, 4), "w:bottom": (LINE, 4)})
    fix_layout(table, [CONTENT_CM])
    _row_height(table.rows[0], 0.6)
    cell = table.cell(0, 0)
    cell_shade(cell, CARD_BG)
    set_cell_margins(cell, top=0.08, bottom=0.08, left=0.16, right=0.16)
    text(cell,
         "时间 {{活动时间}} ｜ 地点 {{活动地点}} ｜ 执行社工 {{项目社工}}"
         " ｜ 实际参与 {{实际人数}} ｜ 回收问卷 {{测评人数}}",
         size=7.5, color=MUTED, after=0)
    no_split(table)


def kpi_cards(doc) -> None:
    """4 张 KPI 卡：数值大、标签小；卡间 0.3cm 白缝。"""
    cards = (
        ("{{测评人数}}", "接受测评（份）"),
        ("{{平均分}}", "平均分 · 满分 100"),
        ("{{总得分}}", "总得分"),
        ("{{满意率}}", "满意率"),
    )
    card_w = (CONTENT_CM - 0.9) / 4           # 3 条 0.3cm 白缝
    table = doc.add_table(rows=1, cols=7)
    table_borders(table)
    fix_layout(table, [card_w, 0.3, card_w, 0.3, card_w, 0.3, card_w])
    _row_height(table.rows[0], 2.6)
    for index, (value, label) in enumerate(cards):
        cell = table.cell(0, index * 2)
        cell_shade(cell, CARD_BG)
        # 0.1cm 品牌蓝竖条（1/8 磅 ≈ 24 → 3pt ≈ 0.106cm）；
        # 4 张卡都画：只给部分卡画会让整行像缺一条边
        cell_borders(cell, left=(HERO_BG, 24))
        set_cell_margins(cell, top=0.2, bottom=0.2, left=0.24, right=0.12)
        # vAlign 放在最后：python-docx 会按 tcPr 的 schema 顺序插入
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        # 17pt 时「100%（10/10）」在 4.4cm 卡里会折行，14pt 单行放得下
        text(cell, value, size=14, bold=True, color=DATA_BLUE, after=1)
        text(cell, label, size=6.5, color=MUTED, new=True)
    no_split(table)


def chart_row(doc, specs) -> None:
    """一行两张图卡：card_header + 居中占位图 + 一行图注。

    图卡内宽 8.85cm、图高 6.4cm（约 1.38:1）：高度按「该行所有图同高」
    反推，明细表只留 4 行，腾出来的高度全给图，A4 才填得满。
    """
    fig_h = 5.9
    fig_w = 8.85
    table = doc.add_table(rows=1, cols=3)
    table_borders(table)
    fix_layout(table, [9.15, 0.3, 9.15])
    _row_height(table.rows[0], fig_h + 0.75)
    for index, (title, note, token) in enumerate(specs):
        cell = table.cell(0, index * 2)
        set_cell_margins(cell, top=0.06, bottom=0.06, left=0.15, right=0.15)
        card_header(cell, title, note)
        placeholder_chart(cell, token, fig_w, fig_h, after=0)
    no_split(table)


DETAIL_HEAD = ("序号", "问卷文件", "得分", "等第", "与本批均值", "题项最低")
DETAIL_WIDTHS = [1.2, 1.7, 2.0, 2.1, 1.9, 1.7]
DETAIL_FIELDS = ("文件", "得分", "等第", "差值", "短板")

OVERVIEW_ITEMS = (
    ("最高分", "{{最高分}}", " 分"),
    ("最低分", "{{最低分}}", " 分"),
    ("中位数", "{{中位数}}", " 分"),
    ("标准差", "{{标准差}}", ""),
    ("极差", "{{极差}}", " 分"),
    ("总得分", "{{总得分}}", ""),
)


def detail_area(doc) -> None:
    """底部全宽明细：分数明细（左 10.6）+ 测评概览（右 7.7），高 4.3cm。

    明细只列前 4 份（「最多列 4 份」写在标题里），概览是 3×2 小表，
    两块并排刚好填满一页底部。
    """
    table = doc.add_table(rows=1, cols=3)
    table_borders(table)
    fix_layout(table, [10.6, 0.3, 7.7])
    _row_height(table.rows[0], 3.6)
    left, right = table.cell(0, 0), table.cell(0, 2)
    for cell in (left, right):
        set_cell_margins(cell, top=0.1, bottom=0.1, left=0.15, right=0.15)
    detail_left(left)
    detail_right(right)
    no_split(table)


def detail_left(cell) -> None:
    """左格：分数明细 5×6（表头 + 4 行，行高 0.62）。"""
    card_header(cell, "分数明细", "逐份得分，按得分从高到低 · 最多列 4 份")
    table = cell.add_table(rows=5, cols=6)
    table_borders(table)
    fix_layout(table, DETAIL_WIDTHS)
    for index, title in enumerate(DETAIL_HEAD):
        head = table.cell(0, index)
        cell_shade(head, HEAD_BG)
        set_cell_margins(head, top=0.02, bottom=0.02, left=0.06, right=0.06)
        text(head, title, size=6.5, color=MUTED, after=0, line=0.75,
             align=WD_ALIGN_PARAGRAPH.CENTER if index in (0, 2) else None)
    for row_index in range(1, 5):
        _row_height(table.rows[row_index], 0.56)
        for col_index in range(6):
            data_cell = table.cell(row_index, col_index)
            set_cell_margins(data_cell, top=0.02, bottom=0.02,
                             left=0.06, right=0.06)
            value = (str(row_index) if col_index == 0
                     else "{{明细%d%s}}" % (row_index, DETAIL_FIELDS[col_index - 1]))
            text(data_cell, value, size=7, after=0, line=0.75,
                 align=WD_ALIGN_PARAGRAPH.CENTER if col_index in (0, 2) else None)
    _row_height(table.rows[0], 0.45)
    no_split(table)


def detail_right(cell) -> None:
    """右格：测评概览 3×2 + 一行口径。"""
    card_header(cell, "测评概览")
    grid = cell.add_table(rows=3, cols=2)
    table_borders(grid)
    fix_layout(grid, [3.7, 3.7])
    for index, (label, value, unit) in enumerate(OVERVIEW_ITEMS):
        row, col = divmod(index, 2)
        item = grid.cell(row, col)
        set_cell_margins(item, top=0.08, bottom=0.08, left=0.14, right=0.14)
        text(item, label, size=6.5, color=MUTED, after=0)
        p = text(item, value, size=12, bold=True, color=DATA_BLUE, new=True,
                 line=0.9)
        if unit:
            r = p.add_run(unit)
            r.font.size = Pt(7)
            r.font.color.rgb = MUTED
    for row in grid.rows:
        _row_height(row, 0.62)
    text(cell, "未录分数 {{未录分数}} 份 · 口径：{{口径}}", size=6.5,
         color=MUTED, new=True, before=4)


def conclusion(doc) -> None:
    """浅底结论条：左边色条标出重点，正文深字，黑白打印也清楚。

    白/浅底 + 深字，左侧 0.12cm 深蓝竖条做强调；不用深蓝底（黑白打印会糊）。
    """
    table = doc.add_table(rows=1, cols=2)
    table_borders(table)
    fix_layout(table, [0.12, CONTENT_CM - 0.12])
    _row_height(table.rows[0], 1.1)
    accent, cell = table.cell(0, 0), table.cell(0, 1)
    cell_shade(accent, HERO_BG)
    cell_shade(cell, CARD_BG)
    set_cell_margins(accent, top=0, bottom=0, left=0, right=0)
    set_cell_margins(cell, top=0.12, bottom=0.12, left=0.24, right=0.24)
    p = text(cell, "", after=0)
    for value, size, bold, color in (
            ("测评结论  ", 8.5, True, HERO_INK),
            ("本次测评平均得分 ", 8.5, False, INK),
            ("{{平均分}}", 12, True, HERO_INK),
            (" 分，评定为 ", 8.5, False, INK),
            ("{{评定等级}}", 12, True, HERO_INK),
            ("；{{图述}}", 8, False, MUTED)):
        r = p.add_run(value)
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.color.rgb = color
    no_split(table)


def hidden_table(doc) -> None:
    """隐藏取数行：06 总结报告靠「| 平均得分 | 92.00」这种表格行取数。

    做法：2 行 5 列、无边框、白字、1pt 字号、行高 1pt，页面上看不见，
    但 brief._to_md 会把表格转成 markdown，「| 字段 | 值 |」照样可解析。

    表格后面 python-docx 会自动补一个正文段落（9pt ≈ 0.32cm），这一点高度
    就够把一张已经排满的 A4 顶出第二页（实测过），所以这里把尾随段落删掉，
    让 sectPr 直接接在表格后面。
    """
    table = doc.add_table(rows=2, cols=5)
    table_borders(table)
    fix_layout(table, [3.0, 3.0, 4.0, 3.0, 5.6])
    rows = (
        ("平均得分", "{{平均得分}}", "回收问卷份数", "{{回收问卷份数}}", ""),
        ("", "", "", "", ""),
    )
    for row_index, values in enumerate(rows):
        row = table.rows[row_index]
        trPr = row._tr.get_or_add_trPr()
        height = OxmlElement("w:trHeight")
        height.set(qn("w:val"), "13")
        height.set(qn("w:hRule"), "exact")
        trPr.append(height)
        for col_index, value in enumerate(values):
            cell = table.cell(row_index, col_index)
            set_cell_margins(cell, top=0, bottom=0, left=0.05, right=0.05)
            text(cell, value, size=1, color=WHITE, after=0, line=0.9)
    trailer = table._tbl.getnext()
    if trailer is not None and trailer.tag == qn("w:p"):
        trailer.getparent().remove(trailer)


def footer(doc) -> None:
    """页脚：机构署名 + 出具日期（活动日期，由 build_data 的「年月日」给）。"""
    p = doc.sections[0].footer.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r = p.add_run("成都市益嘉仁社会工作服务中心 · {{年月日}}")
    r.font.size = Pt(7)
    r.font.color.rgb = MUTED


def header(doc) -> None:
    """页眉：右侧项目名，下一条细线。

    「首页页眉」里面空着，项目名只写在默认页眉里：新建文档自带 titlePg
    （首页不同），只写 header.paragraphs[0] 会落到 header2.xml，而
    tests/test_template_layout.test_header_has_no_padding_spaces 要求
    满意度测评汇总表的项目名在 header2.xml；空掉首页页眉，首页也照样显示
    默认页眉。页眉页脚一律白底、灰色小字，不加底纹（黑白打印要清楚）。
    """
    section = doc.sections[0]
    section.different_first_page_header_footer = True
    section.first_page_header.paragraphs[0].text = ""   # 首页页眉留空
    p = section.header.paragraphs[0]
    p.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    r = p.add_run("{{项目名称}} │ 满意度测评汇总表")
    r.font.size = Pt(7.5)
    r.font.color.rgb = MUTED
    pPr = p._p.get_or_add_pPr()
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), "single")
    bottom.set(qn("w:sz"), "4")
    bottom.set(qn("w:space"), "1")
    bottom.set(qn("w:color"), LINE)
    pBdr.append(bottom)
    pPr.append(pBdr)


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------

def build(out: Path, logo: Path | None = None) -> Path:
    # 标题区不再放机构 LOGO；参数保留兼容，logo 只影响 --logo 传入时是否使用
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21), Cm(29.7)
    section.top_margin = section.bottom_margin = Cm(1.0)
    section.left_margin = section.right_margin = Cm(1.2)
    section.header_distance = Cm(0.5)
    section.footer_distance = Cm(0.5)

    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(9)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)

    header(doc)
    footer(doc)
    # 段落间距统一 1.5 磅：3 磅 × 7 处间隙在 A4 上就是 0.37cm，
    # 足以把明细区挤到第二页（实测 2 页），压到 1.5 磅才排得下一页
    hero(doc, logo)
    gap(doc, 1.5)
    meta(doc)
    gap(doc, 1.5)
    kpi_cards(doc)
    gap(doc, 1.5)
    chart_row(doc, (("分数段分布（份）", "横轴为总分区间", "{{图:分数段}}"),
                    ("等第分布（份）", "按总分定等", "{{图:等第}}")))
    gap(doc, 1.5)
    chart_row(doc, (("5 个维度得分率", "满分 20 分", "{{图:维度}}"),
                    ("参加活动收获分布", "问卷二多选 · {{收获率}} 份填写",
                     "{{图:收获}}")))
    gap(doc, 1.5)
    detail_area(doc)
    gap(doc, 1.5)
    conclusion(doc)
    hidden_table(doc)

    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成满意度测评汇总表模板")
    parser.add_argument("--out", required=True, help="输出 docx 路径")
    parser.add_argument("--logo", default=None, help="机构 LOGO png（可选）")
    args = parser.parse_args(argv)
    print(build(Path(args.out).expanduser(),
                Path(args.logo).expanduser() if args.logo else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
