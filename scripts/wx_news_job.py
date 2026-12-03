#!/usr/bin/env python3
"""公众号时事任务：列表 → 12h 窗口 → 去重 → wx_news.py → 入库。"""
import argparse, json, shutil, subprocess, sys, urllib.error, urllib.parse, urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
TZ = timezone(timedelta(hours=8))
CODEBUDDY = "/home/ubuntu/.nvm/versions/node/v24.22.3/bin/codebuddy"
SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = Path("/srv/social-work")
WX_NEWS = SCRIPT_DIR / "wx_news.py"
STATE = Path("/home/ubuntu/DSH/sw-wechat-bridge/state")
SEEN, FAKEID = STATE / "seen.json", STATE / "fakeid.json"
INBOX = Path("/srv/social-work/inbox")
SCAN = Path("/srv/social-work/scripts/scan-inbox.py")
OUT_ROOT = Path("/tmp/wx-news-job")
CATS = ("政策文件", "时事资讯")
DEFAULTS = {"exporter": {"base_url": "http://127.0.0.1:3100",
                         "authkey_file": "/home/ubuntu/DSH/sw-wechat-bridge/authkey.txt", "list_size": 20},
            "window": {"since_hours": 12},
            "accounts": [{"name": "成都社工", "fakeid": "", "project": "共享参考资料",
                          "categories": "政策文件|时事资讯"}]}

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

def norm_accounts(cfg):
    out = []
    accounts = cfg.get("accounts")
    if accounts is None: accounts = DEFAULTS["accounts"]
    for a in accounts:
        if not isinstance(a, dict) or not str(a.get("name") or "").strip(): continue
        if a.get("enabled", True) is False: continue
        cats = a.get("categories") or "政策文件|时事资讯"
        if isinstance(cats, str): cats = [c.strip() for c in cats.replace("|", ",").split(",") if c.strip()]
        cats = [c for c in cats if c in CATS] or list(CATS)
        out.append({"name": str(a["name"]).strip(), "fakeid": str(a.get("fakeid") or "").strip(),
                    "project": str(a.get("project") or "共享参考资料").strip(), "categories": cats})
    return out
# ---------- 时间 / 网络 ----------

def parse_time(v):
    if isinstance(v, (int, float)): return datetime.fromtimestamp(float(v), TZ)
    s = str(v or "").strip()
    if not s: return None
    if s.replace(".", "", 1).isdigit(): return datetime.fromtimestamp(float(s), TZ)
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M"):
        try: return datetime.strptime(s, fmt).replace(tzinfo=TZ)
        except ValueError: pass
    try:
        d = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return d.replace(tzinfo=TZ) if d.tzinfo is None else d.astimezone(TZ)
    except ValueError: return None

class ExporterError(Exception): pass

def api_get(base, path, params, key):
    url = base.rstrip("/") + path + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"X-Auth-Key": key, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            body = r.read().decode("utf-8", "replace")
            if r.status != 200: raise ExporterError(f"HTTP {r.status}: {body[:200]}")
    except urllib.error.HTTPError as e:
        raise ExporterError(f"HTTP {e.code}: {e.read().decode('utf-8', 'replace')[:200]}")
    except urllib.error.URLError as e:
        raise ExporterError(f"连接失败：{e.reason}")
    try: data = json.loads(body)
    except json.JSONDecodeError: raise ExporterError(f"返回非 JSON：{body[:200]}")
    ret = (data.get("base_resp") or {}).get("ret", 0)
    if ret != 0:
        raise ExporterError(f"resv 错误 ret={ret} err_msg={(data.get('base_resp') or {}).get('err_msg', '')}")
    return data

def get_fakeid(acc, cfg, key, write_cache):
    if acc["fakeid"]: return acc["fakeid"]
    cache = {}
    if FAKEID.is_file():
        try: cache = json.loads(FAKEID.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError): cache = {}
    if cache.get(acc["name"]): return cache[acc["name"]]
    data = api_get(cfg["exporter"]["base_url"], "/api/public/v1/account",
                   {"keyword": acc["name"], "begin": 0, "size": 5}, key)
    lst = data.get("list") or []
    hit = next((x for x in lst if x.get("nickname") == acc["name"]), lst[0] if lst else None)
    if not hit or not hit.get("fakeid"): raise ExporterError(f"未找到公众号「{acc['name']}」")
    if write_cache:
        STATE.mkdir(parents=True, exist_ok=True)
        cache[acc["name"]] = hit["fakeid"]
        FAKEID.write_text(json.dumps(cache, ensure_ascii=False, indent=1), encoding="utf-8")
    return hit["fakeid"]

