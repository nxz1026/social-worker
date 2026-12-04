#!/usr/bin/env python3
"""公众号时事任务：消费 URL 队列 → wx_news.py → 入库。"""
import argparse, contextlib, fcntl, json, os, shutil, subprocess, sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
TZ = timezone(timedelta(hours=8))
SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("SOCIAL_WORK_ROOT") or "/srv/social-work")
WX_NEWS = SCRIPT_DIR / "wx_news.py"
STATE = Path("/home/ubuntu/DSH/sw-wechat-bridge/state")
INBOX = ROOT / "inbox"
SCAN = ROOT / "scripts" / "scan-inbox.py"
DEFAULTS = {"queue": {"max_per_run": 20}}

def log(msg):
    print(f"[{datetime.now(TZ):%Y-%m-%d %H:%M:%S}] {msg}", file=sys.stderr, flush=True)
# ---------- 极简 YAML（只覆盖本配置的 map/list/标量，不新增依赖） ----------

def _scalar(s):
    s = s.strip()
    if s == "[]": return []
    if s == "{}": return {}
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'": return s[1:-1]
    if s in ("", "~", "null", "Null", "NULL"): return None
    if s.lower() in ("true", "false"): return s.lower() == "true"
    for cast in (int, float):
        try: return cast(s)
        except ValueError: pass
    return s

def load_yaml(path):
    lines = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if line.strip(): lines.append((len(line) - len(line.lstrip()), line.strip()))
    root = {}
    stack = [(-1, root)]
    for i, (ind, s) in enumerate(lines):
        # 缩进列表项允许与父键同缩进（yaml 默认 dump 布局）：此时不能把父列表弹掉。
        while stack[-1][0] >= ind:
            if stack[-1][0] == ind and s.startswith("- ") and isinstance(stack[-1][1], list):
                break
            stack.pop()
        parent = stack[-1][1]
        if s.startswith("- "):
            item = s[2:].strip()
            # YAML map 的冒号后必须有空白或行尾，"09:10" 这类纯标量不能当 map 拆。
            if ":" in item and (item.endswith(":") or ": " in item):
                k, v = item.split(":", 1)
                d = {k.strip(): _scalar(v)}
                parent.append(d); stack.append((ind, d))
            else: parent.append(_scalar(item))
        else:
            k, v = s.split(":", 1)
            k, v = k.strip(), v.strip()
            if v: parent[k] = _scalar(v)
            else:
                nxt = lines[i + 1][1] if i + 1 < len(lines) and lines[i + 1][0] >= ind else ""
                child = [] if nxt.startswith("- ") else {}
                parent[k] = child; stack.append((ind, child))
    return root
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
    log(f"处理 {len(pending)} / 新增 {done} / 失败 {failed} / EXIT=0")
    return 0

# ---------- 生成 / 入库 ----------

def generate(urls, out_dir, model=""):
    cmd = [sys.executable, str(WX_NEWS)]
    for u in urls: cmd += ["--url", u]
    cmd += ["--out-dir", str(out_dir), "--summary-model", model, "--json"]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    try: gen = json.loads(r.stdout)
    except json.JSONDecodeError: gen = []
    return {g.get("url"): g for g in gen if isinstance(g, dict)}, r

def ingest(md, project, category):
    INBOX.mkdir(parents=True, exist_ok=True)
    dest = INBOX / md.name
    shutil.copyfile(md, dest)
    dest.with_name(dest.name + ".meta.json").write_text(
        json.dumps({"project": project, "category": category}, ensure_ascii=False), encoding="utf-8")
    # scan-inbox 的 --only 匹配相对 inbox/ 的路径；传 "inbox/x.md" 会匹配不到并改为处理全部
    r = subprocess.run(["python3", str(SCAN), "--only", md.name, "--no-pull", "--no-feishu",
                        "--no-cognify", "--verbose"], cwd="/srv/social-work",
                       capture_output=True, text=True, timeout=900)
    if r.returncode != 0:
        raise RuntimeError(f"scan-inbox rc={r.returncode}: {(r.stderr or r.stdout)[-300:]}")

def manifest_md(name: str) -> str | None:
    """从台账里找刚入库那条的 vault md 相对路径。"""
    try:
        import yaml
        data = yaml.safe_load((ROOT / "state/manifest.yaml").read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        return None
    for ent in (data.get("files") or {}).values():
        if isinstance(ent, dict) and ent.get("name") == name and ent.get("md"):
            return ent["md"]
    return None

def cognee_index(md_name: str, dataset: str) -> None:
    """把刚入库的 md 立刻镜像进 Cognee，不等 15 分钟的全库对账。

    失败只告警不抛出：文章已在台账/vault 里，下一次 reconcile 兜底。
    """
    rel = manifest_md(md_name)
    if not rel:
        log(f"  ! 台账里没找到 {md_name} 的 md，跳过 Cognee 建图")
        return
    add = subprocess.run([sys.executable, str(SCRIPT_DIR / "cognee.py"), "add",
                          "--dataset", dataset, rel], cwd=str(ROOT),
                         capture_output=True, text=True, timeout=600)
    if add.returncode != 0:
        log(f"  ! Cognee add 失败：{(add.stderr or add.stdout)[-200:]}")
        return
    cog = subprocess.run([sys.executable, str(SCRIPT_DIR / "cognee.py"), "cognify",
                          "--dataset", dataset], cwd=str(ROOT),
                         capture_output=True, text=True, timeout=1800)
    if cog.returncode != 0:
        log(f"  ! Cognee cognify 失败：{(cog.stderr or cog.stdout)[-200:]}")
    else:
        log(f"  · 已建图：{dataset} ← {rel}")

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
