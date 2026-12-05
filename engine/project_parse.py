#!/usr/bin/env python3
"""项目书解析门面：docx / pdf / md → 项目 yaml 结构（project / parties / staff / 预算 / 指标）。

底层表格/段落抽取在 engine/project_docx.py，
字段解析与活动指标拆分在 engine/project_fields.py；
本模块保留全部对外与测试用符号的 re-export，确保 100% 向后兼容。
"""
from __future__ import annotations

from engine.project_docx import (  # noqa: F401
    _BUDGET_HEADERS,
    _INDICATOR_HEADERS,
    _LABEL_GAP,
    _SPACE_CHARS,
    _TARGET_HEADERS,
    _cell_after_label,
    _clean_value,
    _find_col,
    _header_index,
    _is_separator,
    _label_cell_value,
    _line_with_label,
    _norm,
    _row_cells,
    _table_span,
    convert,
)
from engine.project_fields import (  # noqa: F401
    REQUIRED_FIELDS,
    _NAME_RE,
    _NAME_STOPWORDS,
    _PHONE_RE,
    _STRATEGY_RE,
    _TEL_RE,
    _UNIT_SUFFIX,
    _budget_row_amount,
    _checked_options,
    _extract_budget,
    _extract_checked_option,
    _extract_executer_info,
    _extract_indicators,
    _extract_leader,
    _extract_leader_extra,
    _extract_leader_table,
    _extract_unit,
    _indicator_table_rows,
    _month_end,
    _period_months,
    _period_range,
    _split_period,
    markdown_to_project,
)
