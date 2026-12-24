#!/usr/bin/env python3
"""发票明细表与三表校验 CLI（薄兼容壳，核心实现已下沉至 engine/invoice_report.py）。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engine import invoice_report as _impl  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(_impl.main())

sys.modules[__name__] = _impl
