#!/usr/bin/env python3
"""模板填充引擎：模板 + 数据 → 填好的 docx / xlsx。

技术要点与 scripts/mark_placeholders.py 保持一致，避免重复踩坑：

1. 段落按「拼接后的整段文本」做替换，再整段重写。Word 常把一句话拆成
   多个 run，逐 run 替换必然漏；整段重写还能保住首个 run 的字体格式。
2. 表格按 w:tc 物理单元格遍历，不用 row.cells（合并单元格会被映射成同一
   对象，导致同一格被填多次）。
3. 页眉 / 页脚覆盖 default、first-page、even-page 三种变体，并顺带处理
   页眉页脚里的表格。
4. 含图片 / 水印 / OLE 对象的 run 原样保留，否则页眉 logo 会被删掉。

填充规则：
- data 里没有的占位符：原样留在文件里，记入 missing，不抛错
- data 里值为 None 或空串：替换成空串（清空该格），计入 filled
- 带序号占位符 {{字段_N}}：先找 data["字段_N"]，再找 data["字段"]；
  data["字段"] 是列表时取第 N 项，超出长度填空，是标量时所有序号同值
- 输出永远写到 dst，模板文件不会被原地修改
"""
from __future__ import annotations

import copy
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path

import openpyxl
from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.image.image import Image as _DocxImage
from docx.oxml.ns import qn
from docx.shared import Cm
from docx.table import _Cell
from lxml import etree

PLACEHOLDER_RE = re.compile(r"\{\{([^{}]+)\}\}")
# 带行号的占位符：{{字段_12}} → ("字段", 12)
INDEXED_KEY_RE = re.compile(r"^(.*)_(\d+)$")


# --------------------------------------------------------------------------
# docx 基础操作（与 mark_placeholders.py 同源）
# --------------------------------------------------------------------------

def _run_has_object(run) -> bool:
    """run 里是否嵌了图片 / 水印 / OLE 对象 / 独立制表符（不能随文本一起删）。

    纯 <w:tab/> run 用于页眉右对齐等排版，不能被 _rewrite_para 当成文本 run 合并，
    否则会吞掉紧随其后的文本 run 的字体/字号格式。
    """
    has_tab = False
    has_text = False
    for child in run._element.iter():
        if child.tag.endswith(("}drawing", "}pict", "}object", "}AlternateContent")):
            return True
        if child.tag.endswith("}tab"):
            has_tab = True
        elif child.tag.endswith("}t") and child.text:
            has_text = True
    return has_tab and not has_text


def _rewrite_para(para, text: str) -> None:
    """整段重写段落文本，保留首个纯文本 run 的格式，其余纯文本 run 删除。

    含 drawing / pict / object 的 run 原样保留，避免删掉页眉 logo。
    """
    runs = para.runs
    if not runs:
        para.add_run(text)
        return

    target = next((r for r in runs if not _run_has_object(r)), None)
    if target is None:
        para.add_run(text)
        return

    # 独立 <w:tab/> run 被原样保留，但 para.text 会把每个 <w:tab/> 序列化成 '\t'；
    # 写回 target.text 前去掉等量前导 '\t'，避免重复写入制表符。
    leading_tabs = 0
    for run in runs:
        if run._element is target._element:
            break
        if _run_has_object(run):
            leading_tabs += len(run._element.findall(qn("w:tab")))
    while leading_tabs > 0 and text.startswith("\t"):
        text = text[1:]
        leading_tabs -= 1

    target.text = text
    for run in runs:
        if run._element is target._element:
            continue
        if _run_has_object(run):
            continue
        run._element.getparent().remove(run._element)


# --------------------------------------------------------------------------
# 占位符替换
# --------------------------------------------------------------------------

