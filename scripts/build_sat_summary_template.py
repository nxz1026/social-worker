#!/usr/bin/env python3
"""生成 05《满意度测评汇总表》模板（A4 单页、纯黑白表格、无饼图/彩图、含主观意见摘要）。

    python3 scripts/build_sat_summary_template.py --out /tmp/满意度测评汇总表.docx

设计原则（2026-12 改版）：
1. **1 页 A4 纸刚好打印完**：A4 纵向 21×29.7cm，上下边距 1.1/0.9cm，左右 1.3cm，版心 18.4cm；
2. **纯黑白可打印**：不用饼图、不用彩色色块/彩字、不用 Pillow 图片，全部以清晰的结构化
   统计表格呈现（黑色/深灰边框，浅灰仅用于表头底纹），黑白复印清晰可辨；
3. **主观意见前置摘要**：在所有统计表格上方独立设置「二、主观意见与建议摘要」框，
   有意见时自动汇总条数与要点，无意见时如实标注「未填写」；
4. 保留底部隐藏取数表（白字 1pt），供 06 总结报告解析「平均得分 / 回收问卷份数」；
5. 保留页眉 `word/header2.xml` 且前导空格为 0（符合 test_template_layout 契约）。
"""
from __future__ import annotations

import argparse
from pathlib import Path

from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor

# ---- 纯黑白/灰阶配色（确保黑白打印清晰锐利）------------------------------
BLACK = RGBColor(0x11, 0x11, 0x11)      # 标题与核心数据
INK = RGBColor(0x22, 0x22, 0x22)        # 正文
MUTED = RGBColor(0x55, 0x55, 0x55)      # 辅助说明、页眉页脚
WHITE = RGBColor(0xFF, 0xFF, 0xFF)      # 仅隐藏取数行使用

BORDER_DARK = "333333"                  # 外框 / 粗分隔线
BORDER_MID = "888888"                   # 表内网格线
BORDER_LIGHT = "BBBBBB"                 # 页眉细线
SHADE_HEAD = "EBEBEB"                   # 表头浅灰底
SHADE_SUB = "F5F5F5"                    # 摘要框 / 结论条极浅灰底

CONTENT_CM = 18.6                       # 版心宽（21.0 - 1.2×2）
FONT = "微软雅黑"


# --------------------------------------------------------------------------
# 低层 XML 辅助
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


def set_cell_margins(cell, top=0.08, bottom=0.08, left=0.14, right=0.14) -> None:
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


def grid_borders(table, outer_sz: int = 8, inner_sz: int = 4) -> None:
    table_borders(table, {
        "w:top": (BORDER_DARK, outer_sz),
        "w:bottom": (BORDER_DARK, outer_sz),
        "w:left": (BORDER_DARK, outer_sz),
        "w:right": (BORDER_DARK, outer_sz),
        "w:insideH": (BORDER_MID, inner_sz),
        "w:insideV": (BORDER_MID, inner_sz),
    })


def fix_layout(table, widths_cm: list[float]) -> None:
    table.autofit = False
    tblPr = table._tbl.tblPr
    for old in tblPr.findall(qn("w:tblLayout")):
        tblPr.remove(old)
    layout = OxmlElement("w:tblLayout")
    layout.set(qn("w:type"), "fixed")
    tblPr.append(layout)
    table_width = tblPr.find(qn("w:tblW"))
    if table_width is not None:
        table_width.set(qn("w:type"), "dxa")
        table_width.set(qn("w:w"), str(int(Cm(sum(widths_cm)).twips)))
    # 同步写入 tblGrid（LibreOffice 严格依赖 tblGrid 控制列宽）
    old_grid = table._tbl.find(qn("w:tblGrid"))
    if old_grid is not None:
        table._tbl.remove(old_grid)
    tbl_grid = OxmlElement("w:tblGrid")
    for w in widths_cm:
        col = OxmlElement("w:gridCol")
        col.set(qn("w:w"), str(int(Cm(w).twips)))
        tbl_grid.append(col)
    tblPr.addnext(tbl_grid)
    for row in table.rows:
        for cell, width in zip(row.cells, widths_cm):
            tcPr = cell._tc.get_or_add_tcPr()
            tcW = tcPr.find(qn("w:tcW"))
            if tcW is None:
                tcW = OxmlElement("w:tcW")
                tcPr.append(tcW)
            tcW.set(qn("w:w"), str(int(Cm(width).twips)))
            tcW.set(qn("w:type"), "dxa")


