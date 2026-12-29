#!/usr/bin/env python3
"""审计日志 → 人读摘要。

读 state/audit/YYYY-MM-DD.jsonl（由 audit_log.append() 写入），
输出当日归档情况；`--send` 发飞书汇总。

用法
  python3 scripts/audit.py                      # 今天
  python3 scripts/audit.py --date 2026-11-06
  python3 scripts/audit.py --date 2026-11-06 --send
  python3 scripts/audit.py --date 2026-11-06 --json
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import yaml

SCRIPT_DIR = Path(__file__).resolve().parent

TZ = timezone(timedelta(hours=8))

IMAGE_ACTIONS = {"archive_only", "ocr", "vision"}
ACTION_LABEL = {"archive_only": "只存档", "ocr": "OCR", "vision": "识图"}

# status → 归类
FAIL_STATUS = {"unsupported", "error", "failed"}


def load_records(root, date: str) -> list[dict]:
    p = Path(root) / "state" / "audit" / f"{date}.jsonl"
    if not p.is_file():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return out


def hhmm(ts: str) -> str:
    try:
        return datetime.fromisoformat(ts).strftime("%H:%M:%S")
    except Exception:
        return (ts or "")[-8:]


def project_labels(root) -> dict:
    """项目 key → 中文标签（feishu-flow.yaml 的 projects.<key>.label）。"""
    p = Path(root) / "feishu-flow.yaml"
    if not p.is_file():
        return {}
    try:
        cfg = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return {}
    return {k: v.get("label", k) for k, v in (cfg.get("projects") or {}).items()
            if isinstance(v, dict)}


def load_manifest_done_shas(root) -> set[str]:
    """台账里已经归档成功的 sha256 集合。

    用途：审计日志是**流水**，同一天可能先失败落 `_待确认`、后来又重新归档成功；
    22:00 汇总如果只回放日志，就会把已经处理完的文件继续报成「待兜底」。
    这里按 sha256 对照台账，把已完成的历史记录排除掉。
    """
    p = Path(root) / "state" / "manifest.yaml"
    if not p.is_file():
        return set()
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception:
        return set()
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict):
        return set()
    return {str(rec.get("sha256")) for rec in files.values()
            if isinstance(rec, dict)
            and rec.get("status") == "done"
            and rec.get("sha256")}


def summarize(records: list[dict], labels: dict | None = None,
              done_shas: set[str] | None = None) -> dict:
    labels = labels or {}
    done_shas = set(done_shas or ())
    docs = [r for r in records if r.get("action") not in IMAGE_ACTIONS]
    imgs = [r for r in records if r.get("action") in IMAGE_ACTIONS]
    ok_docs = [r for r in docs if r.get("status") == "done"]

    def _deleted_after(r: dict) -> bool:
        """这条记录之后有没有同文件/同 sha 的删除记录（有 ⇒ 已处理，别再报）。"""
        ts = str(r.get("ts") or "")
        sha = str(r.get("sha256") or "")
        f = str(r.get("file") or "")
        for d in records:
            if d.get("status") != "deleted":
                continue
            dts = str(d.get("ts") or "")
            if ts and dts and dts <= ts:
                continue
            if sha and str(d.get("sha256") or "") == sha:
                return True
            if not sha and str(d.get("file") or "") == f:
                return True
        return False

    def _already_done(r: dict) -> bool:
        sha = str(r.get("sha256") or "")
        return (bool(sha) and sha in done_shas) or _deleted_after(r)

    failed_all = [r for r in records if r.get("status") in FAIL_STATUS
                  or (r.get("status") == "pending" and r.get("error"))]
    pending_all = [r for r in records if r.get("status") == "pending_review"]
    failed = [r for r in failed_all if not _already_done(r)]
    pending_review = [r for r in pending_all if not _already_done(r)]
    stale = [r for r in failed_all + pending_all if _already_done(r)]

    converter = Counter(r.get("converter") or "?" for r in ok_docs)
    projects = Counter(labels.get(r.get("project") or "", r.get("project") or "待确认")
                       for r in records)
    categories = Counter((r.get("category") or "待确认") for r in records)
    actions = Counter(ACTION_LABEL.get(r.get("action"), "?") for r in imgs)
    return {
        "total": len(records),
        "docs": len(docs),
        "docs_ok": len(ok_docs),
        "converter": dict(converter),
        "imgs": len(imgs),
        "actions": dict(actions),
        "projects": dict(projects),
        "categories": dict(categories),
        "failed": failed,
        "pending_review": pending_review,
        "stale": stale,
    }


def _label(rec: dict, mask: bool) -> str:
    """飞书汇总用脱敏名；本机 stdout 保留原名便于定位。"""
    if mask:
        return str(rec.get("display") or rec.get("file") or "")
    return str(rec.get("file") or "")


def render(s: dict, date: str, mask: bool = False) -> str:
    lines = [f"=== {date} 审计 ===", f"收到 {s['total']} 个文件"]
    if s["docs"]:
        conv = " / ".join(f"{k} {v}" for k, v in sorted(s["converter"].items()))
        lines.append(f"  文档 {s['docs']}：成功 {s['docs_ok']}"
                     + (f"（{conv}）" if conv else ""))
    if s["imgs"]:
        act = " / ".join(f"{k} {v}" for k, v in sorted(s["actions"].items()))
        lines.append(f"  图片 {s['imgs']}：{act}")
    if s["projects"]:
        lines.append("  项目分布：" + " / ".join(
            f"{k} {v}" for k, v in sorted(s["projects"].items(),
                                          key=lambda kv: (-kv[1], kv[0] == "待确认", kv[0]))))
    if s["categories"]:
        lines.append("  类别分布：" + " / ".join(
            f"{k} {v}" for k, v in sorted(s["categories"].items(),
                                          key=lambda kv: (-kv[1], kv[0] == "待确认", kv[0]))))
    if s["failed"]:
        lines.append(f"失败 {len(s['failed'])}")
        for r in s["failed"]:
            lines.append(f"  [{hhmm(r.get('ts',''))}] {_label(r, mask)} — "
                         f"{r.get('error') or r.get('status','')}")
    if s["pending_review"]:
        lines.append(f"待兜底 {len(s['pending_review'])}")
        for r in s["pending_review"]:
            # note：M10 起手写/图片资料「文件名无日期/单位」也落这里，原因写在 note
            why = r.get("note") or f"项目无法判定，落 _待确认/{r.get('category','')}/"
            lines.append(f"  [{hhmm(r.get('ts',''))}] {_label(r, mask)} — {why}")
    if not s["failed"] and not s["pending_review"]:
        lines.append("无失败、无待兜底")
    if s.get("stale"):
        lines.append(f"（已排除 {len(s['stale'])} 条后来已归档/删除的历史记录）")
    return "\n".join(lines)


def summarize_v7(root, date: str) -> dict:
    """从 v7 PostgreSQL 汇总当日资产、审阅状态、收件箱、红灯与本地备份概况。"""
    repo_root = Path(__file__).resolve().parent.parent
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    import psycopg
    from engine.db_helpers import load_dsn
    from engine.v7 import audit_engine

    root_path = Path(root)
    dsn = load_dsn(root_path)
    start_dt = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=TZ).astimezone(timezone.utc)
    end_dt = start_dt + timedelta(days=1)

    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM v7_projects")
            n_projects = int(cur.fetchone()[0])
            cur.execute("SELECT COUNT(*) FROM v7_service_units")
            n_units = int(cur.fetchone()[0])
            cur.execute(
                "SELECT COUNT(*) FROM v7_assets WHERE created_at >= %s AND created_at < %s",
                (start_dt, end_dt),
            )
            today_assets = int(cur.fetchone()[0])
            cur.execute(
                "SELECT action, COUNT(*) FROM audit_log WHERE ts >= %s AND ts < %s GROUP BY action ORDER BY 2 DESC LIMIT 5",
                (start_dt, end_dt),
            )
            top_actions = [(str(r[0]), int(r[1])) for r in cur.fetchall()]
            cur.execute("SELECT COUNT(*) FROM v7_inbox_items WHERE status = 'pending'")
            pending_inbox = int(cur.fetchone()[0])
            cur.execute("SELECT workflow_stage, COUNT(*) FROM v7_service_units GROUP BY workflow_stage")
            stage_counts = {str(r[0]): int(r[1]) for r in cur.fetchall()}
            cur.execute("SELECT id FROM v7_service_units")
            unit_ids = [str(r[0]) for r in cur.fetchall()]
        red_units = 0
        red_total = 0
        blobs_root = root_path / "blobs"
        for uid in unit_ids:
            try:
                rep = audit_engine.run_unit_audit(conn, uid, blobs_root=blobs_root)
                rcnt = len(rep.get("red_lights") or [])
                if rcnt:
                    red_units += 1
                    red_total += rcnt
            except Exception:
                continue

    pg_dir = root_path / "state" / "pg-backups"
    dumps = sorted(pg_dir.glob("socialwork-v7-*.dump"), key=lambda p: p.stat().st_mtime, reverse=True) if pg_dir.is_dir() else []
    latest_dump = f"{dumps[0].name} ({dumps[0].stat().st_size / 1024:.0f} KB)" if dumps else "暂无"
    return {
        "mode": "v7",
        "date": date,
        "projects": n_projects,
        "units": n_units,
        "today_assets": today_assets,
        "top_actions": top_actions,
        "pending_inbox": pending_inbox,
        "submitted": stage_counts.get("submitted", 0),
        "changes_requested": stage_counts.get("changes_requested", 0),
        "red_units": red_units,
        "red_total": red_total,
        "latest_dump": latest_dump,
    }


def render_v7(s: dict, date: str) -> str:
    lines = [
        f"=== {date} v7 工作台日报 ===",
        f"项目 {s['projects']} 个 / 服务单元 {s['units']} 个",
        f"今日新增资产 {s['today_assets']} 份 / 待确认收件箱 {s['pending_inbox']} 项",
        f"待督导审阅 {s['submitted']} 个 / 需退回修改 {s['changes_requested']} 个",
        f"存在红灯单元 {s['red_units']} 个（共 {s['red_total']} 项红灯）",
        f"最新本地 PG 备份：{s['latest_dump']}",
    ]
    if s.get("top_actions"):
        lines.append("今日主要操作：" + " / ".join(f"{k} {v}" for k, v in s["top_actions"]))
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description="审计日志摘要")
    ap.add_argument("--date", help="YYYY-MM-DD（默认今天）")
    ap.add_argument("--root", default="/srv/social-work")
    ap.add_argument("--send", action="store_true", help="发飞书汇总")
    ap.add_argument("--json", action="store_true", help="输出原始统计 JSON")
    ap.add_argument("--legacy", action="store_true", help="强制使用旧版 jsonl 日志模式")
    a = ap.parse_args()

    date = a.date or datetime.now(TZ).strftime("%Y-%m-%d")
    try:
        datetime.strptime(date, "%Y-%m-%d")
    except ValueError:
        print(f"日期格式不对：{date}（要 YYYY-MM-DD）", file=sys.stderr)
        return 2

    s = None
    is_v7 = False
    if not a.legacy:
        try:
            s = summarize_v7(a.root, date)
            is_v7 = True
        except Exception as exc:
            print(f"audit: v7 汇总失败：{exc}", file=sys.stderr)
            return 1

    if s is None:
        records = load_records(a.root, date)
        s = summarize(records, project_labels(a.root), load_manifest_done_shas(a.root))

    if a.json:
        print(json.dumps(s, ensure_ascii=False, indent=2))
        return 0

    text = render_v7(s, date) if is_v7 else render(s, date)
    print(text)
    if a.send:
        # 延迟 import：不发送时不必依赖 notify.py
        import importlib.util
        spec = importlib.util.spec_from_file_location("notify", SCRIPT_DIR / "notify.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        masked = text if is_v7 else render(s, date, mask=True)
        ok = m.send(f"【社工工作台 {date}】\n{masked}", a.root)
        print("飞书：已发送" if ok else "飞书：发送失败（见上面日志）")
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
