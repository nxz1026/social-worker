#!/usr/bin/env python3
"""文件名解析（薄兼容壳，实现已下沉至 engine/name_parse.py）。"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from engine.name_parse import (  # noqa: E402,F401
    _DATE_COMPACT,
    _DATE_SEP,
    _DATE_TS,
    _NOISE,
    _SEP,
    describe,
    parse,
    parse_content,
    parse_date,
    parse_unit,
    usable,
)