def _row_height(row, cm: float, rule: str = "atLeast") -> None:
    trPr = row._tr.get_or_add_trPr()
    for old in trPr.findall(qn("w:trHeight")):
        trPr.remove(old)
    height = OxmlElement("w:trHeight")
    height.set(qn("w:val"), str(int(Cm(cm).twips)))
    height.set(qn("w:hRule"), rule)
    trPr.append(height)


def no_split(table) -> None:
    for row in table.rows:
        trPr = row._tr.get_or_add_trPr()
        if trPr.find(qn("w:cantSplit")) is None:
            trPr.insert(0, OxmlElement("w:cantSplit"))


def _set_run_font(run, size: float, bold: bool = False, color=INK) -> None:
    # rFonts 必须排在 w:rPr 最前面（OOXML CT_RPr 顺序校验），先设 font.name 再设其它属性
    run.font.name = FONT
    rPr = run._element.get_or_add_rPr()
    fonts = rPr.find(qn("w:rFonts"))
    if fonts is None:
        fonts = OxmlElement("w:rFonts")
        rPr.insert(0, fonts)
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia"):
        fonts.set(qn(attr), FONT)
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color


def spacing(para, before=0, after=0, line=1.15) -> None:
    pf = para.paragraph_format
    pf.space_before = Pt(before)
    pf.space_after = Pt(after)
    if line is not None:
        pf.line_spacing = line


def text(container, value="", size=8.5, bold=False, color=INK, *, new=False,
         before=0, after=0, align=None, line=1.12):
    if hasattr(container, "paragraphs"):
        existing = container.paragraphs
        if not new and existing and not existing[0].runs:
            para = existing[0]
        else:
            para = container.add_paragraph()
    else:
        para = container.add_paragraph()
    spacing(para, before=before, after=after, line=line)
    if align is not None:
        para.alignment = align
    r = para.add_run(value)
    _set_run_font(r, size, bold=bold, color=color)
    return para


def gap(doc, pt: float = 5.0) -> None:
    """精确竖向间距（磅）。"""
    p = doc.add_paragraph()
    spacing(p, before=0, after=0, line=Pt(pt))
    r = p.add_run("")
    _set_run_font(r, max(1.0, pt / 2))
    pPr = p._p.get_or_add_pPr()
    rPr = pPr.find(qn("w:rPr"))
    if rPr is None:
        rPr = OxmlElement("w:rPr")
        pPr.append(rPr)
    sz = OxmlElement("w:sz")
    sz.set(qn("w:val"), str(max(2, int(pt))))
    rPr.append(sz)


def _shrink_cell_trailer(cell) -> None:
    """将嵌套表格后单元格内必留的尾随空段压缩到 1pt，避免 LibreOffice 撑高整行。"""
    p = cell.paragraphs[-1]
    if p.runs or p.text:
        return
    spacing(p, before=0, after=0, line=Pt(1))
    pPr = p._p.get_or_add_pPr()
    rPr = pPr.find(qn("w:rPr"))
    if rPr is None:
        rPr = OxmlElement("w:rPr")
        pPr.append(rPr)
    for tag, val in (("w:sz", "2"), ("w:szCs", "2")):
        node = rPr.find(qn(tag))
        if node is None:
            node = OxmlElement(tag)
            rPr.append(node)
        node.set(qn("w:val"), val)