def fetch_articles(acc, cfg, key, write_cache):
    fakeid = get_fakeid(acc, cfg, key, write_cache)
    data = api_get(cfg["exporter"]["base_url"], "/api/public/v1/article",
                   {"fakeid": fakeid, "begin": 0, "size": int(cfg["exporter"]["list_size"])}, key)
    return data.get("articles") or []
# ---------- 分类 / 去重 / 生成 / 入库 ----------

def classify(title, digest, allowed, model="hy3"):
    prompt = ("只回一个词：政策文件 或 时事资讯。\n"
              "政策文件＝上级政策原文、通知、办法、标准、官方法规解读；"
              "时事资讯＝行业动态、外地/本地项目案例报道、培训学习机会、招聘与活动通知。"
              "拿不准回 时事资讯。\n"
              f"标题：{title}\n摘要：{digest}")
    try:
        r = subprocess.run([CODEBUDDY, "-p", prompt, "--model", model, "--permission-mode", "auto",
                            "-y", "--output-format", "text"], capture_output=True, text=True, timeout=90)
    except (subprocess.TimeoutExpired, OSError) as e:
        log(f"  ! 分类失败（{e}），(分类降级) 时事资讯"); return "时事资讯", "fallback"
    out = (r.stdout or "").strip()
    hits = [c for c in CATS if c in out]
    if r.returncode != 0 or len(hits) != 1:
        log(f"  ! 分类返回不可判定（rc={r.returncode}，输出「{out[:40]}」），(分类降级) 时事资讯")
        return "时事资讯", "fallback"
    cat = hits[0]
    if cat not in allowed:
        log(f"  ! 分类 {cat} 不在账号允许类别 {allowed}，(分类降级) {allowed[0]}")
        return allowed[0], "fallback"
    return cat, "codebuddy"

def load_seen():
    if not SEEN.is_file(): return {}
    try: return json.loads(SEEN.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError): return {}

def save_seen(seen):
    cutoff = datetime.now(TZ) - timedelta(days=30)
    keep = {}
    for link, ts in seen.items():
        try:
            d = datetime.fromisoformat(ts)
            d = d.replace(tzinfo=TZ) if d.tzinfo is None else d
            if d >= cutoff: keep[link] = ts
        except (TypeError, ValueError): keep[link] = ts
    STATE.mkdir(parents=True, exist_ok=True)
    SEEN.write_text(json.dumps(keep, ensure_ascii=False, indent=1), encoding="utf-8")

def safe_name(title):
    s = "".join("-" if c in '\\/:*?"<>|\n\r\t' else c for c in title).strip()
    return s[:60] or "untitled"

