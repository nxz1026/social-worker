#!/usr/bin/env python3
"""命令行：扫发票 → 填发票明细表 → 三表金额校验。

用法：
    python3 scripts/invoice_report.py --activity A社区保障资金项目/11-共治行动-第一期
    python3 scripts/invoice_report.py --activity ... --out /tmp/发票明细表.xlsx

流程：
1. scan_invoices 读 12-发票/ 下的 PDF 与图片（文件名优先，正文交叉校验）
2. 把结果填进 templates/library/发票明细表.xlsx，默认写到 <活动>/12-发票/发票明细表.xlsx
3. cross_check 比对 决算 / 报销 / 发票 三个合计，打印结论与差异

不涉及内部审计表格：哪些模板不进项目资料见 config/excluded_templates.txt。
退出码：0 三表一致，1 活动目录不存在，3 三表不一致或资料缺失。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

import openpyxl

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engine import invoice  # noqa: E402

# 发票明细表模板（表头 7 列、20 行数据行、末行合计公式）。
# 模板按「模板套」存放（<库根>/<套名>/发票明细表.xlsx）；调用方应显式传 template，
# 不传时用配置的默认模板套。
DETAIL_TEMPLATE_NAME = "发票明细表.xlsx"
DEFAULT_SUITE = "益嘉仁"
# 明细表默认落在发票目录，和票据原件放在一起
DETAIL_NAME = "发票明细表.xlsx"
MAX_ROWS = 20


def _money(value) -> str:
    """金额显示：None → 「—」，其余保留两位。"""
    return "—" if value is None else f"{value:.2f}"


def default_template() -> Path:
    """默认套里的明细表模板路径（模板库按 suites.py 的规则定位）。"""
    from engine import suites
    lib = suites._default_library_dir()
    if lib is None:
        return Path("/srv/social-work/templates/library") / DEFAULT_SUITE / DETAIL_TEMPLATE_NAME
    return lib / DEFAULT_SUITE / DETAIL_TEMPLATE_NAME


def render_detail(items: list[dict], dst: Path, template: Path | None = None) -> None:
    """把发票列表填进明细表模板，写到 dst（模板本身不改）。"""
    template = Path(template) if template else default_template()
    if not template.is_file():
        raise FileNotFoundError(f"发票明细表模板不存在：{template}")

    workbook = openpyxl.load_workbook(str(template))
    sheet = workbook.active
    total_row = 22
    if len(items) > MAX_ROWS:
        extra = len(items) - MAX_ROWS
        sheet.insert_rows(total_row, amount=extra)
        total_row += extra
        for idx in range(1, len(items) + 1):
            sheet.cell(row=1 + idx, column=1, value=idx)
    for index, item in enumerate(items, start=2):
        sheet.cell(row=index, column=1, value=index - 1)
        sheet.cell(row=index, column=2, value=item.get("date") or "")
        sheet.cell(row=index, column=3, value=item.get("invoice_no") or "")
        sheet.cell(row=index, column=4, value=item.get("merchant") or "")
        sheet.cell(row=index, column=5, value=item.get("item") or "")
        amount = item.get("amount")
        if amount is not None:
            sheet.cell(row=index, column=6, value=float(amount))
        if item.get("parse_error"):
            sheet.cell(row=index, column=7, value="待核对")
    # 动态修正末行合计公式，确保超过 20 行也不丢行
    last_data_row = max(21, 1 + len(items))
    sheet.cell(row=total_row, column=1, value="合计")
    sheet.cell(row=total_row, column=6, value=f"=SUM(F2:F{last_data_row})")

    dst.parent.mkdir(parents=True, exist_ok=True)
    workbook.save(str(dst))
    workbook.close()