def section_title(doc, title: str, right: str = "", before: float = 3.5, after: float = 1.5) -> None:
    """章节标题行：左侧加粗黑字，右侧可选灰色小字说明，无底色块。"""
    p = doc.add_paragraph()
    spacing(p, before=before, after=after, line=1.0)
    r = p.add_run(title)
    _set_run_font(r, 9.0, bold=True, color=BLACK)
    if right:
        r2 = p.add_run("　" + right)
        _set_run_font(r2, 7.2, bold=False, color=MUTED)


def cell_heading(cell, title: str, right: str = "") -> None:
    """并排容器单元格内的小标题。"""
    p = text(cell, "", size=8.0, bold=True, color=BLACK, after=1, line=1.0)
    r = p.runs[0]
    r.text = title
    if right:
        r2 = p.add_run("　" + right)
        _set_run_font(r2, 6.8, bold=False, color=MUTED)


# --------------------------------------------------------------------------
# 页面各区块
# --------------------------------------------------------------------------

def _set_para_bottom_border(para, color: str, sz: str = "6", val: str = "single",
                            space: str = "2") -> None:
    """向 w:pPr 按 OOXML 合法顺序插入 w:pBdr（必须在 spacing / jc 之前）。"""
    pPr = para._p.get_or_add_pPr()
    for old in pPr.findall(qn("w:pBdr")):
        pPr.remove(old)
    pBdr = OxmlElement("w:pBdr")
    bottom = OxmlElement("w:bottom")
    bottom.set(qn("w:val"), val)
    bottom.set(qn("w:sz"), sz)
    bottom.set(qn("w:space"), space)
    bottom.set(qn("w:color"), color)
    pBdr.append(bottom)
    # pBdr 只能跟在 pStyle 等前面元素之后、spacing/jc/shd 等之前
    insert_at = 0
    for idx, child in enumerate(list(pPr)):
        if child.tag in (qn("w:pStyle"), qn("w:keepNext"), qn("w:keepLines"),
                         qn("w:pageBreakBefore"), qn("w:widowControl")):
            insert_at = idx + 1
    pPr.insert(insert_at, pBdr)


def header_and_footer(doc) -> None:
    section = doc.sections[0]
    section.different_first_page_header_footer = True
    section.first_page_header.paragraphs[0].text = ""

    hp = section.header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hr = hp.add_run("{{项目名称}} │ 满意度测评汇总表")
    _set_run_font(hr, 7.5, color=MUTED)
    _set_para_bottom_border(hp, BORDER_LIGHT, sz="4", val="single", space="1")

    fp = section.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    fr = fp.add_run("成都市益嘉仁社会工作服务中心 · {{年月日}}")
    _set_run_font(fr, 7.5, color=MUTED)


def hero(doc) -> None:
    """居中黑白标题 + 项目/活动名称 + 双线底边。"""
    text(doc, "服务对象满意度测评汇总表", size=14.5, bold=True, color=BLACK,
         after=1, align=WD_ALIGN_PARAGRAPH.CENTER, line=1.08)
    p = text(doc, "{{项目名称}} — {{活动名称}}", size=8.2, color=MUTED,
             after=2, align=WD_ALIGN_PARAGRAPH.CENTER, line=1.05)
    _set_para_bottom_border(p, BORDER_DARK, sz="6", val="double", space="2")


