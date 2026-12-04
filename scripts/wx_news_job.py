#!/usr/bin/env python3
"""公众号时事任务：消费 URL 队列 → wx_news.py → 入库。"""
import argparse, contextlib, fcntl, json, os, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
TZ = timezone(timedelta(hours=8))
SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("SOCIAL_WORK_ROOT") or "/srv/social-work")
DEFAULTS = {"queue": {"max_per_run": 20}}
# 退出码：0 全部成功（含无待处理）/ 2 启动前就出错（配置缺失等）/ 4 部分条目失败
EXIT_PARTIAL = 4

def log(msg):
    print(f"[{datetime.now(TZ):%Y-%m-%d %H:%M:%S}] {msg}", file=sys.stderr, flush=True)
def load_yaml(path):
    """读 YAML（审计 P4：原来手写了个简化解析器，同文件 167 行其实已经在 import yaml）。

    手写版对多行字符串、引号内 # 号、行内注释的处理都不完整，配置一复杂就静默解析错。
    """
    import yaml

    data = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    return data if isinstance(data, dict) else {}


def merge(base, over):
    out = dict(base)
    for k, v in (over or {}).items():
        out[k] = merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out

def load_config(path):
    p = Path(path) if path else Path(__file__).resolve().parent.parent / "config" / "wechat-news.yaml"
    if path and not p.is_file(): raise FileNotFoundError(f"配置文件不存在：{p}")
    if not p.is_file():
        log(f"未找到配置 {p}，使用内置默认值")
        return merge(DEFAULTS, {})
    return merge(DEFAULTS, load_yaml(p))

# ---------- URL 队列（未登录公众号后台时） ----------

@contextlib.contextmanager
def queue_locked(root):
    state = Path(root) / "state"
    state.mkdir(parents=True, exist_ok=True)
    fd = os.open(state / ".queue.lock", os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try: fcntl.flock(fd, fcntl.LOCK_UN)
        finally: os.close(fd)

def queue_load(root):
    try:
        data = json.loads((Path(root) / "state" / "ingest_queue.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("items") if isinstance(data, dict) else None
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

def queue_save(root, items):
    path = Path(root) / "state" / "ingest_queue.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)

def run_queue(cfg, dry_run=False):
    """消费 state/ingest_queue.json 的 pending 项；返回进程退出码。"""
    with queue_locked(ROOT):
        pending = [x for x in queue_load(ROOT) if x.get("status") == "pending"]
    limit = int((cfg.get("queue") or {}).get("max_per_run") or 20)
    pending = pending[:limit]
    if dry_run:
        for item in pending:
            print(str(item.get("url") or ""), flush=True)
        return 0
    import wx_ingest
    done = failed = 0
    for item in pending:
        url = str(item.get("url") or "")
        category = str(item.get("category") or "时事资讯")
        try:
            wx_ingest.ingest(url, category, root=ROOT, scripts=SCRIPT_DIR)
            status, message = "done", ""
            done += 1
        except wx_ingest.DuplicateError:
            # 链接早已入库：算成功跳过，不污染失败计数
            status, message = "done", "已入库（跳过）"
            done += 1
        except Exception as exc:  # noqa: BLE001 - 单条失败不中断整批
            status, message = "failed", str(exc)[-300:]
            failed += 1
        with queue_locked(ROOT):
            items = queue_load(ROOT)
            for it in items:
                if str(it.get("url") or "") == url:
                    it["status"], it["message"] = status, message
            queue_save(ROOT, items)
    # 审计 P1：原先进程固定返回 0，队列里明明有 failed 条目 systemd 仍显示成功。
    # 退出码约定与 wx.py 的解析、systemd 判定共用：0 全成 / 4 部分失败 / 2 启动错。
    code = 0 if failed == 0 else EXIT_PARTIAL
    log(f"处理 {len(pending)} / 新增 {done} / 失败 {failed} / EXIT={code}")
    return code

def main():
    ap = argparse.ArgumentParser(description="公众号时事任务：消费 URL 队列 → 生成 md → 入库")
    ap.add_argument("--config", metavar="PATH")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--items-json", metavar="PATH", help="已废弃，忽略")
    args = ap.parse_args()
    try: cfg = load_config(args.config)
    except FileNotFoundError as e:
        log(f"  ! {e}"); log("EXIT=2"); return 2
    return run_queue(cfg, dry_run=args.dry_run)
if __name__ == "__main__":
    sys.exit(main())
