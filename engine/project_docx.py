#!/usr/bin/env python3
"""项目书底层读取与 Markdown 表格/段落抽取工具。"""
from __future__ import annotations

import re
from pathlib import Path

# 全角 / 各种空白统一成半角空格，正则里就能只用 " "
_SPACE_CHARS = "\u3000\u00a0\t\r\n"
# 表单里标签与值之间的填空：「项目类别：     小区、院落」里的那些空格
_LABEL_GAP = r"[ \u3000\u00a0]*"

# 量化指标表表头：策略 / 指标明细 / 预期量化指标（三者都要有）
_INDICATOR_HEADERS = ("策略", "指标明细")
_TARGET_HEADERS = ("预期量化指标", "量化指标", "预期指标")
# 预算表表头（用来确定「表在哪结束」，避免把预算表当指标表读）
_BUDGET_HEADERS = ("活动", "费用类别")


def _norm(text: str) -> str:
    """把表格里的 <br>、全角空格、各种空白压成单个半角空格。"""
    raw = str(text or "")
    raw = raw.replace("<br>", " ").replace("\\|", "|")
    for ch in _SPACE_CHARS:
        raw = raw.replace(ch, " ")
    return re.sub(r" {2,}", " ", raw).strip()


def _clean_value(value: str) -> str:
    """取到的值再洗一遍：去首尾空格、去掉结尾的空白填充与分隔用的竖线。

    还要压掉**中文之间的多余空格**：docx 表格里一行文字换行时，
    转 Markdown 后会在词中间留下空格，实测解析出
    「成都农村商业银行股份 有限公司温江柳城支行」——一字之差，
    开票信息就是错的。英文单词之间的空格保留（如 Credit Code）。
    """
    text = _norm(value)
    text = text.strip(" |")
    # 两个中文字符（含全角标点）之间的空白压掉；英文/数字之间的不动
    text = re.sub(r"(?<=[\u4e00-\u9fa5，。、；：（）%])\s+(?=[\u4e00-\u9fa5，。、；：（）%])",
                  "", text)
    return text.strip()


def _row_cells(line: str) -> list[str]:
    """Markdown 表格行 → 单元格列表；不是表格行返回 []。"""
    body = line.strip()
    if not body.startswith("|"):
        return []
    body = body.strip("|")
    # 反转义竖线后再切，避免把 \| 当分隔符
    parts = re.split(r"(?<!\\)\|", body)
    return [part for part in parts]


def _cell_after_label(line: str, label: str) -> str:
    """从「标签：值」一行里取「值」的部分（行内第一个标签命中的那个）。

    表单里常见 `项目类别：             小区、院落（网格）营建` 这种长空白，
    也可能一行里有多个「标签：值」对（`直接服务人数 138 间接服务人数 5000`），
    此时只取 label 之后到下一个「XX：」之前的部分。
    """
    pattern = re.compile(rf"{re.escape(label)}\s*[:：]\s*")
    m = pattern.search(line)
    if not m:
        return ""
    rest = line[m.end():]
    # 下一个「标签：」= 一段以冒号结尾的短文本，后面跟着空格或另一个标签
    nxt = re.search(r"\s[\u4e00-\u9fa5]{2,8}\s*[:：]\s", rest)
    if nxt:
        rest = rest[:nxt.start()]
    return _clean_value(rest)


def _line_with_label(md: str, label: str) -> str:
    """返回正文里第一条含该标签的段落（整段，已归一化）。找不到返回空串。"""
    needle = re.escape(label)
    for line in md.splitlines():
        if re.search(needle + r"\s*[:：]", line):
            return _norm(line)
    return ""


def _label_cell_value(md: str, label: str) -> str:
    """按标签取值：表格里就是「左边格是标签」的右邻格，正文里就是「标签：」之后。

    表单类项目书（申报书）几乎全是两列横表：`| 项目周期 | 2026年7月-2027年2月 | …`。
    只看「标签：」的正文写法会漏掉整张表，所以两种写法都要认：
      1. 表格行：某一格正好等于 label → 取它右边一格
      2. 正文行：`label：值` → 取冒号后到下一个「XX：」之前
    """
    if not label:
        return ""
    # 1) 表格行
    for line in md.splitlines():
        cells = [_clean_value(c) for c in _row_cells(line)]
        if not cells:
            continue
        for k, cell in enumerate(cells[:-1]):
            # 标签格可能带括注，如「立项社区保障资金（发包金额）」
            base = re.sub(r"[（(][^）)]*[）)]\s*$", "", cell).strip()
            if base == label and cells[k + 1]:
                return cells[k + 1]
    # 2) 正文行
    line = _line_with_label(md, label)
    if line:
        return _cell_after_label(line, label)
    return ""


def _header_index(cells: list[str]) -> list[str] | None:
    """表格行归一化后的表头；不是表头行返回 None。"""
    headers = [_clean_value(c).replace(" ", "") for c in cells]
    return headers or None


def _find_col(headers: list[str], names: tuple[str, ...]) -> int:
    for k, h in enumerate(headers):
        if h in names:
            return k
    return -1


def _is_separator(row: list[str]) -> bool:
    """Markdown 分隔行（| --- | --- |）：每一格都必须是 -/: 组成的。"""
    return bool(row) and all(
        re.fullmatch(r"-{2,}|-{2,}:|:-{2,}|:{1,2}-{1,}:?", (cell or "").strip())
        for cell in row)


def _table_span(lines: list[str], start: int) -> tuple[int, int]:
    """从表头行 start 起，返回这张表的 [start, end) 行区间。

    声明式切表：表到「第一张别的表头」或「连续空行」为止。
    早版本逐行读、遇到空表头行才停，结果一张「｜活动｜费用类别｜…｜」的预算表
    紧接着就被当成指标表继续读，31 条预算行全进了 indicators（2026-11-25 实测）。
    """
    end = start + 1
    blank = 0
    while end < len(lines):
        row = _row_cells(lines[end])
        if not row:
            blank += 1
            if blank >= 2:
                break
            end += 1
            continue
        blank = 0
        norm = [c.replace(" ", "") for c in _clean_value("|".join(row)).split("|")]
        # 新表头：同时含策略+指标明细（下一张指标表）或活动+费用类别（预算表）
        if (_find_col(norm, _INDICATOR_HEADERS) >= 0
                and _find_col(norm, _TARGET_HEADERS) >= 0):
            break
        if _find_col(norm, _BUDGET_HEADERS) >= 0:
            break
        end += 1
    return start, end


def convert(path: Path, to_markdown) -> str:
    """按扩展名把项目书转成 Markdown。

    to_markdown(file) 由调用方注入（api 层用 engine.markdown.docx_to_md 等），
    这样本模块不反向依赖具体转换实现，测试也只需给一个假函数。
    不支持的扩展名抛 ValueError，由调用方转 400。
    """
    p = Path(path)
    suffix = p.suffix.lower()
    if suffix not in (".docx", ".pdf", ".md"):
        raise ValueError(f"项目书只支持 .docx / .pdf / .md，收到 {suffix or '（无扩展名）'}")
    return to_markdown(p)