def load_items(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return data if isinstance(data, list) else (data.get("articles") or [])

def generate(urls, out_dir, model="hy3"):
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
    ap = argparse.ArgumentParser(description="公众号时事任务：列表 → 窗口 → 去重 → 生成 md → 入库")
    ap.add_argument("--config", metavar="PATH")
    ap.add_argument("--since-hours", type=float)
    ap.add_argument("--account", metavar="NAME")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--items-json", metavar="PATH")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    try: cfg = load_config(args.config)
    except FileNotFoundError as e:
        log(f"  ! {e}"); log("EXIT=2"); return 2
    accs = norm_accounts(cfg)
    if args.items_json and not args.account: accs = accs[:1]
    if args.account:
        accs = [a for a in accs if a["name"] == args.account]
        if not accs: log(f"  ! 配置里没有账号「{args.account}」"); log("EXIT=2"); return 2
    if not accs:
        log("  ! 没有启用的账号（config/wechat-news.yaml 的 accounts）"); log("EXIT=2"); return 2
    model = str(cfg.get("summary_model") or "hy3").strip() or "hy3"
    key = ""
    if not args.items_json:
        kp = Path(cfg["exporter"]["authkey_file"])
        if not kp.is_file() or not kp.read_text(encoding="utf-8").strip():
            log("未登录 exporter：请先在 Web 界面扫码（见 README）")
            log(f"  ! 缺少或为空的鉴权文件 {kp}"); log("EXIT=2"); return 2
        key = kp.read_text(encoding="utf-8").strip()
    since = args.since_hours if args.since_hours is not None else float(cfg["window"]["since_hours"])
    now = datetime.now(TZ)
    cutoff, future = now - timedelta(hours=since), now + timedelta(minutes=5)
    seen = load_seen()
    results, summary, failed = [], [], 0
    for acc in accs:
        try:
            raw = load_items(args.items_json) if args.items_json else fetch_articles(acc, cfg, key, not args.dry_run)
        except (ExporterError, OSError, json.JSONDecodeError) as e:
            log(f"  ! {acc['name']} 拉取失败：{e}"); log("EXIT=2"); return 2
        got = len(raw)
        inwin = []
        for a in raw:
            t = parse_time(a.get("create_time"))
            if t is None:
                log(f"  ! 时间无法解析，丢弃：{str(a.get('title') or '')[:30]} create_time={a.get('create_time')!r}")
            elif cutoff <= t <= future: inwin.append((a, t))
        if args.limit is not None: inwin = inwin[:args.limit]
        new, cats, fails, pending = 0, {c: 0 for c in CATS}, 0, []
        for a, t in inwin:
            link = str(a.get("link") or "").strip()
            title = str(a.get("title") or "").strip()
            rec = {"account": acc["name"], "title": title, "link": link, "create_time": t.isoformat(),
                   "duplicate": link in seen, "category": None, "category_source": None,
                   "status": "planned", "md": None}
            if not link:
                rec.update(status="failed", error="缺少 link"); fails += 1; results.append(rec); continue
            if rec["duplicate"]:
                rec["status"] = "duplicate"; log(f"  = 重复，跳过：{title[:40]}"); results.append(rec); continue
            cat, src = classify(title, str(a.get("digest") or "").strip(), acc["categories"], model)
            rec.update(category=cat, category_source=src); cats[cat] += 1; new += 1
            if args.dry_run:
                rec["md"] = str(OUT_ROOT / now.strftime("%Y%m%d") / f"{safe_name(title)}-{t.strftime('%Y%m%d')}.md")
                log(f"  · [dry-run] {acc['name']} | {cat} | {title[:40]} → {rec['md']}")
            else: pending.append(rec)
            results.append(rec)
        if pending:
            out_dir = OUT_ROOT / now.strftime("%Y%m%d")
            try: gen, r = generate([p["link"] for p in pending], out_dir, model)
            except subprocess.TimeoutExpired: gen, r = {}, None
            for rec in pending:
                g = gen.get(rec["link"]) or {}
                if g.get("error") or not g.get("file"):
                    rec.update(status="failed", error=g.get("error") or f"wx_news rc={getattr(r, 'returncode', -1)}")
                    fails += 1; continue
                rec["md"] = g["file"]
                try:
                    ingest(Path(g["file"]), acc["project"], rec["category"])
                    rec["status"] = "ingested"; seen[rec["link"]] = now.isoformat()
                    cognee_index(Path(g["file"]).name, acc["project"])
                except Exception as e:  # noqa: BLE001
                    rec.update(status="failed", error=str(e)); fails += 1
        failed += fails
        summary.append((acc["name"], got, len(inwin), new, cats["政策文件"], cats["时事资讯"], fails))
    if not args.dry_run: save_seen(seen)
    for name, got, win, new, pol, news, fails in summary:
        log(f"{name} | 抓到 {got} | 窗口内 {win} | 新增 {new} | 政策文件 {pol} / 时事资讯 {news} | 失败 {fails}")
    if args.json: print(json.dumps(results, ensure_ascii=False, indent=1))
    code = 3 if failed else 0
    log(f"EXIT={code}")
    return code
if __name__ == "__main__":
    sys.exit(main())
