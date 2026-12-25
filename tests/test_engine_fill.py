"""engine P3：模板填充（docx / xlsx）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import openpyxl
import pytest
from docx import Document
from docx.table import _Cell

REPO = Path(__file__).resolve().parent.parent
from engine import fill  # noqa: E402
sys.path.insert(0, str(REPO))


TEMPLATES = Path(os.environ.get("SOCIAL_WORK_TEMPLATES",
                                "/srv/social-work/templates/library/益嘉仁"))
JUE_SUAN = TEMPLATES / "决算表.docx"
BAO_XIAO = TEMPLATES / "报销单.xlsx"

# 只给依赖真实模板的用例加 skip；用 tmp_path 自造文件的用例仍然要跑。
requires_jue_suan = pytest.mark.skipif(
    not JUE_SUAN.is_file(), reason=f"缺少真实模板 {JUE_SUAN}")
requires_bao_xiao = pytest.mark.skipif(
    not BAO_XIAO.is_file(), reason=f"缺少真实模板 {BAO_XIAO}")


def _docx_text(path: Path) -> str:
    """抽取 docx 正文段落 + 表格 + 页眉页脚的全部文本，用于断言。"""
    doc = Document(str(path))
    parts = [p.text for p in doc.paragraphs]
    for table in doc.tables:
        for row in table.rows:
            for tc in row._tr.tc_lst:
                parts += [p.text for p in _Cell(tc, table).paragraphs]
    for section in doc.sections:
        for hf in (section.header, section.first_page_header, section.even_page_header,
                   section.footer, section.first_page_footer, section.even_page_footer):
            if hf.is_linked_to_previous:
                continue
            parts += [p.text for p in hf.paragraphs]
    return "\n".join(parts)


@requires_jue_suan
def test_scan_docx_placeholders():
    placeholders = fill.scan_placeholders(JUE_SUAN)
    assert "{{项目名称}}" in placeholders
    assert "{{活动名称}}" in placeholders
    assert placeholders == sorted(set(placeholders))


@requires_bao_xiao
def test_scan_xlsx_placeholders():
    placeholders = fill.scan_placeholders(BAO_XIAO)
    assert "{{费用归属部门}}" in placeholders
    assert "{{人民币大写}}" in placeholders


@requires_jue_suan
def test_render_docx_fills_values(tmp_path):
    dst = tmp_path / "决算表-已填.docx"
    data = {"项目名称": "测试项目", "活动名称": "测试活动",
            "活动时间": "2026年11月10日"}
    result = fill.render_docx(JUE_SUAN, dst, data)

    text = _docx_text(dst)
    for value in data.values():
        assert value in text
    assert "{{项目名称}}" not in text
    assert result["filled"] >= 3
    # 模板没有被原地改：源文件里仍是占位符
    assert "{{项目名称}}" in _docx_text(JUE_SUAN)


@requires_jue_suan
def test_render_docx_missing_clears_placeholder(tmp_path):
    """缺字段时清空占位符，成品里不留 {{...}} 残骸。

    2026-11-23 用户要求：发给用户看的文档不能有占位符。缺了什么通过
    返回值的 missing 告知调用方，由界面提示补数据。
    """
    dst = tmp_path / "决算表-缺字段.docx"
    result = fill.render_docx(JUE_SUAN, dst, {})

    assert result["filled"] == 0
    assert result["missing"]
    assert "项目名称" in result["missing"]
    text = _docx_text(dst)
    assert "{{" not in text, "成品里不应残留占位符"
    assert "项目名称：" in text, "标签文字保留，只是值被清空"


@requires_jue_suan
def test_render_docx_none_and_empty_clears(tmp_path):
    dst = tmp_path / "决算表-清空.docx"
    result = fill.render_docx(JUE_SUAN, dst,
                              {"项目名称": None, "活动名称": ""})
    text = _docx_text(dst)
    assert "{{项目名称}}" not in text
    assert "{{活动名称}}" not in text
    assert result["filled"] >= 2


@requires_jue_suan
def test_render_is_idempotent(tmp_path):
    first = tmp_path / "第一次.docx"
    second = tmp_path / "第二次.docx"
    data = {"项目名称": "测试项目", "活动名称": "测试活动",
            "活动时间": "2026年11月10日"}

    fill.render_docx(JUE_SUAN, first, data)
    result = fill.render_docx(first, second, data)

    assert result["filled"] == 0          # 已经没有可填的占位符
    assert _docx_text(second) == _docx_text(first)
    assert "测试项目" in _docx_text(second)


@requires_bao_xiao
def test_render_xlsx_keeps_style_and_formula(tmp_path):
    dst = tmp_path / "报销单-已填.xlsx"
    data = {"费用归属部门": "某区柳城", "填表日期": "2026年11月18日",
            "人民币大写": "壹仟陆佰陆拾贰元整"}
    result = fill.render_xlsx(BAO_XIAO, dst, data)

    wb = openpyxl.load_workbook(str(dst))
    sheet = wb.worksheets[0]
    assert "某区柳城" in sheet["A3"].value
    assert "2026年11月18日" in sheet["B3"].value
    assert sheet["C13"].value == "壹仟陆佰陆拾贰元整"
    assert sheet["C12"].value == "=SUM(C6:C11)"     # 公式保留
    assert result["filled"] >= 3
    wb.close()


@requires_jue_suan
def test_render_dispatches_by_suffix(tmp_path):
    dst = tmp_path / "out.docx"
    result = fill.render(JUE_SUAN, dst, {"项目名称": "测试项目"})
    assert dst.is_file()
    assert "测试项目" in _docx_text(dst)
    assert result["filled"] >= 1


def _table_rows_text(path: Path, table_idx: int) -> list[list[str]]:
    """按物理单元格返回 docx 表格每行的文本，便于按行断言。"""
    doc = Document(str(path))
    table = doc.tables[table_idx]
    return [[_Cell(tc, table).text for tc in row._tr.tc_lst]
            for row in table.rows]


@requires_jue_suan
def test_render_docx_row_index_list_values(tmp_path):
    """带序号的占位符按列表逐行取值：第一行横幅/10，第二行 KT板/120。"""
    dst = tmp_path / "决算表-多行.docx"
    data = {
        "物品名称": ["横幅", "KT板"],
        "单价": [10, 120],
        "规格": ["3m×0.8m", "2m×1m"],
        "金额": [10, 120],
        "备注": ["含安装", ""],
    }
    result = fill.render_docx(JUE_SUAN, dst, data)

    rows = _table_rows_text(dst, 0)
    assert rows[1][1] == "横幅"
    assert rows[1][2] == "10"
    assert rows[2][1] == "KT板"
    assert rows[2][2] == "120"
    assert rows[1][4] == "10"
    assert result["filled"] > 0


@requires_jue_suan
def test_render_docx_row_index_out_of_range_blank(tmp_path):
    """列表比表格行数短时，超出部分填空，不抛错。"""
    dst = tmp_path / "决算表-短列表.docx"
    result = fill.render_docx(JUE_SUAN, dst, {"物品名称": ["横幅"]})

    rows = _table_rows_text(dst, 0)
    assert rows[1][1] == "横幅"
    assert rows[2][1] == ""
    assert rows[6][1] == ""
    # 超出长度算已填充，不进 missing
    assert "物品名称_2" not in result["missing"]


@requires_jue_suan
def test_render_docx_indexed_key_wins_over_base(tmp_path):
    """精确的 字段_1 优先于无序号 key。"""
    dst = tmp_path / "决算表-精确key.docx"
    fill.render_docx(JUE_SUAN, dst, {"物品名称_1": "定制横幅", "物品名称": "通用"})

    rows = _table_rows_text(dst, 0)
    assert rows[1][1] == "定制横幅"
    assert rows[2][1] == "通用"


@requires_jue_suan
def test_render_docx_without_index_key_still_fills(tmp_path):
    """无序号 key 兼容旧用法：所有数据行填同一个值。"""
    dst = tmp_path / "决算表-兼容.docx"
    result = fill.render_docx(JUE_SUAN, dst, {"物品名称": "横幅"})

    rows = _table_rows_text(dst, 0)
    assert [rows[ri][1] for ri in range(1, 7)] == ["横幅"] * 6
    assert "物品名称_1" not in result["missing"]


@requires_bao_xiao
def test_render_xlsx_row_index_list_values(tmp_path):
    """xlsx 同样按序号取列表值，超出长度填空。"""
    dst = tmp_path / "报销单-多行.xlsx"
    fill.render_xlsx(BAO_XIAO, dst,
                     {"内容摘要": ["横幅", "KT板"], "报销金额": [10, 120]})

    wb = openpyxl.load_workbook(str(dst))
    sheet = wb.worksheets[0]
    assert sheet["B6"].value == "横幅"
    assert sheet["C6"].value == "10"
    assert sheet["B7"].value == "KT板"
    assert sheet["C7"].value == "120"
    assert sheet["B8"].value in (None, "")   # 超出长度填空（openpyxl 存空串读回是 None）
    wb.close()




def _write_activity(tmp_path, *, time="2026-11-10"):
    (tmp_path / "activity.yaml").write_text(
        f"活动名称: 爱邻议事会\n活动时间: '{time}'\n", encoding="utf-8")
    return tmp_path






def test_render_rejects_unknown_suffix(tmp_path):
    bad = tmp_path / "模板.txt"
    bad.write_text("{{项目名称}}", encoding="utf-8")
    try:
        fill.render(bad, tmp_path / "out.txt", {})
    except ValueError:
        pass
    else:
        raise AssertionError("未知后缀应当抛 ValueError")


# ---------- 活动通知：{{活动简介_suffix}} 派生规则（2026-11-24） ----------





# ---------- OOXML 命名空间 / Ignorable / XSD 子元素顺序防护 ----------

def test_render_docx_repairs_corrupted_ooxml_namespaces_and_order(tmp_path):
    """模板若曾被 ElementTree 改写为 ns1/ns2、丢失 Ignorable 声明或 XSD 乱序，
    render_docx 写盘后必须自动修复为 Word 可正常打开的标准 OOXML。
    """
    import re
    import zipfile
    from lxml import etree

    # 1. 先用 python-docx 生成含页眉与表格的正常模板
    tpl = tmp_path / "broken_tpl.docx"
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "{{项目名称}}"
    tbl = doc.add_table(rows=1, cols=1)
    tbl.cell(0, 0).text = "{{活动名称}}"
    doc.save(str(tpl))

    # 2. 保留原 sectPr（含 headerReference），模拟 ElementTree 破坏：
    #    document.xml 与 header1.xml 同时重写为 ns1/ns2、Ignorable 引用未声明前缀、
    #    tcBorders / pPr 子元素乱序
    with zipfile.ZipFile(tpl, "r") as zin:
        orig_doc = etree.fromstring(zin.read("word/document.xml"))
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    orig_sectpr = orig_doc.find(f".//{W}sectPr")
    hdr_ref = orig_sectpr.find(f"{W}headerReference")
    hdr_rid = hdr_ref.attrib[
        "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
    ]

    bad_doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document '
        'xmlns:ns1="http://schemas.openxmlformats.org/markup-compatibility/2006" '
        'xmlns:ns2="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'ns1:Ignorable="w14 w15 wp14">'
        '<w:body><w:tbl><w:tblPr/><w:tblGrid><w:gridCol w:w="2000"/></w:tblGrid><w:tr><w:tc><w:tcPr><w:tcBorders>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="auto"/>'
        '</w:tcBorders></w:tcPr>'
        '<w:p><w:r><w:t>{{活动名称}}</w:t></w:r></w:p>'
        '</w:tc></w:tr></w:tbl>'
        f'<w:sectPr><w:headerReference w:type="default" ns2:id="{hdr_rid}"/></w:sectPr>'
        '</w:body></w:document>'
    ).encode("utf-8")
    bad_hdr_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:hdr '
        'xmlns:ns1="http://schemas.openxmlformats.org/markup-compatibility/2006" '
        'xmlns:ns2="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
        'ns1:Ignorable="w14 w15 wp14">'
        '<w:p><w:pPr>'
        '<w:pBdr><w:bottom w:val="single" w:sz="4" w:space="1" w:color="auto"/></w:pBdr>'
        '<w:jc w:val="left"/>'
        '<w:rPr/>'
        '<w:tabs><w:tab w:val="right" w:pos="9072"/></w:tabs>'
        '</w:pPr><w:r><w:t>{{项目名称}}</w:t></w:r></w:p></w:hdr>'
    ).encode("utf-8")

    corrupted = tmp_path / "corrupted_tpl.docx"
    with zipfile.ZipFile(tpl, "r") as zin, zipfile.ZipFile(corrupted, "w") as zout:
        for info in zin.infolist():
            if info.filename == "word/document.xml":
                zout.writestr(info, bad_doc_xml)
            elif info.filename == "word/header1.xml":
                zout.writestr(info, bad_hdr_xml)
            else:
                zout.writestr(info, zin.read(info.filename))

    out = tmp_path / "out.docx"
    stats = fill.render_docx(corrupted, out, {"项目名称": "B社区项目", "活动名称": "共治活动"})
    assert stats["filled"] == 2

    # 3. 校验修复后的 OOXML 结构
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
    with zipfile.ZipFile(out, "r") as zf:
        for part in ("word/document.xml", "word/header1.xml"):
            root = etree.fromstring(zf.read(part))
            bad_ns = [
                k for el in root.iter() for k in el.nsmap
                if k and re.fullmatch(r"ns\d+", k)
            ]
            assert not bad_ns, f"{part} still has bad ns: {bad_ns}"
            assert "mc" in root.nsmap and "r" in root.nsmap
            ign = root.attrib.get(MC + "Ignorable", "").split()
            for p in ign:
                assert p in root.nsmap, f"{part} Ignorable prefix {p} undeclared"

        doc_root = etree.fromstring(zf.read("word/document.xml"))
        borders = next(doc_root.iter(W + "tcBorders"))
        assert [c.tag.replace(W, "") for c in borders] == ["top", "left", "bottom", "right"]

        hdr_root = etree.fromstring(zf.read("word/header1.xml"))
        ppr = next(hdr_root.iter(W + "pPr"))
        assert [c.tag.replace(W, "") for c in ppr] == ["pBdr", "tabs", "jc", "rPr"]

    # 4. 幂等：再次 sanitize 应返回空列表；python-docx 能正常读取内容
    assert fill.sanitize_docx_ooxml(out) == []
    reopened = Document(str(out))
    assert reopened.tables[0].cell(0, 0).text == "共治活动"
    assert reopened.sections[0].header.paragraphs[0].text == "B社区项目"


def test_real_templates_have_valid_ooxml_namespaces():
    """生产模板库（益嘉仁）中所有 docx 不得含 ns0/ns1/ns2 或未声明的 Ignorable 前缀。"""
    import re
    import zipfile
    from lxml import etree

    if not TEMPLATES.is_dir():
        pytest.skip("无真实模板目录")
    MC = "{http://schemas.openxmlformats.org/markup-compatibility/2006}"
    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    bad: list[str] = []
    for p in sorted(TEMPLATES.glob("*.docx")):
        with zipfile.ZipFile(p, "r") as zf:
            for name in zf.namelist():
                if not name.endswith(".xml"):
                    continue
                root = etree.fromstring(zf.read(name))
                bad_ns = sorted({
                    k for el in root.iter() if isinstance(el.tag, str)
                    for k in el.nsmap
                    if k and re.fullmatch(r"ns\d+", k)
                })
                if bad_ns:
                    bad.append(f"{p.name}:{name} bad_ns={bad_ns}")
                ign = root.attrib.get(MC + "Ignorable", "").split()
                missing = [pr for pr in ign if pr not in root.nsmap]
                if missing:
                    bad.append(f"{p.name}:{name} missing_ignorable={missing}")
                for tag, order_map in (
                    ("tcBorders", fill._TC_BORDERS_ORDER),
                    ("pPr", fill._PPR_ORDER),
                    ("rPr", fill._RPR_ORDER),
                ):
                    for el in root.iter(W + tag):
                        kids = [c.tag.replace(W, "") for c in el
                                if isinstance(c.tag, str) and c.tag.startswith(W)]
                        idxs = [order_map.get(k, 999) for k in kids]
                        if idxs != sorted(idxs):
                            bad.append(f"{p.name}:{name} {tag}={kids}")
                            break
    assert not bad, f"模板 OOXML 损坏：{bad}"


def test_rewrite_para_preserves_tab_run_and_text_rpr(tmp_path):
    """页眉里的独立 <w:tab/> run 不能被 _rewrite_para 吞并，文本 run 的格式必须保留。"""
    import zipfile
    from lxml import etree

    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    tpl = tmp_path / "hdr_tab.docx"
    doc = Document()
    hdr = doc.sections[0].header
    p = hdr.paragraphs[0]
    p.add_run().add_tab()
    r = p.add_run("{{项目名称}}")
    r.bold = True
    doc.save(str(tpl))

    out = tmp_path / "hdr_tab_out.docx"
    stats = fill.render_docx(tpl, out, {"项目名称": "测试项目"})
    assert stats["filled"] == 1

    with zipfile.ZipFile(out) as zf:
        root = etree.fromstring(zf.read("word/header1.xml"))
    runs = root.findall(f".//{W}r")
    tab_runs = [x for x in runs if x.find(W + "tab") is not None]
    txt_runs = [x for x in runs if x.find(W + "t") is not None and (x.find(W + "t").text or "")]
    assert len(tab_runs) == 1 and tab_runs[0].find(W + "t") is None
    assert len(txt_runs) == 1 and txt_runs[0].find(W + "t").text == "测试项目"
    assert txt_runs[0].find(f"{W}rPr/{W}b") is not None