def basic_info(doc) -> None:
    """一、基本信息（2×4 规整表）。"""
    section_title(doc, "一、基本信息", before=4, after=2)
    t = doc.add_table(rows=2, cols=4)
    grid_borders(t, outer_sz=8, inner_sz=4)
    widths = [2.3, 7.0, 2.3, 7.0]
    fix_layout(t, widths)
    rows = (
        ("活动时间", "{{活动时间}}", "活动地点", "{{活动地点}}"),
        ("执行社工", "{{项目社工}}", "参与 / 回收",
         "实际 {{实际人数}} 人 / 回收 {{测评人数}} 份"),
    )
    for r_idx, row_vals in enumerate(rows):
        _row_height(t.rows[r_idx], 0.50)
        for c_idx, val in enumerate(row_vals):
            cell = t.cell(r_idx, c_idx)
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            if c_idx in (0, 2):
                cell_shade(cell, SHADE_HEAD)
                set_cell_margins(cell, top=0.04, bottom=0.04, left=0.08, right=0.08)
                text(cell, val, size=7.8, bold=True, color=BLACK,
                     align=WD_ALIGN_PARAGRAPH.CENTER, line=1.0)
            else:
                set_cell_margins(cell, top=0.04, bottom=0.04, left=0.14, right=0.10)
                text(cell, val, size=7.8, color=INK, line=1.0)
    no_split(t)


def opinion_summary_box(doc) -> None:
    """二、主观意见与建议摘要（置于所有统计表格上方）。"""
    # 标题行不放 {{...}}，防止 fill.py 跨 run 合并占位符时污染副标题字号/粗细
    section_title(doc, "二、主观意见与建议摘要", "（统计表前置摘要）", before=3.5, after=1.5)
    t = doc.add_table(rows=1, cols=1)
    table_borders(t, {
        "w:top": (BORDER_DARK, 8),
        "w:bottom": (BORDER_DARK, 8),
        "w:left": (BORDER_DARK, 18),   # 左侧黑粗条突出摘要区，纯黑白打印非常醒目
        "w:right": (BORDER_DARK, 8),
    })
    fix_layout(t, [CONTENT_CM])
    _row_height(t.rows[0], 0.85, rule="atLeast")
    cell = t.cell(0, 0)
    cell_shade(cell, SHADE_SUB)
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    set_cell_margins(cell, top=0.04, bottom=0.04, left=0.18, right=0.14)
    text(cell, "{{意见摘要}}", size=7.2, color=INK, line=0.98)
    no_split(t)


def kpi_summary(doc) -> None:
    """三、核心测评指标（3×5 黑白指标表，无彩色卡片）。"""
    section_title(doc, "三、核心测评指标", before=5, after=2)
    t = doc.add_table(rows=3, cols=5)
    grid_borders(t, outer_sz=10, inner_sz=4)
    w = CONTENT_CM / 5
    fix_layout(t, [w, w, w, w, w])

    headers = ("回收有效问卷", "总得分", "平均分（满分100）", "满意率", "评定等级")
    values = ("{{测评人数}} 份", "{{总得分}}", "{{平均分}}", "{{满意率}}", "{{评定等级}}")
    notes = (
        "未录分数：{{未录分数}} 份",
        "最高 {{最高分}} / 最低 {{最低分}}",
        "中位数 {{中位数}} / 极差 {{极差}}",
        "标准差：{{标准差}}",
        "{{口径}}",
    )

    _row_height(t.rows[0], 0.46)
    _row_height(t.rows[1], 0.72)
    _row_height(t.rows[2], 0.42)

    for c_idx in range(5):
        h = t.cell(0, c_idx)
        cell_shade(h, SHADE_HEAD)
        h.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        set_cell_margins(h, top=0.03, bottom=0.03, left=0.06, right=0.06)
        text(h, headers[c_idx], size=7.6, bold=True, color=BLACK,
             align=WD_ALIGN_PARAGRAPH.CENTER, line=1.0)

        v = t.cell(1, c_idx)
        v.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        set_cell_margins(v, top=0.04, bottom=0.04, left=0.04, right=0.04)
        text(v, values[c_idx], size=11.5 if c_idx != 3 else 10.5,
             bold=True, color=BLACK,
             align=WD_ALIGN_PARAGRAPH.CENTER, line=1.0)

        n = t.cell(2, c_idx)
        cell_shade(n, SHADE_SUB)
        n.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        set_cell_margins(n, top=0.03, bottom=0.03, left=0.04, right=0.04)
        text(n, notes[c_idx], size=6.6, color=MUTED,
             align=WD_ALIGN_PARAGRAPH.CENTER, line=1.0)
    no_split(t)


