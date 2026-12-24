#!/usr/bin/env python3
"""文档删除薄 CLI shim —— 核心实现已迁移至 engine/delete_ops.py。"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = str(Path(__file__).resolve().parent.parent)
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

from engine.delete_ops import *  # noqa: E402,F401,F403
from engine.delete_ops import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
