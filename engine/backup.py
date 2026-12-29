#!/usr/bin/env python3
"""社工文档备份到 Google Drive（rclone 封装）。

目标结构（严格保持原项目内目录层级）：
  社工文档/<年份>/<项目名>/<方案|协议|报告|其他|活动/...>
  社工文档/共享资料/<sources|templates|vault-*>...

年份取自项目主数据 <项目>/<项目名>.yaml 的 project.period.start（与项目书周期一致）。
默认排除：.obsidian/ .stfolder/ .trash/ *.lock _llm/ _photos.json activity.yaml *.bak*
项目元数据（.yaml / _-项目资料索引.md / 汇总表）默认不传。

被 scripts/sw_backup_job.py（后台任务）与 api/routes/backup.py 共用；也保留 CLI：
  python3 sw_backup.py plan | upload [--dry-run] [--projects A,B] [--top ...] [--skip-top]
  python3 sw_backup.py check [--projects A,B]
  python3 sw_backup.py ls / about / mkdir / rm / cat
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path, PurePosixPath

# 允许被 scripts/sw_backup_job.py 以「脚本目录在 sys.path」的方式 import：
# 这里补上仓库根，`from scripts.config import ...` 才找得到。
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from scripts.config import load_config

_CFG = load_config()
SW_ROOT = Path(os.environ.get("SOCIAL_WORK_ROOT") or _CFG.root)
PROJECTS_ROOT = SW_ROOT / "projects"
DEFAULT_REMOTE = "shegong-drive"
DEFAULT_DEST = "社工文档"
PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png"}
PROJECT_DOC_DIRS = ("方案", "协议", "报告", "其他")
TOP_GROUPS = ("sources", "templates", "vault-huadu", "vault-huimin", "vault-shared")
CATEGORIES = ("project", "activity-doc", "photo", "other")


def find_rclone() -> str:
    p = shutil.which("rclone") or "/home/ubuntu/bin/rclone"
    if not Path(p).exists():
        raise FileNotFoundError("找不到 rclone：确认 ~/bin/rclone 存在，或把 rclone 加入 PATH")
    return p


def human(n) -> str:
    n = float(n)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} B" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def classify(rel: str) -> str:
    """项目内相对路径 → 类别。"""
    parts = PurePosixPath(rel).parts
    if not parts or any(p.startswith(".") or p.startswith("_") for p in parts):
        return "exclude"
    name = parts[-1]
    suffix = PurePosixPath(name).suffix.lower()
    if name in ("_photos.json", "activity.yaml") or "_llm" in parts or suffix == ".lock":
        return "exclude"
    if parts[0] in PROJECT_DOC_DIRS:
        return "project"
    if parts[0] == "活动":
        return "photo" if suffix in PHOTO_SUFFIXES else "activity-doc"
    return "other"  # 项目根散文件：yaml / 索引 md / 汇总表（默认不传）


def classify_top(rel: str) -> str:
    """顶层相对路径 → 类别。"""
    parts = PurePosixPath(rel).parts
    if not parts or any(p.startswith(".") for p in parts):
        return "exclude"
    if any(".bak" in p for p in parts):
        return "exclude"
    if parts[0] in ("sources", "templates"):
        return parts[0]
    if parts[0].startswith("vault-"):
        return parts[0]
    return "exclude"


def project_year(pdir: Path):
    for yml in sorted(pdir.glob("*.yaml")):
        text = yml.read_text(encoding="utf-8", errors="ignore")
        m = re.search(r"period:\s*\n\s+start:\s*['\"]?(\d{4})", text)
        if m:
            return m.group(1)
    return None


def scan(root, classifier, only=None):
    items, excluded = [], []
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames
                             if not d.startswith(".") and ".bak" not in d)
        for fn in sorted(filenames):
            full = Path(dirpath) / fn
            rel = full.relative_to(root).as_posix()
            cat = classifier(rel)
            if cat == "exclude":
                excluded.append((rel, full.stat().st_size))
                continue
            if only and cat not in only:
                continue
            items.append((rel, full.stat().st_size, cat))
    return items, excluded


def tally(items):
    by: dict[str, tuple[int, int]] = {}
    for _, size, cat in items:
        n, s = by.get(cat, (0, 0))
        by[cat] = (n + 1, s + size)
    return by


def gather_projects(only_projects=None):
    out = []
    for pdir in sorted(Path(PROJECTS_ROOT).iterdir()):
        if not pdir.is_dir() or pdir.name.startswith("."):
            continue
        if only_projects and pdir.name not in only_projects:
            continue
        year = project_year(pdir)
        items, _ = scan(pdir, classify)
        items = [i for i in items if i[2] != "other"]  # 项目元数据不传
        out.append((pdir.name, year, items, pdir))
    return out


def gather_top(groups=None):
    items, excluded = scan(SW_ROOT, classify_top)
    if groups:
        keep = set(groups)
        items = [i for i in items if i[2] in keep]
    return items, excluded


# ---------- 计划 ----------

def plan_dict(only_projects=None, include_top=True) -> dict:
    projects = gather_projects(only_projects)
    top_items, _ = gather_top() if include_top else ([], [])
    by_top = tally(top_items)
    return {
        "root": str(SW_ROOT),
        "remote": DEFAULT_REMOTE,
        "dest": DEFAULT_DEST,
        "projects": [
            {
                "name": name,
                "year": year,
                "counts": {k: v[0] for k, v in tally(items).items()},
                "size": sum(s for _, s, _ in items),
                "target": f"{DEFAULT_DEST}/{year or '?'}/{name}",
            }
            for name, year, items, _ in projects
        ],
        "top": [
            {"group": g, "count": by_top.get(g, (0, 0))[0],
             "size": by_top.get(g, (0, 0))[1]}
            for g in TOP_GROUPS if by_top.get(g, (0, 0))[0]
        ],
        "total_files": sum(len(i[2]) for i in projects) + len(top_items),
        "total_size": sum(sum(s for _, s, _ in i[2]) for i in projects)
        + sum(s for _, s, _ in top_items),
    }


def print_plan(projects, top_items, skip_top) -> None:
    labels = {"project": "① 项目级资料", "activity-doc": "② 活动文档",
              "photo": "③ 照片", "other": "其他(不传)"}
    print("【项目文档】源：", PROJECTS_ROOT)
    print(f"{'项目':<20}{'年份':<6}{'①资料':>8}{'②文档':>8}{'③照片':>8}{'大小':>10}")
    print("-" * 62)
    for name, year, items, _ in projects:
        by = tally(items)
        n1, s1 = by.get("project", (0, 0))
        n2, s2 = by.get("activity-doc", (0, 0))
        n3, s3 = by.get("photo", (0, 0))
        total = s1 + s2 + s3 + by.get("other", (0, 0))[1]
        print(f"{name:<20}{year or '?':<6}{n1:>8}{n2:>8}{n3:>8}{human(total):>10}")
    print("-" * 62)
    print("目标： 社工文档/<年份>/<项目名>/{方案|协议|报告|其他|活动/...}")
    if not skip_top:
        print("\n【顶层资料】源：", SW_ROOT)
        by = tally(top_items)
        for g in TOP_GROUPS:
            n, s = by.get(g, (0, 0))
            if n:
                print(f"  {g:<16}{n:>6} 个  {human(s):>9}")
        print(f"  {'合计':<16}{len(top_items):>6} 个  "
              f"{human(sum(s for _, s, _ in top_items)):>9}")
        print("目标： 社工文档/共享资料/<sources|templates|vault-*>")
    print("\n默认排除：项目内 .obsidian/.stfolder/.trash/*.lock/_llm/_photos.json/"
          "activity.yaml/_ 开头目录；顶层 .trash/*.bak*")


# ---------- 执行 ----------

def _log(log, msg: str) -> None:
    (log or (lambda m: print(m, file=sys.stderr)))(msg)


def rclone(args, log=None, capture=False, timeout=1800):
    """跑 rclone（带超时防护）。capture=True 返回 (rc, stdout, stderr)，否则输出到 log/终端。"""
    cmd = [find_rclone()] + list(args)
    _log(log, "+ " + " ".join(cmd))
    try:
        if capture:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
            return proc.returncode, proc.stdout, proc.stderr
        return subprocess.call(cmd, timeout=timeout)
    except subprocess.TimeoutExpired:
        _log(log, f"[backup] rclone 超时（>{timeout}s）")
        return (124, "", "timeout") if capture else 124


def _listfile(items) -> str:
    fd, path = tempfile.mkstemp(prefix="sw-backup-", suffix=".lst")
    os.close(fd)
    with open(path, "w", encoding="utf-8") as f:
        for rel, _, _ in sorted(items):
            f.write(rel + "\n")
    return path


def copy_one(src, dest, items, dry_run=False, transfers=8, log=None) -> int:
    if not items:
        _log(log, f"跳过（无文件）：{dest}")
        return 0
    path = _listfile(items)
    try:
        cmd = ["copy", str(src), dest, "--files-from", path,
               "--create-empty-src-dirs", "--transfers", str(transfers),
               "--stats", "15s", "--stats-one-line", "--log-level", "INFO"]
        if dry_run:
            cmd.append("--dry-run")
        return rclone(cmd, log=log)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def check_one(src, dest, items, log=None) -> int:
    if not items:
        _log(log, f"跳过校验（无文件）：{dest}")
        return 0
    path = _listfile(items)
    try:
        cmd = ["check", str(src), dest, "--files-from", path,
               "--one-way", "--log-level", "INFO"]
        _log(log, f"校验 {dest}：{len(items)} 个文件")
        return rclone(cmd, log=log)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def backup_v7_state(dest_root: str, *, dry_run: bool = False, transfers: int = 8,
                    log=None, keep_days: int = 14) -> int:
    """备份 v7 核心真相源：PostgreSQL pg_dump + 内容寻址 blobs/ 到 Google Drive。"""
    import time

    rc = 0
    # 1. PostgreSQL dump（custom 压缩格式）
    pg_dir = SW_ROOT / "state" / "pg-backups"
    pg_dump_bin = shutil.which("pg_dump")
    dsn = ""
    try:
        from engine.db_helpers import load_dsn
        dsn = load_dsn(SW_ROOT)
    except Exception as exc:
        _log(log, f"[v7备份] 读取 SOCIALWORK_DB_DSN 跳过：{exc}")

    if dsn and pg_dump_bin:
        from datetime import datetime, timezone
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        dump_file = pg_dir / f"socialwork-v7-{stamp}.dump"
        if dry_run:
            _log(log, f"[dry-run] 将执行 pg_dump → {dump_file} 并上传至 {dest_root}/v7备份/db")
        else:
            pg_dir.mkdir(parents=True, exist_ok=True)
            os.chmod(pg_dir, 0o700)
            tmp_dump = dump_file.with_suffix(f".{os.getpid()}.dump.tmp")
            pg_env = os.environ.copy()
            pg_cmd = [pg_dump_bin, "--format=custom", "--compress=6", "-f", str(tmp_dump)]
            try:
                import psycopg.conninfo as _conninfo
                ci = _conninfo.conninfo_to_dict(dsn)
                if ci.get("password"):
                    pg_env["PGPASSWORD"] = str(ci["password"])
                if ci.get("host"):
                    pg_cmd.extend(["-h", str(ci["host"])])
                if ci.get("port"):
                    pg_cmd.extend(["-p", str(ci["port"])])
                if ci.get("user"):
                    pg_cmd.extend(["-U", str(ci["user"])])
                if ci.get("dbname"):
                    pg_cmd.extend(["-d", str(ci["dbname"])])
            except Exception as exc:
                _log(log, f"[v7备份] 解析 DSN 失败：{exc}")
                rc |= 1
                pg_cmd = []
            try:
                if pg_cmd:
                    proc = subprocess.run(
                        pg_cmd, env=pg_env, capture_output=True, text=True, timeout=600,
                    )
                else:
                    proc = None
            except subprocess.TimeoutExpired:
                _log(log, "[v7备份] pg_dump 超时（600s）")
                tmp_dump.unlink(missing_ok=True)
                rc |= 1
                proc = None
            if proc is None:
                tmp_dump.unlink(missing_ok=True)
            elif proc.returncode != 0:
                _log(log, f"[v7备份] pg_dump 失败 rc={proc.returncode}: {(proc.stderr or '').strip()[:300]}")
                tmp_dump.unlink(missing_ok=True)
                rc |= 1
            else:
                os.chmod(tmp_dump, 0o600)
                tmp_dump.replace(dump_file)
                _log(log, f"[v7备份] pg_dump 完成：{dump_file.name} ({human(dump_file.stat().st_size)})")
                # 清理超过 keep_days 天的旧本地 dump
                cutoff = time.time() - keep_days * 86400
                for old in pg_dir.glob("socialwork-v7-*.dump"):
                    if old != dump_file and old.stat().st_mtime < cutoff:
                        old.unlink(missing_ok=True)
                cmd = ["copy", str(pg_dir), f"{dest_root}/v7备份/db",
                       "--include", "socialwork-v7-*.dump",
                       "--transfers", "2", "--stats", "15s", "--stats-one-line",
                       "--log-level", "INFO"]
                rc |= rclone(cmd, log=log)
    else:
        _log(log, "[v7备份] 跳过 pg_dump（未找到 pg_dump 或 DSN）")

    # 2. 内容寻址 blobs/ 增量同步
    blobs_dir = SW_ROOT / "blobs"
    if blobs_dir.is_dir():
        _log(log, f"\n=== v7 blobs/ → {DEFAULT_DEST}/v7备份/blobs ===")
        cmd = ["copy", str(blobs_dir), f"{dest_root}/v7备份/blobs",
               "--transfers", str(transfers),
               "--stats", "15s", "--stats-one-line", "--log-level", "INFO"]
        if dry_run:
            cmd.append("--dry-run")
        rc |= rclone(cmd, log=log)
    return rc


def run_upload(projects=None, include_top=True, top_groups=None,
               dry_run=False, transfers=8, log=None, verify=True,
               include_v7: bool = True) -> int:
    """上传（增量）。verify=True 时上传前后各校验一次，防止漏传/重复。"""
    dest_root = f"{DEFAULT_REMOTE}:{DEFAULT_DEST}"
    rc = 0
    if include_v7 and not projects:
        rc |= backup_v7_state(dest_root, dry_run=dry_run, transfers=transfers, log=log)
    for name, year, items, pdir in gather_projects(projects):
        if not year:
            _log(log, f"跳过 {name}：无法从 yaml 解析 project.period.start 年份")
            continue
        dest = f"{dest_root}/{year}/{name}"
        _log(log, f"\n=== {name} → {DEFAULT_DEST}/{year}/{name}（{len(items)} 个）===")
        if verify and not dry_run:
            check_one(pdir, dest, items, log=log)  # 上传前仅记录差异，不计入失败
        rc |= copy_one(pdir, dest, items, dry_run=dry_run,
                       transfers=transfers, log=log)
        if verify and not dry_run:
            rc |= check_one(pdir, dest, items, log=log)
    if include_top:
        top_items, _ = gather_top(top_groups)
        _log(log, f"\n=== 顶层资料 → {DEFAULT_DEST}/共享资料（{len(top_items)} 个）===")
        rc |= copy_one(SW_ROOT, f"{dest_root}/共享资料", top_items,
                       dry_run=dry_run, transfers=transfers, log=log)
    return rc


def run_check(projects=None, log=None) -> int:
    dest_root = f"{DEFAULT_REMOTE}:{DEFAULT_DEST}"
    rc = 0
    for name, year, items, pdir in gather_projects(projects):
        if not year:
            continue
        rc |= check_one(pdir, f"{dest_root}/{year}/{name}", items, log=log)
    return rc


def remote_about(remote=DEFAULT_REMOTE):
    rc, out, err = rclone(["about", f"{remote}:"], capture=True)
    return {"ok": rc == 0, "raw": (out + err).strip()}


def remote_tree(remote=DEFAULT_REMOTE, path=DEFAULT_DEST):
    rc, out, err = rclone(["lsf", f"{remote}:{path}", "-R", "--files-only"], capture=True)
    lines = [x for x in out.splitlines() if x.strip()]
    return {"ok": rc == 0, "path": path, "count": len(lines), "files": lines}


# ---------- CLI ----------

def _parse_projects_arg(raw) -> list[str] | None:
    if not raw:
        return None
    if isinstance(raw, str):
        items = [x.strip() for x in raw.split(",") if x.strip()]
        return items or None
    return [str(x).strip() for x in raw if str(x).strip()] or None


def cmd_plan(args):
    projects = gather_projects(_parse_projects_arg(args.projects))
    top_items, _ = gather_top() if not args.skip_top else ([], [])
    print_plan(projects, top_items, args.skip_top)


def cmd_upload(args):
    rc = run_upload(projects=args.projects, include_top=not args.skip_top,
                    top_groups=(args.top.split(",") if args.top else None),
                    dry_run=args.dry_run, transfers=args.transfers)
    sys.exit(rc)


def cmd_check(args):
    sys.exit(run_check(projects=args.projects))


def main():
    ap = argparse.ArgumentParser(description="社工文档 → Google Drive 备份（rclone 封装）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan")
    p.add_argument("--projects")
    p.add_argument("--skip-top", action="store_true")
    p.set_defaults(func=cmd_plan)

    p = sub.add_parser("upload")
    p.add_argument("--projects")
    p.add_argument("--top")
    p.add_argument("--skip-top", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--transfers", type=int, default=8)
    p.set_defaults(func=cmd_upload)

    p = sub.add_parser("check")
    p.add_argument("--projects")
    p.set_defaults(func=cmd_check)

    args = ap.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
