#!/usr/bin/env python3
"""飞书通知统一出口（薄 CLI + 兼容壳，实现已下沉至 engine/notify.py）。"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
if str(_REPO) not in sys.path:
    sys.path.insert(0, str(_REPO))

from engine.notify import _dsh_owner_ids, load_targets, send  # noqa: E402,F401


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="发飞书通知（测试用）")
    ap.add_argument("text", nargs="+", help="消息内容")
    ap.add_argument("--root", default="/srv/social-work")
    ap.add_argument("--as", dest="identity", default="bot", choices=["bot", "user"])
    ap.add_argument("--unit", default="",
                    help="失败单元名（systemd 展开 %%n 传入）")
    a = ap.parse_args()
    text = " ".join(a.text)
    if a.unit:
        text = f"⚠️ 定时任务失败：{a.unit}\n{text}"
    sys.exit(0 if send(text, a.root, as_identity=a.identity) else 1)