def _to_text(value) -> str:
    """填充值转字符串：None → 空串，整数值的浮点去掉 .0，列表用顿号连接。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (list, tuple)):
        # 无序号占位符碰到列表时合并成一行，避免把 Python 列表原样写进文档
        return "、".join(_to_text(item) for item in value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


# 社工领域同义词组：精确 key 未命中时按同义词归一化兜底匹配
FIELD_SYNONYMS: tuple[tuple[str, ...], ...] = (
    ("活动名称", "活动主题", "主题", "活动标题"),
    ("活动时间", "开展时间", "举办时间", "活动日期", "开展日期"),
    ("活动地点", "开展地点", "举办地点", "地点"),
    ("参与人数", "服务人次", "参加人数", "实际人数", "人数", "预计人数", "预计参与人数"),
    ("预算总额", "经费预算", "预算金额", "活动预算", "预算"),
    ("决算金额", "实际支出", "合计金额", "决算合计"),
    ("执行机构", "承接机构", "承办单位", "执行单位"),
    ("项目名称", "项目标题", "项目全称"),
    ("项目负责人", "负责人"),
    ("项目社工", "执行社工", "负责社工", "社工"),
    ("服务对象", "参与对象", "活动对象"),
    ("立项社区", "所属社区", "社区"),
)

_SYNONYM_MAP: dict[str, tuple[str, ...]] = {}
for _grp in FIELD_SYNONYMS:
    for _term in _grp:
        _SYNONYM_MAP[_term] = _grp

# 安全兼容多语法占位符：仅在内部 key 命中 data（含同义词）时替换，不误伤普通正文括号
ALT_PLACEHOLDER_RE = re.compile(r"【([^【】\n]{1,24})】|\[([^\[\]\n]{1,24})\]|__([^_\s\n]{1,24})__")


def _lookup_with_synonyms(key: str, data: dict) -> tuple[bool, object]:
    if key in data:
        return True, data[key]
    for alt in _SYNONYM_MAP.get(key, ()):
        if alt in data:
            return True, data[alt]
    return False, None


def _lookup(key: str, data: dict) -> tuple[bool, object]:
    """按序号取值：先精确 key，再同义词，再退回无序号 key（含同义词）。"""
    found, val = _lookup_with_synonyms(key, data)
    if found:
        return True, val

    match = INDEXED_KEY_RE.match(key)
    if not match:
        return False, None

    base, seq = match.group(1), int(match.group(2))
    found_base, value = _lookup_with_synonyms(base, data)
    if not found_base:
        return False, None

    if isinstance(value, (list, tuple)):
        if 1 <= seq <= len(value):
            return True, value[seq - 1]
        return True, ""
    return True, value


def _substitute(text: str, data: dict, acc: dict) -> str:
    """把 text 里的 {{字段}} / {{字段_N}} 换成 data 里的值，统计 filled / missing。"""

    def repl(match: re.Match) -> str:
        key = match.group(1).strip()
        found, value = _lookup(key, data)
        if found:
            acc["filled"] += 1
            return _to_text(value)
        acc["missing"].add(key)
        # 缺字段：清空占位符，不原样留在成品里（2026-11-23 用户要求）。
        # 用户拿到的必须是能直接用的文档，不该出现 {{环节阶段_1}} 这种残骸。
        # 缺了哪些仍然通过返回值的 missing 告诉调用方。
        return ""

    out = PLACEHOLDER_RE.sub(repl, text)

    def alt_repl(match: re.Match) -> str:
        raw_key = (match.group(1) or match.group(2) or match.group(3) or "").strip()
        if not raw_key:
            return match.group(0)
        found, value = _lookup(raw_key, data)
        if not found:
            return match.group(0)  # 非已知字段的普通括号原样保留
        acc["filled"] += 1
        return _to_text(value)

    if any(ch in out for ch in ("【", "[", "__")):
        out = ALT_PLACEHOLDER_RE.sub(alt_repl, out)

    if "{{" in out or "}}" in out:
        out = out.replace("{{", "").replace("}}", "")
    return out


def _placeholder_key(text: str) -> str | None:
    """整段只有一个占位符时返回该 key（{{图注_1}} → 图注_1），否则 None。

    只有「整段就是占位符」的段落才插图，避免把图片塞进正文中间。
    """
    match = PLACEHOLDER_RE.fullmatch((text or "").strip())
    return match.group(1).strip() if match else None


# 图片显示尺寸上限（宽, 高，单位 cm）。模板旁放 <模板名>.layout.json 可覆盖，
# 用来把图片排成「一页 6 张 / 4 张」这类网格，不用改代码。
DEFAULT_IMAGE_LIMITS = {
    "body_w_cm": 12.0, "body_h_cm": 9.0,
    "cell_w_cm": 6.5, "cell_h_cm": 8.0,
}


def _load_image_limits(src: Path) -> dict:
    """读模板旁的 <stem>.layout.json；没有或写坏就退回默认值。"""
    limits = dict(DEFAULT_IMAGE_LIMITS)
    cfg = Path(src).with_name(Path(src).stem + ".layout.json")
    if cfg.is_file():
        try:
            data = json.loads(cfg.read_text(encoding="utf-8"))
            for key in limits:
                value = data.get(key)
                if isinstance(value, (int, float)) and value > 0:
                    limits[key] = float(value)
        except (OSError, ValueError):      # noqa: BLE001 —— 配置坏了不能拖垮出件
            pass
    return limits


def _fit_width(image: Path, max_w: float, max_h: float) -> float:
    """按原图长宽比算显示宽度：宽度不超 max_w、高度不超 max_h。

    手机竖拍的 3:4 照片按 12cm 宽算会有 16cm 高，8 张就把简报撑到 10 页
    （2026-12-10 实测），所以还要限高。
    """
    try:
        info = _DocxImage.from_file(str(image))
        ratio = info.px_width / info.px_height
    except Exception:      # noqa: BLE001 —— 读不出尺寸就退回满宽
        return max_w
    width = float(max_w)
    if ratio > 0 and width / ratio > max_h:
        width = max_h * ratio
    return width


def _insert_image(para, image: Path, caption: str = "",
                  width_cm: float | None = None,
                  limits: dict | None = None) -> bool:
    """把段落内容替换成「图片 +（可选）图注」，居中，等比缩放。

    width_cm 不传时按位置自适应：正文里最宽 12cm、最高 9cm；
    表格单元格里最宽 6.5cm、最高 8cm（监督记录的活动图片格实测 6.8cm 宽，
    12cm 会撑破版面）。
    图片文件不存在或损坏返回 False，调用方退化成只填文字。
    """
    image = Path(image)
    if not image.is_file():
        return False
    limits = limits or DEFAULT_IMAGE_LIMITS
    if width_cm is None:
        in_cell = bool(para._element.xpath("./ancestor::w:tc"))
        if in_cell:
            max_w, max_h = limits["cell_w_cm"], limits["cell_h_cm"]
        else:
            max_w, max_h = limits["body_w_cm"], limits["body_h_cm"]
        width_cm = _fit_width(image, max_w, max_h)
    # 先删纯文本 run（保留 drawing/pict/object，避免误删模板自带元素）
    # 删之前留一份 rPr：图片和图注都沿用它，保证图注字体字号跟模板一致。
    run_rpr = None
    for run in list(para.runs):
        if _run_has_object(run):
            continue
        if run_rpr is None and run._element.rPr is not None:
            run_rpr = copy.deepcopy(run._element.rPr)
        run._element.getparent().remove(run._element)
    try:
        pic_run = para.add_run()
        if run_rpr is not None:
            pic_run._element.insert(0, copy.deepcopy(run_rpr))
        img_to_embed = _maybe_exif_transpose(image)
        pic_run.add_picture(str(img_to_embed), width=Cm(width_cm))
        if img_to_embed != image:
            try:
                img_to_embed.unlink(missing_ok=True)
            except OSError:
                pass
    except Exception:      # noqa: BLE001 —— 图片损坏/格式不支持时不能拖垮整篇
        return False
    para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    if caption:
        cap_run = para.add_run()
        if run_rpr is not None:
            cap_run._element.insert(0, copy.deepcopy(run_rpr))
        cap_run.add_break()
        cap_run.add_text(caption)
    return True


def _fill_para(para, data: dict, acc: dict,
               images: dict | None = None) -> bool:
    """填充单个段落；没有占位符的段落直接跳过，保证幂等。

    images 非空且本段整段是一个占位符、该 key 在 images 里时，改为插图：
    - images[key] 是图片路径 → 插图片，图注取 data[key]
    - images[key] 是 None      → 不插图，退化成普通文本替换

    返回 True 表示「这一段原本有内容，填完变空了」——调用方据此删掉空段，
    模板自带的空行不动。
    """
    text = para.text
    if "{{" not in text and "【" not in text and "[" not in text and "__" not in text:
        return False
    if images:
        key = _placeholder_key(text)
        if key and key in images and images[key]:
            found, cap_val = _lookup(key, data)
            caption = _to_text(cap_val) if found else ""
            if _insert_image(para, images[key], caption,
                             limits=acc.get("limits")):
                acc["filled"] += 1
                return False
    new = _substitute(text, data, acc)
    if new != text:
        _rewrite_para(para, new)
    return not new.strip()


def _row_has_placeholder(row) -> bool:
    """行内任意单元格（含段落）是否包含 {{...}} 占位符。"""
    for tc in row._tr.tc_lst:
        for t in tc.iter(qn("w:t")):
            if t.text and "{{" in t.text:
                return True
        # 兼容被 Word 拆成多个 run 的 {{...}}
        txt = "".join(t.text or "" for t in tc.iter(qn("w:t")))
        if "{{" in txt:
            return True
    return False


def _row_can_prune(row) -> bool:
    """判断填充后的行是否为空数据行（可安全删除）。

    安全护栏：
    - 有纵向合并 (w:vMerge) 不删，避免破坏合并结构
    - 有图片 / 绘图 / OLE 对象 / 嵌套表格不删
    - 任一单元格仍有非空白文本（如表头、「合计（元）：」等）不删
    """
    tr = row._tr
    for tc in tr.tc_lst:
        tcPr = tc.find(qn("w:tcPr"))
        if tcPr is not None and tcPr.find(qn("w:vMerge")) is not None:
            return False
        if tc.findall(".//" + qn("w:tbl")):
            return False
        for tag in ("w:drawing", "w:pict", "w:object", "w:AlternateContent"):
            if tc.findall(".//" + qn(tag)):
                return False
        txt = "".join(t.text or "" for t in tc.iter(qn("w:t"))).strip()
        if txt:
            return False
    return True


def _fill_table(table, data: dict, acc: dict,
                images: dict | None = None, *,
                prune_empty_rows: bool = True) -> None:
    """填充一张表的所有物理单元格，并递归处理单元格里的嵌套表格。

    prune_empty_rows=True 时，若某行「原本含 {{...}} 占位符、填充后全空且无图片/纵向合并」，
    自动移除该空数据行，避免计划书安排表/物资表留下多余空白行。
    """
    _expand_docx_table_rows(table, data)
    to_remove = []
    for row in list(table.rows):
        had_ph = _row_has_placeholder(row)
        for tc in row._tr.tc_lst:
            cell = _Cell(tc, table)
            for para in cell.paragraphs:
                _fill_para(para, data, acc, images)
            for inner in cell.tables:
                _fill_table(inner, data, acc, images,
                            prune_empty_rows=prune_empty_rows)
        if prune_empty_rows and had_ph and _row_can_prune(row):
            to_remove.append(row._tr)

    for tr in to_remove:
        parent = tr.getparent()
        if parent is not None:
            parent.remove(tr)


def _fill_story(part, data: dict, acc: dict,
                images: dict | None = None) -> None:
    """填充页眉 / 页脚这类 story：段落 + 表格。"""
    for para in part.paragraphs:
        _fill_para(para, data, acc, images)
    for table in part.tables:
        _fill_table(table, data, acc, images)


def _all_headers_footers(doc):
    """收集全部节的页眉页脚（默认 / 首页 / 偶数页），跳过未定义的。"""
    for section in doc.sections:
        for part in (
            section.header, section.first_page_header, section.even_page_header,
            section.footer, section.first_page_footer, section.even_page_footer,
        ):
            # is_linked_to_previous 为真说明本节没定义，读取不会创建 part
            if part.is_linked_to_previous:
                continue
            yield part


# --------------------------------------------------------------------------
# 对外接口
# --------------------------------------------------------------------------

def _usable(data: dict) -> dict:
    """丢掉以 _ 开头的内部键（如 llm.write 附带的 _check / _rewrites）。

    这些键是给调用方看的元信息，不该被当成占位符值渲染进文档。
    """
    return {key: value for key, value in (data or {}).items()
            if not str(key).startswith("_")}


def _prune_emptied(paras: list) -> int:
    """删掉「填完变空」的段落，返回删除数量。

    只删**本来有占位符、替换后空了**的段落；模板自带的空行不动。
    有图片 / 分页符 / 分节符的保留，否则会改版式。
    """
    removed = 0
    for para in paras:
        p = para._p
        if p.getparent() is None:
            continue
        if p.findall('.//' + qn('w:drawing')) or p.findall('.//' + qn('w:pict')) \
                or p.findall('.//' + qn('w:object')):
            continue
        if p.findall('.//' + qn('w:br')):
            continue
        p.getparent().remove(p)
        removed += 1
    return removed


def render_docx(src: Path, dst: Path, data: dict, *,
                images: dict | None = None) -> dict:
    """读 docx 模板，替换 {{字段}} 后写到 dst。

    覆盖正文段落、所有表格单元格、所有节的页眉页脚。
    images 传入 {占位符名: 图片路径或 None} 时，整段是该占位符的段落改为插图，
    图注取同名 data 值（简报 {{图注_1}}、监督记录 {{活动图片_1}} 等）。
    返回 {"filled": int, "missing": list[str]}。
    """
    src, dst = Path(src), Path(dst)
    data = _usable(data)
    images = {str(k): v for k, v in (images or {}).items()}
    doc = Document(str(src))
    acc: dict = {"filled": 0, "missing": set(),
                 "limits": _load_image_limits(src)}

    emptied = [para for para in doc.paragraphs
               if _fill_para(para, data, acc, images)]
    for table in doc.tables:
        _fill_table(table, data, acc, images)
    for part in _all_headers_footers(doc):
        _fill_story(part, data, acc, images)
    _prune_emptied(emptied)

    if acc["filled"] == 0 and not acc["missing"]:
        _autofill_docx_blank_tables(doc, data, acc)
    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(dst))
    sanitize_docx_ooxml(dst)
    return {"filled": acc["filled"], "missing": sorted(acc["missing"])}


# --------------------------------------------------------------------------
# OOXML 完整性修复（防 ns0/ns1/ns2、Ignorable 缺声明、XSD 子元素乱序）
# --------------------------------------------------------------------------

_BAD_NS_PREFIX_RE = re.compile(r"^ns\d+$")
_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W_PREFIX = f"{{{_W_NS}}}"
_MC_IGNORABLE_ATTR = (
    "{http://schemas.openxmlformats.org/markup-compatibility/2006}Ignorable"
)

# Word 标准 OOXML 命名空间前缀表（用于还原 ElementTree 改写出的 ns1/ns2 与补齐 mc:Ignorable）
_STANDARD_OOXML_NS: dict[str, str] = {
    "wpc": "http://schemas.microsoft.com/office/word/2010/wordprocessingCanvas",
    "cx": "http://schemas.microsoft.com/office/drawing/2014/chartex",
    "cx1": "http://schemas.microsoft.com/office/drawing/2015/9/8/chartex",
    "cx2": "http://schemas.microsoft.com/office/drawing/2015/10/21/chartex",
    "cx3": "http://schemas.microsoft.com/office/drawing/2016/5/9/chartex",
    "cx4": "http://schemas.microsoft.com/office/drawing/2016/5/10/chartex",
    "cx5": "http://schemas.microsoft.com/office/drawing/2016/5/11/chartex",
    "cx6": "http://schemas.microsoft.com/office/drawing/2016/5/12/chartex",
    "cx7": "http://schemas.microsoft.com/office/drawing/2016/5/13/chartex",
    "cx8": "http://schemas.microsoft.com/office/drawing/2016/5/14/chartex",
    "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
    "aink": "http://schemas.microsoft.com/office/drawing/2016/ink",
    "am3d": "http://schemas.microsoft.com/office/drawing/2017/model3d",
    "o": "urn:schemas-microsoft-com:office:office",
    "oel": "http://schemas.microsoft.com/office/2019/extlst",
    "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "v": "urn:schemas-microsoft-com:vml",
    "wp14": "http://schemas.microsoft.com/office/word/2010/wordprocessingDrawing",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "w10": "urn:schemas-microsoft-com:office:word",
    "w": _W_NS,
    "w14": "http://schemas.microsoft.com/office/word/2010/wordml",
    "w15": "http://schemas.microsoft.com/office/word/2012/wordml",
    "w16cex": "http://schemas.microsoft.com/office/word/2018/wordml/cex",
    "w16cid": "http://schemas.microsoft.com/office/word/2016/wordml/cid",
    "w16": "http://schemas.microsoft.com/office/word/2018/wordml",
    "w16du": "http://schemas.microsoft.com/office/word/2023/wordml/word16du",
    "w16sdtdh": "http://schemas.microsoft.com/office/word/2020/wordml/sdtdatahash",
    "w16sdtfl": "http://schemas.microsoft.com/office/word/2024/wordml/sdtformatlock",
    "w16se": "http://schemas.microsoft.com/office/word/2015/wordml/symex",
    "wpg": "http://schemas.microsoft.com/office/word/2010/wordprocessingGroup",
    "wpi": "http://schemas.microsoft.com/office/word/2010/wordprocessingInk",
    "wne": "http://schemas.microsoft.com/office/word/2006/wordml",
    "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
}
_STANDARD_OOXML_PREFIX_BY_URI: dict[str, str] = {
    uri: prefix for prefix, uri in _STANDARD_OOXML_NS.items()
}

# ECMA-376 CT_TcBorders / CT_PPr 规定的 xsd:sequence 顺序
_TC_BORDERS_ORDER: dict[str, int] = {
    name: idx for idx, name in enumerate((
        "top", "left", "start", "bottom", "right", "end",
        "insideH", "insideV", "tl2br", "tr2bl",
    ))
}
_PPR_ORDER: dict[str, int] = {
    name: idx for idx, name in enumerate((
        "pStyle", "keepNext", "keepLines", "pageBreakBefore", "framePr",
        "widowControl", "numPr", "suppressLineNumbers", "pBdr", "shd",
        "tabs", "suppressAutoHyphens", "kinsoku", "wordWrap", "overflowPunct",
        "topLinePunct", "autoSpaceDE", "autoSpaceDN", "bidi", "adjustRightInd",
        "snapToGrid", "spacing", "ind", "contextualSpacing", "mirrorIndents",
        "suppressOverlap", "jc", "textDirection", "textAlignment",
        "textboxTightWrap", "outlineLvl", "divId", "cnfStyle", "rPr",
        "sectPr", "pPrChange",
    ))
}
_RPR_ORDER: dict[str, int] = {
    name: idx for idx, name in enumerate((
        "rStyle", "rFonts", "b", "bCs", "i", "iCs", "caps", "smallCaps",
        "strike", "dstrike", "outline", "shadow", "emboss", "imprint",
        "noProof", "snapToGrid", "vanish", "webHidden", "color", "spacing",
        "w", "kern", "position", "sz", "szCs", "highlight", "u", "effect",
        "bdr", "shd", "fitText", "vertAlign", "rtl", "cs", "em", "lang",
        "eastAsianLayout", "specVanish", "oMath", "rPrChange",
    ))
}


def _reorder_sequence_children(parent, order_map: dict[str, int]) -> bool:
    """按 OOXML XSD sequence 顺序重排直接子元素；已合规返回 False。"""
    children = [c for c in parent if isinstance(c.tag, str)]
    if len(children) < 2:
        return False
    keyed = [
        (order_map.get(c.tag[len(_W_PREFIX):], 999)
         if c.tag.startswith(_W_PREFIX) else 998, idx, c)
        for idx, c in enumerate(children)
    ]
    if [k[0] for k in keyed] == sorted(k[0] for k in keyed):
        return False
    keyed.sort(key=lambda item: (item[0], item[1]))
    for _, _, child in keyed:
        parent.remove(child)
    for _, _, child in keyed:
        parent.append(child)
    return True


def _sanitize_xml_bytes(raw: bytes) -> bytes | None:
    """检查并修复单个 OOXML 部件；无需修复时返回 None（保持原字节不变）。"""
    try:
        root = etree.fromstring(raw)
    except etree.XMLSyntaxError:
        return None

    has_bad_ns = any(
        k and _BAD_NS_PREFIX_RE.fullmatch(k)
        for el in root.iter()
        if isinstance(el.tag, str)
        for k in el.nsmap
    )
    ign_val = root.attrib.get(_MC_IGNORABLE_ATTR, "")
    ign_prefixes = ign_val.split() if ign_val else []
    missing_ign = [p for p in ign_prefixes if p not in root.nsmap]

    reordered = False
    for el in root.iter(f"{_W_PREFIX}tcBorders"):
        if _reorder_sequence_children(el, _TC_BORDERS_ORDER):
            reordered = True
    for el in root.iter(f"{_W_PREFIX}pPr"):
        if _reorder_sequence_children(el, _PPR_ORDER):
            reordered = True
    for el in root.iter(f"{_W_PREFIX}rPr"):
        if _reorder_sequence_children(el, _RPR_ORDER):
            reordered = True

    if not has_bad_ns and not missing_ign and not reordered:
        return None

    target_root = root
    if has_bad_ns or missing_ign:
        target_nsmap: dict[str | None, str] = {}
        # 1. 保留现有合法前缀，同时把 ns0/ns1/... 映射回标准 OOXML 前缀
        for el in root.iter():
            if not isinstance(el.tag, str):
                continue
            for prefix, uri in el.nsmap.items():
                if prefix is None:
                    if el is root:
                        target_nsmap.setdefault(None, uri)
                    continue
                if _BAD_NS_PREFIX_RE.fullmatch(prefix):
                    canonical = _STANDARD_OOXML_PREFIX_BY_URI.get(uri)
                    if canonical:
                        target_nsmap.setdefault(canonical, uri)
                    else:
                        target_nsmap.setdefault(prefix, uri)
                elif el is root:
                    target_nsmap.setdefault(prefix, uri)

        # 2. 补齐 mc:Ignorable 引用的命名空间声明；彻底未知的从 Ignorable 移除
        kept_ign: list[str] = []
        for p in ign_prefixes:
            if p in target_nsmap:
                kept_ign.append(p)
            elif p in _STANDARD_OOXML_NS:
                target_nsmap[p] = _STANDARD_OOXML_NS[p]
                kept_ign.append(p)

        new_attrib = dict(root.attrib)
        if ign_val:
            if kept_ign:
                new_attrib[_MC_IGNORABLE_ATTR] = " ".join(kept_ign)
            else:
                new_attrib.pop(_MC_IGNORABLE_ATTR, None)

        new_root = etree.Element(root.tag, attrib=new_attrib, nsmap=target_nsmap)
        new_root.text = root.text
        new_root.tail = root.tail
        for child in list(root):
            new_root.append(child)
        etree.cleanup_namespaces(
            new_root,
            top_nsmap={k: v for k, v in target_nsmap.items() if k is not None},
            keep_ns_prefixes=[k for k in target_nsmap if k is not None],
        )
        target_root = new_root

    return etree.tostring(
        target_root,
        xml_declaration=True,
        encoding="UTF-8",
        standalone=True,
    )


def sanitize_docx_ooxml(path: Path) -> list[str]:
    """扫描并原地修复 docx 中损坏的 OOXML 部件，返回被修复的部件名列表。

    若全部部件均已合规，不重写原文件，返回空列表。
    """
    path = Path(path)
    patched: dict[str, bytes] = {}
    with zipfile.ZipFile(path, "r") as zin:
        for info in zin.infolist():
            if not info.filename.endswith(".xml"):
                continue
            fixed = _sanitize_xml_bytes(zin.read(info.filename))
            if fixed is not None:
                patched[info.filename] = fixed

    if not patched:
        return []

    fd, tmp_name = tempfile.mkstemp(
        prefix=".ooxml-fix-", suffix=".docx", dir=str(path.parent)
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        with zipfile.ZipFile(path, "r") as zin, zipfile.ZipFile(
            tmp_path, "w", compression=zipfile.ZIP_DEFLATED
        ) as zout:
            for info in zin.infolist():
                data = patched.get(info.filename)
                if data is None:
                    zout.writestr(info, zin.read(info.filename))
                else:
                    new_info = zipfile.ZipInfo(
                        filename=info.filename, date_time=info.date_time
                    )
                    new_info.compress_type = info.compress_type or zipfile.ZIP_DEFLATED
                    zout.writestr(new_info, data)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return sorted(patched.keys())


def _xlsx_anchor_cell(sheet, row_idx: int, col_idx: int):
    """若目标格属于合并单元格从属格，自动重定向到左上角主格，避免 MergedCell read-only 错误。"""
    for mr in sheet.merged_cells.ranges:
        if mr.min_row <= row_idx <= mr.max_row and mr.min_col <= col_idx <= mr.max_col:
            return sheet.cell(row=mr.min_row, column=mr.min_col)
    return sheet.cell(row=row_idx, column=col_idx)


def _rewrite_sum_formulas_after_insert(sheet, template_row: int, extra_rows: int) -> None:
    """动态插入行后，自动顺延下方 SUM(X5:X10) 等区间公式的结束行号。"""
    if extra_rows <= 0:
        return
    range_re = re.compile(r"([A-Z]{1,3})(\d+):([A-Z]{1,3})(\d+)")
    new_end_base = template_row + extra_rows

    def _shift(m: re.Match) -> str:
        c1, r1, c2, r2 = m.group(1), int(m.group(2)), m.group(3), int(m.group(4))
        if r1 <= template_row <= r2:
            return f"{c1}{r1}:{c2}{r2 + extra_rows}"
        if r1 > template_row:
            return f"{c1}{r1 + extra_rows}:{c2}{r2 + extra_rows}"
        return m.group(0)

    for row in sheet.iter_rows(min_row=new_end_base + 1):
        for cell in row:
            if isinstance(cell.value, str) and cell.value.startswith("="):
                updated = range_re.sub(_shift, cell.value)
                if updated != cell.value:
                    cell.value = updated


def _expand_xlsx_rows(sheet, data: dict) -> None:
    """检测 xlsx 里的带序号占位符行（如 {{明细_1}}），当列表长度超出模板行时自动插行并保样式。"""
    indexed_rows: dict[int, list[str]] = {}
    for r_idx in range(1, sheet.max_row + 1):
        keys: list[str] = []
        for c_idx in range(1, sheet.max_column + 1):
            val = sheet.cell(row=r_idx, column=c_idx).value
            if isinstance(val, str) and "{{" in val:
                for m in PLACEHOLDER_RE.finditer(val):
                    mk = INDEXED_KEY_RE.match(m.group(1).strip())
                    if mk:
                        keys.append(mk.group(1))
        if keys:
            indexed_rows[r_idx] = keys
    if not indexed_rows:
        return

    # 按 base 分组找最大模板序号与最后模板行
    base_max_seq: dict[str, tuple[int, int]] = {}
    for r_idx in sorted(indexed_rows):
        for c_idx in range(1, sheet.max_column + 1):
            val = sheet.cell(row=r_idx, column=c_idx).value
            if not isinstance(val, str):
                continue
            for m in PLACEHOLDER_RE.finditer(val):
                mk = INDEXED_KEY_RE.match(m.group(1).strip())
                if mk:
                    base, seq = mk.group(1), int(mk.group(2))
                    prev_seq, _prev_r = base_max_seq.get(base, (0, 0))
                    if seq >= prev_seq:
                        base_max_seq[base] = (seq, r_idx)

    needed_by_row: dict[int, tuple[int, int]] = {}  # tpl_row -> (max_seq, extra)
    for base, (max_seq, tpl_r) in base_max_seq.items():
        found, v = _lookup_with_synonyms(base, data)
        if found and isinstance(v, (list, tuple)) and len(v) > max_seq:
            extra = len(v) - max_seq
            prev_s, prev_e = needed_by_row.get(tpl_r, (max_seq, 0))
            needed_by_row[tpl_r] = (max(prev_s, max_seq), max(prev_e, extra))

    # 从下往上插行，避免行号偏移相互干扰
    for tpl_r in sorted(needed_by_row, reverse=True):
        max_seq, extra = needed_by_row[tpl_r]
        sheet.insert_rows(tpl_r + 1, amount=extra)
        src_height = sheet.row_dimensions[tpl_r].height
        for offset in range(1, extra + 1):
            new_r = tpl_r + offset
            if src_height is not None:
                sheet.row_dimensions[new_r].height = src_height
            for c_idx in range(1, sheet.max_column + 1):
                src_cell = sheet.cell(row=tpl_r, column=c_idx)
                dst_cell = sheet.cell(row=new_r, column=c_idx)
                if src_cell.has_style:
                    dst_cell.font = copy.copy(src_cell.font)
                    dst_cell.fill = copy.copy(src_cell.fill)
                    dst_cell.border = copy.copy(src_cell.border)
                    dst_cell.alignment = copy.copy(src_cell.alignment)
                    dst_cell.number_format = src_cell.number_format
                val = src_cell.value
                if isinstance(val, str) and "{{" in val:
                    def _bump(m: re.Match, off: int = offset) -> str:
                        inner = m.group(1).strip()
                        mk = INDEXED_KEY_RE.match(inner)
                        if mk:
                            return "{{" + f"{mk.group(1)}_{int(mk.group(2)) + off}" + "}}"
                        return m.group(0)
                    dst_cell.value = PLACEHOLDER_RE.sub(_bump, val)
        _rewrite_sum_formulas_after_insert(sheet, tpl_r, extra)


def _autofill_xlsx_blank_labels(sheet, data: dict, acc: dict) -> None:
    """无占位符空白表自愈填格：扫描标签格右侧空单元格并按同义词写入。"""
    for r_idx in range(1, sheet.max_row + 1):
        for c_idx in range(1, sheet.max_column):
            raw = sheet.cell(row=r_idx, column=c_idx).value
            if not isinstance(raw, str):
                continue
            label = raw.strip().rstrip("：:").strip()
            if not label or len(label) > 16:
                continue
            found, val = _lookup_with_synonyms(label, data)
            if not found:
                continue
            target = _xlsx_anchor_cell(sheet, r_idx, c_idx + 1)
            if target.value in (None, ""):
                target.value = _to_text(val)
                acc["filled"] += 1


def render_xlsx(src: Path, dst: Path, data: dict) -> dict:
    """读 xlsx 模板，自愈处理合并单元格/多语法占位符/动态扩行公式保护/空白表填格后写到 dst。"""
    src, dst = Path(src), Path(dst)
    data = _usable(data)
    workbook = openpyxl.load_workbook(str(src))
    acc: dict = {"filled": 0, "missing": set()}
    saw_placeholder = False

    for sheet in workbook.worksheets:
        _expand_xlsx_rows(sheet, data)
        for r_idx in range(1, sheet.max_row + 1):
            for c_idx in range(1, sheet.max_column + 1):
                raw_cell = sheet.cell(row=r_idx, column=c_idx)
                value = raw_cell.value
                if not isinstance(value, str):
                    continue
                if not any(tok in value for tok in ("{{", "【", "[", "__")):
                    continue
                if "{{" in value:
                    saw_placeholder = True
                new = _substitute(value, data, acc)
                if new != value:
                    target = _xlsx_anchor_cell(sheet, r_idx, c_idx)
                    target.value = new

    if not saw_placeholder and acc["filled"] == 0:
        for sheet in workbook.worksheets:
            _autofill_xlsx_blank_labels(sheet, data, acc)

    dst.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(str(dst))
    workbook.close()
    return {"filled": acc["filled"], "missing": sorted(acc["missing"])}


def render(src: Path, dst: Path, data: dict, *,
           images: dict | None = None) -> dict:
    """按后缀分发到 render_docx / render_xlsx（自动静默转换 .doc/.xls 老格式）。"""
    path = ensure_ooxml_template(Path(src))
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return render_docx(path, dst, data, images=images)
    if suffix == ".xlsx":
        return render_xlsx(path, dst, data)
    raise ValueError(f"不支持的模板格式：{Path(src).name}")


def _scan_table(table, scan_text) -> None:
    """递归扫描表格（含单元格内嵌套表格）里的占位符。"""
    for row in table.rows:
        for tc in row._tr.tc_lst:
            cell = _Cell(tc, table)
            for para in cell.paragraphs:
                scan_text(para.text)
            for inner in cell.tables:
                _scan_table(inner, scan_text)


def scan_placeholders(src: Path) -> list[str]:
    """列出模板里所有占位符（含花括号，去重排序）。docx / xlsx 都支持。

    例：["{{合计金额}}", "{{活动名称}}", "{{项目名称}}"]
    """
    src = Path(src)
    found: set[str] = set()

    def scan_text(text: str) -> None:
        for match in PLACEHOLDER_RE.finditer(text or ""):
            found.add(match.group(0))

    if src.suffix.lower() == ".docx":
        doc = Document(str(src))
        for para in doc.paragraphs:
            scan_text(para.text)
        for table in doc.tables:
            _scan_table(table, scan_text)
        for part in _all_headers_footers(doc):
            for para in part.paragraphs:
                scan_text(para.text)
            for table in part.tables:
                _scan_table(table, scan_text)
    elif src.suffix.lower() == ".xlsx":
        workbook = openpyxl.load_workbook(str(src))
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    if isinstance(cell.value, str):
                        scan_text(cell.value)
        workbook.close()
    else:
        raise ValueError(f"不支持的模板格式：{src.name}")

    return sorted(found)


def unused_data_keys(src: Path, data: dict | None) -> list[str]:
    """返回调用方显式传入的 data 中，模板里不存在对应占位符的 key 列表。

    兼容：
    - 精确占位符 `{{key}}`
    - 列表/标量对应的带序号占位符 `{{key_1}}`
    - 计划书结构化数组 `环节` / `预计困难` / `物资`（会展开成带序号占位符）
    """
    if not isinstance(data, dict) or not data:
        return []
    raw_phs = scan_placeholders(src)
    exact: set[str] = set()
    bases: set[str] = set()
    for ph in raw_phs:
        name = ph[2:-2].strip() if ph.startswith("{{") and ph.endswith("}}") else ph.strip()
        exact.add(name)
        m = INDEXED_KEY_RE.match(name)
        if m:
            bases.add(m.group(1))
    structured = {
        "环节": {"环节阶段", "环节时间", "环节内容", "环节物资", "环节人员", "环节备注",
                 "安排阶段", "安排时间", "安排内容", "安排物资", "安排人员", "安排备注"},
        "预计困难": {"预计困难", "解决方案"},
        "物资": {"物资类别", "物资名称", "物资规格", "物资单价", "物资小计"},
    }
    unused: list[str] = []
    for k in data:
        ks = str(k).strip()
        if not ks or ks.startswith("_"):
            continue
        if ks in exact or ks in bases:
            continue
        if ks in structured and (bases & structured[ks]):
            continue
        # 特殊派生字段：活动简介 → 活动简介_suffix
        if ks == "活动简介" and "活动简介_suffix" in exact:
            continue
        unused.append(ks)
    return sorted(unused)


# --------------------------------------------------------------------------
# v6 自愈增强辅助：EXIF 扶正、docx 动态扩行、空白表填格、老格式转换、预检与成品自检
# --------------------------------------------------------------------------

def _maybe_exif_transpose(image: Path) -> Path:
    """按 EXIF Orientation 自动扶正照片；无旋转信息则直接返回原路径避免重压。"""
    try:
        from PIL import Image, ImageOps
        with Image.open(str(image)) as im:
            exif = im.getexif()
            orient = exif.get(274, 1) if exif else 1
            if not orient or orient == 1:
                return image
            fixed = ImageOps.exif_transpose(im)
            fd, tmp_name = tempfile.mkstemp(prefix=".exif-", suffix=image.suffix or ".jpg")
            os.close(fd)
            tmp_path = Path(tmp_name)
            fixed.save(str(tmp_path))
            return tmp_path
    except Exception:  # noqa: BLE001
        return image


def _expand_docx_table_rows(table, data: dict) -> None:
    """当列表数据条数 > docx 模板带序号行数时，深拷贝模板行 XML 自动扩行保留样式。"""
    base_max: dict[str, tuple[int, object]] = {}
    for row in list(table.rows):
        row_text = "".join(t.text or "" for t in row._tr.iter(qn("w:t")))
        if "{{" not in row_text:
            continue
        for m in PLACEHOLDER_RE.finditer(row_text):
            mk = INDEXED_KEY_RE.match(m.group(1).strip())
            if mk:
                base, seq = mk.group(1), int(mk.group(2))
                prev_s, _ = base_max.get(base, (0, None))
                if seq >= prev_s:
                    base_max[base] = (seq, row._tr)

    if not base_max:
        return

    # 按模板行分组计算需要新增的最大行数
    row_plan: dict[int, tuple[object, int]] = {}
    for base, (max_seq, tr_el) in base_max.items():
        found, v = _lookup_with_synonyms(base, data)
        if found and isinstance(v, (list, tuple)) and len(v) > max_seq:
            extra = len(v) - max_seq
            _, prev_e = row_plan.get(id(tr_el), (tr_el, 0))
            if extra > prev_e:
                row_plan[id(tr_el)] = (tr_el, extra)

    for tr_el, extra in row_plan.values():
        parent = tr_el.getparent()
        if parent is None:
            continue
        idx = list(parent).index(tr_el)
        for offset in range(1, extra + 1):
            cloned = copy.deepcopy(tr_el)
            # 先把整单元格可能拆成多 run 的占位符序号递增
            for tc in cloned.tc_lst:
                for p_el in tc.findall(qn("w:p")):
                    p_text = "".join(t.text or "" for t in p_el.iter(qn("w:t")))
                    if "{{" not in p_text:
                        continue
                    def _bump(m: re.Match, off: int = offset) -> str:
                        mk = INDEXED_KEY_RE.match(m.group(1).strip())
                        if mk:
                            return "{{" + f"{mk.group(1)}_{int(mk.group(2)) + off}" + "}}"
                        return m.group(0)
                    new_text = PLACEHOLDER_RE.sub(_bump, p_text)
                    t_nodes = list(p_el.iter(qn("w:t")))
                    if t_nodes:
                        t_nodes[0].text = new_text
                        for tn in t_nodes[1:]:
                            tn.text = ""
            parent.insert(idx + offset, cloned)


def _autofill_docx_blank_tables(doc, data: dict, acc: dict) -> None:
    """无占位符原生 Word 空白表自愈填格：扫描标签格 → 填充右侧空单元格。"""
    for table in doc.tables:
        for row in table.rows:
            tcs = row._tr.tc_lst
            for i in range(len(tcs) - 1):
                lbl_cell = _Cell(tcs[i], table)
                label = lbl_cell.text.strip().rstrip("：:").strip()
                if not label or len(label) > 16:
                    continue
                found, val = _lookup_with_synonyms(label, data)
                if not found:
                    continue
                val_cell = _Cell(tcs[i + 1], table)
                if not val_cell.text.strip():
                    if val_cell.paragraphs:
                        _rewrite_para(val_cell.paragraphs[0], _to_text(val))
                    else:
                        val_cell.text = _to_text(val)
                    acc["filled"] += 1


def ensure_ooxml_template(src: Path, work_dir: Path | None = None) -> Path:
    """若传入老格式 .doc / .xls，则调用 LibreOffice 静默转换为 .docx / .xlsx。"""
    import shutil
    import subprocess

    src = Path(src)
    suffix = src.suffix.lower()
    if suffix in (".docx", ".xlsx"):
        return src
    target_fmt = {".doc": "docx", ".xls": "xlsx"}.get(suffix)
    if not target_fmt:
        raise ValueError(f"不支持的模板格式：{src.name}")
    soffice = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice:
        raise RuntimeError(f"检测到老格式模板 {src.name}，但宿主机未安装 LibreOffice，请先另存为 .{target_fmt}")
    out_dir = Path(work_dir) if work_dir else Path(tempfile.mkdtemp(prefix=".ooxml-conv-"))
    out_dir.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        [soffice, "--headless", "--convert-to", target_fmt, "--outdir", str(out_dir), str(src)],
        capture_output=True, text=True, timeout=60,
    )
    converted = out_dir / f"{src.stem}.{target_fmt}"
    if proc.returncode != 0 or not converted.is_file():
        raise RuntimeError(f"老格式转换失败（{src.name}）：{(proc.stderr or proc.stdout)[-200:]}")
    return converted


_XLSX_ERR_TOKENS = ("#REF!", "#NAME?", "#VALUE!", "#DIV/0!", "#N/A", "#NUM!")


def validate_filled_file(path: str | Path, *, required_keys: list[str] | None = None) -> dict:
    """成品自检：验证 zip/XML 可打开性、残留占位符、Excel 公式错误。"""
    target = Path(path)
    result: dict = {
        "ok": True,
        "format": target.suffix.lower(),
        "zip_ok": False,
        "leftover_placeholders": [],
        "formula_errors": [],
        "missing_required": list(required_keys or []),
    }
    if not target.is_file():
        result["ok"] = False
        return result
    try:
        with zipfile.ZipFile(str(target), "r") as zf:
            result["zip_ok"] = zf.testzip() is None
    except Exception:
        result["ok"] = False
        return result

    if target.suffix.lower() == ".docx":
        try:
            leftover = scan_placeholders(target)
            result["leftover_placeholders"] = leftover
        except Exception:
            result["ok"] = False
    elif target.suffix.lower() == ".xlsx":
        try:
            wb = openpyxl.load_workbook(str(target), data_only=False)
            errs: list[str] = []
            leftover: list[str] = []
            for ws in wb.worksheets:
                for row in ws.iter_rows():
                    for cell in row:
                        v = cell.value
                        if isinstance(v, str):
                            for m in PLACEHOLDER_RE.finditer(v):
                                leftover.append(m.group(0))
                            if any(tok in v for tok in _XLSX_ERR_TOKENS):
                                errs.append(f"{ws.title}!{cell.coordinate}:{v}")
            wb.close()
            result["leftover_placeholders"] = sorted(set(leftover))
            result["formula_errors"] = errs
        except Exception:
            result["ok"] = False

    if not result["zip_ok"] or result["leftover_placeholders"] or result["formula_errors"] or result["missing_required"]:
        result["ok"] = False
    return result


def inspect_template(src: str | Path, *, known_keys: list[str] | None = None) -> dict:
    """模板一键预检：识别占位符、空白表标签格与同义词自动映射建议。"""
    raw_path = Path(src)
    conv_path = ensure_ooxml_template(raw_path)
    suffix = conv_path.suffix.lower()
    placeholders = scan_placeholders(conv_path)
    blank_labels: list[str] = []
    known = set(known_keys or []) | set(_SYNONYM_MAP.keys())

    if suffix == ".docx":
        doc = Document(str(conv_path))
        for table in doc.tables:
            for row in table.rows:
                tcs = row._tr.tc_lst
                for i in range(len(tcs) - 1):
                    lbl = _Cell(tcs[i], table).text.strip().rstrip("：:").strip()
                    val = _Cell(tcs[i + 1], table).text.strip()
                    if lbl and len(lbl) <= 16 and not val and "{{" not in lbl:
                        blank_labels.append(lbl)
    elif suffix == ".xlsx":
        wb = openpyxl.load_workbook(str(conv_path))
        for ws in wb.worksheets:
            for r_idx in range(1, ws.max_row + 1):
                for c_idx in range(1, ws.max_column):
                    raw = ws.cell(row=r_idx, column=c_idx).value
                    nxt = ws.cell(row=r_idx, column=c_idx + 1).value
                    if isinstance(raw, str):
                        lbl = raw.strip().rstrip("：:").strip()
                        if lbl and len(lbl) <= 16 and nxt in (None, "") and "{{" not in lbl:
                            blank_labels.append(lbl)
        wb.close()

    dedup_labels = sorted(set(blank_labels))
    auto_mappings: dict[str, str] = {}
    for lbl in dedup_labels:
        grp = _SYNONYM_MAP.get(lbl)
        if grp:
            auto_mappings[lbl] = grp[0]
        elif lbl in known:
            auto_mappings[lbl] = lbl

    return {
        "name": raw_path.name,
        "format": raw_path.suffix.lower(),
        "converted_from_legacy": conv_path != raw_path,
        "has_placeholders": bool(placeholders),
        "placeholders": placeholders,
        "blank_labels": dedup_labels,
        "auto_mappings": auto_mappings,
        "suggested_keys": sorted({ph[2:-2].strip() for ph in placeholders} | set(auto_mappings.values())),
    }