def _fill_sub_table(cell, title: str, right: str, headers: tuple[str, ...],
                    rows_data: list[tuple[str, ...]], widths: list[float],
                    center_cols: set[int]) -> None:
    cell_heading(cell, title, right)
    tbl = cell.add_table(rows=1 + len(rows_data), cols=len(headers))
    grid_borders(tbl, outer_sz=8, inner_sz=4)
    fix_layout(tbl, widths)
    _row_height(tbl.rows[0], 0.42)
    for c_idx, htext in enumerate(headers):
        hc = tbl.cell(0, c_idx)
        cell_shade(hc, SHADE_HEAD)
        hc.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        set_cell_margins(hc, top=0.01, bottom=0.01, left=0.05, right=0.05)
        text(hc, htext, size=7.2, bold=True, color=BLACK,
             align=WD_ALIGN_PARAGRAPH.CENTER if c_idx in center_cols else WD_ALIGN_PARAGRAPH.LEFT,
             line=0.92)
    for r_idx, row_vals in enumerate(rows_data, start=1):
        _row_height(tbl.rows[r_idx], 0.36)
        for c_idx, val in enumerate(row_vals):
            dc = tbl.cell(r_idx, c_idx)
            dc.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            set_cell_margins(dc, top=0.01, bottom=0.01, left=0.06, right=0.05)
            text(dc, val, size=7.2, color=INK,
                 align=WD_ALIGN_PARAGRAPH.CENTER if c_idx in center_cols else WD_ALIGN_PARAGRAPH.LEFT,
                 line=0.92)
    no_split(tbl)
    _shrink_cell_trailer(cell)


def distribution_tables(doc) -> None:
    """四、分数段与评定等第分布（并排两张纯黑白统计表，不用饼图）。"""
    section_title(doc, "四、分数段与评定等第分布统计", "（全数值表格，黑白打印清晰可读）", before=5, after=2)
    wrap = doc.add_table(rows=1, cols=3)
    table_borders(wrap)
    fix_layout(wrap, [9.1, 0.4, 9.1])
    for c_idx in (0, 1, 2):
        set_cell_margins(wrap.cell(0, c_idx), top=0.0, bottom=0.0, left=0.0, right=0.0)

    band_labels = ("<60 分", "60–69 分", "70–79 分", "80–89 分", "90–100 分")
    band_rows = [
        (lbl, f"{{{{分数段_{i}_份数}}}}", f"{{{{分数段_{i}_占比}}}}", f"{{{{分数段_{i}_累计}}}}")
        for i, lbl in enumerate(band_labels)
    ]
    _fill_sub_table(
        wrap.cell(0, 0),
        "表1：分数段分布", "总分区间",
        ("分数区间", "份数", "占比", "累计占比"),
        band_rows,
        [2.7, 1.8, 2.3, 2.3],
        {0, 1, 2, 3},
    )

    grade_labels = ("优秀（90-100）", "良好（80-89）", "一般（70-79）",
                    "合格（60-69）", "不合格（<60）")
    grade_rows = [
        (lbl, f"{{{{等第_{i}_份数}}}}", f"{{{{等第_{i}_占比}}}}", f"{{{{等第_{i}_累计}}}}")
        for i, lbl in enumerate(grade_labels)
    ]
    _fill_sub_table(
        wrap.cell(0, 2),
        "表2：评定等第分布", "五档口径",
        ("评定等第", "份数", "占比", "累计占比"),
        grade_rows,
        [3.2, 1.5, 2.2, 2.2],
        {1, 2, 3},
    )
    no_split(wrap)


