#!/usr/bin/env python3
"""备份后台任务：由 api/routes/backup.py 用 subprocess 拉起，stdout 即日志。

与 wx_news_job 同构：一次性跑完，末尾打 EXIT=<rc>，供运行记录解析。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import sw_backup  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="社工文档 → Google Drive 备份任务")
    ap.add_argument("--mode", choices=["upload", "check"], default="upload")
    ap.add_argument("--projects", default="", help="逗号分隔项目名，空=全部")
    ap.add_argument("--top", default="", help="顶层范围：sources,templates,vault-*")
    ap.add_argument("--skip-top", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    projects = [x.strip() for x in args.projects.split(",") if x.strip()] or None
    top = [x.strip() for x in args.top.split(",") if x.strip()] or None

    def log(msg: str) -> None:
        print(msg, flush=True)

    log(f"[backup] mode={args.mode} projects={projects or '全部'} "
        f"top={top or '全部'} skip_top={args.skip_top} dry_run={args.dry_run}")
    if args.mode == "check":
        rc = sw_backup.run_check(projects=projects, log=log)
    else:
        rc = sw_backup.run_upload(projects=projects, include_top=not args.skip_top,
                                  top_groups=top, dry_run=args.dry_run, log=log)
    log(f"EXIT={rc}")
    sys.exit(rc)


if __name__ == "__main__":
    main()
