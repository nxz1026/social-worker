#!/usr/bin/env python3
"""通讯录跟进提醒：每天汇总一次「待跟进 / 久未联系」人数，推到飞书告警群。

只发数字，不发任何姓名、电话、住址（群里人多，个人信息不上群）。
要看是谁，点开工作台「人员通讯录」的"待跟进"视图。

用法：
    python3 scripts/people_followup_notify.py            # 有待办才发
    python3 scripts/people_followup_notify.py --always   # 没待办也发一条
    python3 scripts/people_followup_notify.py --dry-run  # 只打印不发送
    python3 scripts/people_followup_notify.py --days 45
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))


def build_message(summary: dict) -> str:
    return (
        "📇 通讯录跟进提醒\n"
        f"· 到期待跟进：{summary['follow_due']} 人\n"
        f"· 超过 {summary['overdue_days']} 天未联系的居民：{summary['overdue']} 人\n"
        "打开工作台 →「人员通讯录」查看具体名单。"
    )


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=30)
    ap.add_argument("--always", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    import psycopg

    from api.state import PG_DSN
    from engine import alert as _alert
    from engine import people as _people

    with psycopg.connect(PG_DSN) as conn:
        summary = _people.due_summary(conn, overdue_days=args.days)
    print(f"[people-followup] {summary}", flush=True)
    if not (summary["follow_due"] or summary["overdue"]) and not args.always:
        print("[people-followup] 没有待办，不发送", flush=True)
        return 0
    msg = build_message(summary)
    if args.dry_run:
        print(msg)
        return 0
    ok = _alert._notify_send(msg, REPO)
    print(f"[people-followup] sent={ok}", flush=True)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