def dimension_and_gains_tables(doc) -> None:
    """五、评价维度与活动收获统计（并排两张纯黑白统计表）。"""
    section_title(doc, "五、评价维度与活动收获统计", before=5, after=2)
    wrap = doc.add_table(rows=1, cols=3)
    table_borders(wrap)
    fix_layout(wrap, [9.1, 0.4, 9.1])
    for c_idx in (0, 1, 2):
        set_cell_margins(wrap.cell(0, c_idx), top=0.0, bottom=0.0, left=0.0, right=0.0)

    dim_names = ("活动主题", "活动环节", "时间安排", "现场氛围", "人员态度")
    dim_rows = [
        (name, f"{{{{维度_{i}_均分}}}}", f"{{{{维度_{i}_得分率}}}}", f"{{{{维度_{i}_备注}}}}")
        for i, name in enumerate(dim_names)
    ]
    _fill_sub_table(
        wrap.cell(0, 0),
        "表3：5 项评价维度得分", "满分 20 分/项",
        ("评价维度", "均分", "得分率", "统计口径"),
        dim_rows,
        [2.2, 1.6, 1.9, 3.4],
        {1, 2, 3},
    )

    gain_names = (
        "放松心情，开心快乐",
        "认识新朋友/新邻居",
        "了解社区政策/服务信息",
        "学知识/长技能",
        "参与了社区发展建设",
    )
    gain_rows = [
        (name, f"{{{{收获_{i}_份数}}}}", f"{{{{收获_{i}_占比}}}}")
        for i, name in enumerate(gain_names)
    ]
    _fill_sub_table(
        wrap.cell(0, 2),
        "表4：参加活动收获（多选）", "按回收份数统计",
        ("收获选项", "勾选份数", "勾选率"),
        gain_rows,
        [5.3, 1.9, 1.9],
        {1, 2},
    )
    no_split(wrap)


def detail_table(doc) -> None:
    """六、问卷分数明细（8 行全宽黑白表，含主观意见摘录）。"""
    section_title(doc, "六、问卷分数明细", "（按总得分降序排列，最多展示 8 份）", before=5, after=2)
    t = doc.add_table(rows=9, cols=7)
    grid_borders(t, outer_sz=8, inner_sz=4)
    widths = [0.95, 3.85, 1.45, 1.65, 1.8, 2.1, 6.8]
    fix_layout(t, widths)

    headers = ("序号", "问卷编号 / 文件名", "得分", "等第", "较均值差", "最低维度", "主观意见摘录")
    center_cols = {0, 2, 3, 4, 5}
    _row_height(t.rows[0], 0.42)
    for c_idx, htext in enumerate(headers):
        hc = t.cell(0, c_idx)
        cell_shade(hc, SHADE_HEAD)
        hc.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        set_cell_margins(hc, top=0.01, bottom=0.01, left=0.05, right=0.05)
        text(hc, htext, size=7.2, bold=True, color=BLACK,
             align=WD_ALIGN_PARAGRAPH.CENTER if c_idx in center_cols else WD_ALIGN_PARAGRAPH.LEFT,
             line=0.92)

    fields = ("文件", "得分", "等第", "差值", "短板", "意见")
    for r_idx in range(1, 9):
        _row_height(t.rows[r_idx], 0.36)
        for c_idx in range(7):
            dc = t.cell(r_idx, c_idx)
            dc.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            set_cell_margins(dc, top=0.01, bottom=0.01, left=0.06, right=0.05)
            val = str(r_idx) if c_idx == 0 else f"{{{{明细{r_idx}{fields[c_idx - 1]}}}}}"
            text(dc, val, size=7.1, color=INK,
                 align=WD_ALIGN_PARAGRAPH.CENTER if c_idx in center_cols else WD_ALIGN_PARAGRAPH.LEFT,
                 line=0.92)
    no_split(t)
    text(doc, "{{明细提示}}", size=6.6, color=MUTED, before=1.5, after=0, line=1.0)


