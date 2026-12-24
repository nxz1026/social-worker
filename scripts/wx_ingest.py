#!/usr/bin/env python3
"""公众号 URL 入库（薄兼容壳，核心实现已下沉至 engine/wx_ingest.py）。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engine import wx_ingest as _impl  # noqa: E402

sys.modules[__name__] = _impl
