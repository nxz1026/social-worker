#!/usr/bin/env python3
"""Google Drive 备份 CLI（薄兼容壳，核心实现已下沉至 engine/backup.py）。"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engine import backup as _impl  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(_impl.main())

sys.modules[__name__] = _impl