def conclusion_and_signoff(doc) -> None:
    """七、测评结论与归档签字栏。"""
    section_title(doc, "七、测评结论", before=3, after=1.5)
    t = doc.add_table(rows=1, cols=1)
    table_borders(t, {
        "w:top": (BORDER_DARK, 8),
        "w:bottom": (BORDER_DARK, 8),
        "w:left": (BORDER_DARK, 18),
        "w:right": (BORDER_DARK, 8),
    })
    fix_layout(t, [CONTENT_CM])
    _row_height(t.rows[0], 0.62)
    cell = t.cell(0, 0)
    cell_shade(cell, SHADE_SUB)
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    set_cell_margins(cell, top=0.04, bottom=0.04, left=0.18, right=0.16)

    p = text(cell, "", size=7.4, color=INK, line=1.0)
    for chunk, sz, bold, col in (
        ("本次活动共回收有效问卷 ", 7.4, False, INK),
        ("{{测评人数}}", 8.2, True, BLACK),
        (" 份，总得分 ", 7.4, False, INK),
        ("{{总得分}}", 8.2, True, BLACK),
        ("，平均分 ", 7.4, False, INK),
        ("{{平均分}}", 8.2, True, BLACK),
        (" 分，评定等级为 ", 7.4, False, INK),
        ("【{{评定等级}}】", 8.2, True, BLACK),
        ("；{{图述}}。主管/复核意见详见上方「二、主观意见与建议摘要」。", 7.2, False, MUTED),
    ):
        r = p.add_run(chunk)
        _set_run_font(r, sz, bold=bold, color=col)
    no_split(t)

    # 归档签字栏
    text(
        doc,
        "制表人：__________________　　　复核人：__________________　　　日期：{{年月日}}",
        size=7.8, color=INK, align=WD_ALIGN_PARAGRAPH.CENTER, before=6, after=0, line=1.0,
    )


def hidden_table(doc) -> None:
    """隐藏取数行：供 06 总结报告通过 markdown 解析「平均得分 / 回收问卷份数」。"""
    table = doc.add_table(rows=2, cols=5)
    table_borders(table)
    fix_layout(table, [3.0, 3.0, 4.0, 3.0, 5.4])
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
            set_cell_margins(cell, top=0, bottom=0, left=0.04, right=0.04)
            text(cell, value, size=1, color=WHITE, after=0, line=0.9)
    # 删掉表格后的尾随空段，防止撑出第二页
    trailer = table._tbl.getnext()
    if trailer is not None and trailer.tag == qn("w:p"):
        trailer.getparent().remove(trailer)


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------

def build(out: Path, logo: Path | None = None) -> Path:
    """生成 05《满意度测评汇总表》纯黑白 A4 单页模板（logo 参数保留仅为兼容）。"""
    _ = logo
    doc = Document()
    section = doc.sections[0]
    section.page_width, section.page_height = Cm(21.0), Cm(29.7)
    section.top_margin = Cm(0.75)
    section.bottom_margin = Cm(0.60)
    section.left_margin = section.right_margin = Cm(1.2)
    section.header_distance = Cm(0.32)
    section.footer_distance = Cm(0.30)

    normal = doc.styles["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(8.0)
    normal.element.rPr.rFonts.set(qn("w:eastAsia"), FONT)

    header_and_footer(doc)
    hero(doc)
    basic_info(doc)
    opinion_summary_box(doc)
    kpi_summary(doc)
    distribution_tables(doc)
    dimension_and_gains_tables(doc)
    detail_table(doc)
    conclusion_and_signoff(doc)
    hidden_table(doc)

    out.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out))
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成满意度测评汇总表模板（黑白 A4 单页）")
    parser.add_argument("--out", required=True, help="输出 docx 路径")
    parser.add_argument("--logo", default=None, help="保留兼容（不再绘制 LOGO）")
    args = parser.parse_args(argv)
    print(build(Path(args.out).expanduser(),
                Path(args.logo).expanduser() if args.logo else None))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
