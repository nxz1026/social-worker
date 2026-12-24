#!/usr/bin/env python3
"""Cognee 客户端（包装官方 cognee-cli）。

用法：
  cognee.py search "<查询>" [--type auto] [--dataset NAME] [--auto-dataset] [--top-k N]
  cognee.py add <宿主机路径> [--dataset NAME]
  cognee.py cognify [--dataset NAME]
  cognee.py datasets
  cognee.py status
  cognee.py prune [--days N] [--dry-run]

鉴权：读配置里的 key_file（默认 <root>/.cognee-key）里的 API key（X-Api-Key）。
路径：add 时自动把服务端 root 映射为容器内 container_root
      （默认 /srv/social-work → /host/social-work）。
配置：config/config.yaml，可用 --config 指定；SOCIAL_WORK_ROOT 覆盖 root。
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import yaml

_SCRIPTS_DIR = str(Path(__file__).resolve().parent.parent / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.append(_SCRIPTS_DIR)
from config import load_config

CLI = "/app/.venv/bin/cognee-cli"
API_URL = "http://127.0.0.1:8000"
# HTTP 检索超时（秒）。CHUNKS 实测 0.2–0.3s；带 LLM 合成的类型 10–30s，
# 留足余量但不至于让单个数据集把整条请求拖死（工作台侧另有总超时）。
SEARCH_TIMEOUT = 120

CFG = None


def get_config():
    """延迟加载，--help 时不必依赖配置文件存在。"""
    global CFG
    if CFG is None:
        CFG = load_config()
    return CFG


SEARCH_TYPES = [
    "CHUNKS", "CHUNKS_LEXICAL", "SUMMARIES", "GRAPH_COMPLETION",
    "HYBRID_COMPLETION", "RAG_COMPLETION", "CODE", "CYPHER",
    "GRAPH_REPORT", "BROAD", "SKILLS", "TEMPORAL",
]
# M7：检索参数下沉。--type 默认 auto，由 pick_type 按查询形态选；
# --auto-dataset 按查询里的项目关键词选数据集。
AUTO = "auto"
_DATE_RE = re.compile(r"(19|20)\d{2}|\d{4}[-/年]\d{1,2}|\d{1,2}月|\d{1,2}日")


def pick_type(query: str) -> str:
    """按查询形态选检索类型（M7）。"""
    q = (query or "").strip()
    if _DATE_RE.search(q):
        return "TEMPORAL"
    if any(ch in q for ch in ('"', "“", "”", "「", "」", "'", "‘", "’")):
        return "CHUNKS_LEXICAL"
    return "CHUNKS"


def pick_dataset(query: str, cfg, config_dir: Path = None):
    """按查询里的项目关键词选数据集（M7）。判不了返回 None = 搜全部。

    唯一最高分才返回；并列或没命中都返回 None。
    """
    cfg_dir = Path(config_dir) if config_dir else (
        cfg.path.parent if getattr(cfg, "path", None) else Path("/srv/social-work/config"))
    alias_file = cfg_dir / "project_aliases.yaml"
    if not alias_file.is_file():
        return None
    try:
        data = yaml.safe_load(alias_file.read_text(encoding="utf-8")) or {}
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    datasets = getattr(cfg, "datasets", {}) or {}
    q = query or ""
    scores = {}
    for key, words in data.items():
        if not isinstance(words, list):
            continue
        hits = sum(q.count(str(w)) for w in words if w)
        if hits:
            scores[key] = hits
    if not scores:
        return None
    ranked = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    if len(ranked) > 1 and ranked[0][1] == ranked[1][1]:
        return None                      # 并列 → 交给全库检索
    key = ranked[0][0]
    # 项目 key 与数据集名按约定同名；配置里显式给了映射就用映射
    return datasets.get(key) or key


def load_key():
    key_file = get_config().key_file
    try:
        key = key_file.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        sys.exit(f"缺少 {key_file}，请先在服务端创建 API key")
    if not key:
        sys.exit(f"{key_file} 为空")
    return key


def run(args, key, timeout=900):
    # 审计 P1-B：密钥不能进 argv。`docker exec -e COGNEE_API_KEY=...` 会让
    # 同机任何用户 `ps aux` 直接看到密钥（curl -H 同理）。改成从环境变量继承：
    # docker exec 不在 -e 里给值时会透传调用方的同名环境变量。
    cmd = ["docker", "exec", "-e", "COGNEE_API_KEY", get_config().container,
           CLI, "--api-url", API_URL] + args
    env = {**os.environ, "COGNEE_API_KEY": key}
    proc = subprocess.run(cmd, capture_output=True, text=True,
                          timeout=timeout, env=env)
    if proc.returncode != 0:
        sys.stderr.write((proc.stderr or "") + (proc.stdout or ""))
        sys.exit(proc.returncode)
    return proc.stdout


def _docker_py(code, *argv, timeout=900):
    """在 cognee 容器里跑一段 python。

    sqlite 文件在容器卷里、属 root，宿主机改不动，运维类清理只能进容器做。
    """
    cmd = ["docker", "exec", get_config().container, "python3", "-c", code, *argv]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        sys.stderr.write((proc.stderr or "") + (proc.stdout or ""))
        sys.exit(proc.returncode)
    return proc.stdout


# pipeline_runs 清理：只留最近 N 天，但两类行永远留 ——
#   1) 每个数据集每条流水线（cognify_pipeline / add_pipeline …）的最新一条：
#      数据集状态接口读的就是 `<dataset, pipeline_name>` 最新那条；
#   2) 每个数据集最新一条整体（保住"这个数据集最近还在动"这条线）。
# 否则一个休眠超过 N 天的数据集，最新 cognify 行被删，状态会变成查不到。
_PRUNE_SQL = """
import datetime, os, sqlite3, sys

db = "/cognee-storage/system/databases/cognee_db"
days = int(sys.argv[1])
dry = sys.argv[2] == "1"
cutoff = (datetime.datetime.now() - datetime.timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")

# pipeline_runs 的 run 行是活数据（状态接口要读），其余是流水账，按时间一刀切。
# 保护：每个数据集每条流水线最新一条 + 每个数据集整体最新一条。
keep = ("select id from ("
        "select id, "
        "row_number() over (partition by dataset_id, pipeline_name "
        "order by created_at desc, id desc) rn_name, "
        "row_number() over (partition by dataset_id order by created_at desc, id desc) rn_ds "
        "from pipeline_runs) where rn_name = 1 or rn_ds = 1")

# 只清「访问 / 运行流水账」这类每请求写一行的日志表。
# 不清：data、datasets（文档本体），acls/permissions/users 等权限表，
# provenance_*（资料溯源链）、graph_metrics（图快照指标）—— 这些是资料属性，
# 只在入库/建图时增长，按访问日志清掉会让老文档丢掉溯源。
targets = [
    ("results", "created_at", None),
    ("queries", "created_at", None),
    ("session_records", "started_at", None),
    ("session_model_usage", "updated_at", None),
    ("pipeline_runs", "created_at", "id not in (%s)" % keep),
]

c = sqlite3.connect(db, timeout=60)
c.execute("PRAGMA busy_timeout=60000")
have = {r[0] for r in c.execute("select name from sqlite_master where type = 'table'")}
plan = [(t, col, extra, "%s < ?" % col + (" and " + extra if extra else ""))
        for t, col, extra in targets if t in have]

print("清理窗口：保留 %d 天（截止 %s）" % (days, cutoff))
total = 0
for table, _col, _extra, where in plan:
    n = c.execute("select count(*) from %s where %s" % (table, where), (cutoff,)).fetchone()[0]
    total += n
    print("  %-26s 待删 %6d 行" % (table, n))
if dry or total == 0:
    c.close()
    print("合计待删 %d 行%s" % (total, "（dry-run，未改库）" if dry else "（无过期数据）"))
    sys.exit(0)

before = os.path.getsize(db)
for table, _col, _extra, where in plan:
    n = c.execute("delete from %s where %s" % (table, where), (cutoff,)).rowcount
    print("  %-26s 已删 %6d 行" % (table, n))
c.commit()
c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
c.execute("VACUUM")
c.close()
print("cognee_db: %.1fMB -> %.1fMB" % (before / 1e6, os.path.getsize(db) / 1e6))
"""



def to_container(path):
    """相对路径按服务端 root 解析，再映射成容器内路径。"""
    cfg = get_config()
    host_root = cfg.root
    if not path.startswith("/"):
        path = str(host_root / path.lstrip("./"))
    try:
        rel = Path(path).relative_to(host_root)
    except ValueError:
        return path
    return str(Path(cfg.container_root) / rel)


def extract_results(data, out):
    """解析 cognee-cli search 返回的 list[dataset]。

    CHUNKS/SUMMARIES 的 search_result 是 dict（含 text/document_name/score）；
    GRAPH_COMPLETION 的 search_result 是纯字符串列表。
    """
    for ds in data if isinstance(data, list) else []:
        if not isinstance(ds, dict):
            continue
        for item in ds.get("search_result") or []:
            if isinstance(item, str):
                if item.strip():
                    out.append(("(直接回答)", None, item))
            elif isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str) and text.strip():
                    name = item.get("document_name") or item.get("document_id") or "?"
                    out.append((name, item.get("score"), text))


def _http_search(query, qtype, dataset, top_k, key):
    """POST /api/v1/search，返回与 cognee-cli 同形的 list[dataset]。

    不再走 `docker exec cognee-cli search`：每次 exec 都要新起进程并导入
    cognee（约 10 秒），而同样的检索走 HTTP 只要 0.2–0.3 秒（实测 2026-12-03，
    同一份索引、同一批 chunk、同样带 document_name/score）。
    """
    payload = {"query": query, "searchType": qtype}
    if dataset:
        payload["datasets"] = [dataset]
    # 服务端默认 topK=15，而 cognee-cli 原来默认 10。这里显式给 10，保证换
    # 通道后返回条数与之前完全一致（下游按字符数截断，条数变了会改上下文）。
    payload["topK"] = int(top_k) if top_k else 10
    req = urllib.request.Request(
        f"{API_URL}/api/v1/search",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"X-Api-Key": key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=SEARCH_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace")
        sys.exit(f"! 检索失败：HTTP {exc.code} {body[:300]}")
    except Exception as exc:  # noqa: BLE001
        sys.exit(f"! 检索失败：{exc}")


def load_key_safe() -> str | None:
    """进程内安全读取 API key（不调 sys.exit）。"""
    try:
        key_file = get_config().key_file
        key = key_file.read_text(encoding="utf-8").strip()
        return key or None
    except Exception:
        return None


def search_text(
    query: str,
    *,
    dataset: str | None = None,
    qtype: str | None = None,
    top_k: int | None = None,
    timeout: float | None = None,
) -> tuple[bool, str, bool]:
    """进程内 HTTP 检索（不调 sys.exit），返回 (ok, formatted_text, timed_out)。"""
    key = load_key_safe()
    if not key:
        return False, "", False
    resolved_type = (
        pick_type(query) if (not qtype or qtype == AUTO) else qtype
    )
    resolved_ds = dataset
    if not resolved_ds:
        try:
            resolved_ds = pick_dataset(query, get_config(), None)
        except Exception:
            resolved_ds = None
    payload: dict = {"query": query, "searchType": resolved_type}
    if resolved_ds:
        payload["datasets"] = [resolved_ds]
    payload["topK"] = int(top_k) if top_k else 10
    req = urllib.request.Request(
        f"{API_URL}/api/v1/search",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"X-Api-Key": key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout or SEARCH_TIMEOUT) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except TimeoutError:
        return False, "", True
    except urllib.error.URLError as exc:
        if isinstance(getattr(exc, "reason", None), TimeoutError) or "timed out" in str(exc).lower():
            return False, "", True
        return False, "", False
    except Exception:
        return False, "", False
    results: list[tuple[str, float | None, str]] = []
    extract_results(data, results)
    if not results:
        return True, "", False
    lines: list[str] = []
    for name, score, text in results:
        head = f"### {name}"
        if score is not None:
            head += f"  (score {score:.3f})"
        lines.append(head)
        lines.append(text.strip())
        lines.append("")
    return True, "\n".join(lines).strip(), False


def cmd_search(args, key):
    qtype = pick_type(args.query) if args.type == AUTO else args.type
    dataset = args.dataset
    if not dataset and args.auto_dataset:
        dataset = pick_dataset(args.query, get_config(), None)
        if dataset:
            print(f"· 自动选数据集：{dataset}", file=sys.stderr)
    data = _http_search(args.query, qtype, dataset, args.top_k, key)
    results = []
    extract_results(data, results)
    if not results:
        print("(无结果)")
        return
    print(f"· 检索类型：{qtype}", file=sys.stderr)
    for name, score, text in results:
        head = f"### {name}"
        if score is not None:
            head += f"  (score {score:.3f})"
        print(head)
        print(text.strip())
        print()


def _http_add_file(path, dataset, key, timeout=300):
    """通过 HTTP multipart 上传本地文件到 POST /api/v1/add。"""
    import uuid
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"文件不存在：{p}")
    content = p.read_bytes()
    boundary = "----kbvec" + uuid.uuid4().hex
    body = bytearray()
    if dataset:
        body += (
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="datasetName"\r\n\r\n'
            f"{dataset}\r\n"
        ).encode("utf-8")
    body += (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="data"; filename="{p.name}"\r\n'
        f"Content-Type: text/markdown\r\n\r\n"
    ).encode("utf-8")
    body += content
    body += f"\r\n--{boundary}--\r\n".encode("utf-8")
    req = urllib.request.Request(
        f"{API_URL}/api/v1/add",
        data=bytes(body),
        headers={
            "X-Api-Key": key,
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read().decode("utf-8", "replace")
    return json.loads(raw) if raw else {}


def cmd_add(args, key):
    p = Path(args.path)
    if not p.is_absolute():
        p = get_config().root / args.path.lstrip("./")
    try:
        res = _http_add_file(p, args.dataset or "main_dataset", key)
        print(json.dumps(res, ensure_ascii=False))
    except Exception as exc:
        sys.exit(f"! add 失败：{exc}")


def cmd_cognify(args, key):
    if not get_config().cognify_enabled:
        print("· 建图已停用（config.yaml: cognify_enabled: false），跳过")
        return
    print("· kb-vector 入库即完成向量化，无需 cognify")


def cmd_datasets(args, key):
    try:
        dss = _api("/api/v1/datasets", key)
        for d in dss if isinstance(dss, list) else []:
            print(f"{d.get('id', '')}  {d.get('name', '')}")
    except Exception as exc:
        sys.exit(f"! datasets 失败：{exc}")


def cmd_status(args, key):
    try:
        with urllib.request.urlopen(f"{API_URL}/health", timeout=10) as r:
            print(r.read().decode())
    except Exception as exc:
        sys.exit(f"服务端不可达：{exc}")


def cmd_prune(args, key):
    """清理运行流水账（kb-vector 无流水账表，直接跳过）。"""
    print("· kb-vector 无运行流水账表，无需清理")


def _api(path, key, method="GET", body=None):
    """直接调 REST API（X-Api-Key 鉴权）。"""
    req = urllib.request.Request(API_URL + path, method=method)
    req.add_header("X-Api-Key", key)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, data) as r:
        raw = r.read().decode()
    return json.loads(raw) if raw else {}


def _collect_mds(root):
    """收集 root 下要索引的 md，排除编辑器的点目录元数据与 media。"""
    skip_parts = {".obsidian", ".stfolder", ".stversions", "media", ".trash"}
    out = []
    for p in sorted(root.rglob("*.md")):
        if skip_parts & set(p.relative_to(root).parts):
            continue
        out.append(p)
    return out


def md5_of(path):
    """文件内容 md5（Cognee 的 contentHash 就是这个）。"""
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _fetch_entries(ds_id, key):
    entries = _api(f"/api/v1/datasets/{ds_id}/data", key)
    if isinstance(entries, dict):
        entries = entries.get("data") or entries.get("items") or []
    return entries


def _is_text_entry(entry):
    """只有文本条目（md 转出来的）参与镜像；图片等非文本条目保留。"""
    return entry.get("extension") in (None, "txt")


_EXTERNAL_SUFFIX = re.compile(
    r"\.(md|markdown|pdf|docx?|xlsx?|pptx?|jpe?g|png|gif|bmp|webp|txt|csv"
    r"|wav|mp3|m4a|mp4|mov|avi|zip|rar|7z)$",
    re.IGNORECASE,
)


def _is_external_entry(entry):
    """判断条目是不是 index_cognee 直入的外部文件，而不是本镜像的 md。

    `index_cognee.upload_name()` 的命名是 `rel.replace("/", "__") + ".md"`，
    所以外部条目要么带 `__`（目录层级被扁平化），要么带原始文件扩展名。
    这类条目由 index_cognee 自己维护，本镜像动了就会互删。
    """
    name = str(entry.get("name") or "")
    if "__" in name or "照片清单" in name:
        return True
    return bool(_EXTERNAL_SUFFIX.search(name))


def plan_sync(entries, jobs):
    """纯函数：算出这次 sync 该加什么、该改什么、该删什么。

    entries = 数据集现有条目（dict 列表）
    jobs    = [(Path, contentHash)]，本地 md 及其内容 hash

    返回 (to_add, to_update, to_delete)：
      - to_add    = [(Path, hash)]，本地新出现、库里没有
      - to_update = [(entry, Path, hash)]，同名但内容变了（entry 是库里的旧条目）
      - to_delete = [entry]，本地 md 已删/已移走，或同名同内容的重复条目

    规则：
      - 非文本条目（图片等）→ 一律不动
      - index_cognee 直入的外部文件条目（见 `_is_external_entry`）→ 一律不动
      - 本镜像的 md 条目在本地已删/已改名 → 删掉库里对应条目
      - 同名同内容的重复条目只留一条
      - 同名同内容的多份本地 md 只入一条（避免重复入库）
    """
    target = {}
    for m, h in jobs:
        target.setdefault(m.stem, set()).add(h)

    to_add, to_update, to_delete = [], [], []
    seen = set()          # 已确认保留的 (name, hash)
    claimed = set()       # jobs 下标，已被「保留条目」或「更新」认领
    for e in entries:
        if not _is_text_entry(e):
            continue
        name, h = e.get("name"), e.get("contentHash")
        if name in target and h in target[name] and (name, h) not in seen:
            seen.add((name, h))
            for i, (m, jh) in enumerate(jobs):
                if i not in claimed and m.stem == name and jh == h:
                    claimed.add(i)
                    break
            continue
        # 该删或该改：同名的新 job 还没被认领 → 算「改」
        if name in target:
            for i, (m, jh) in enumerate(jobs):
                if i not in claimed and m.stem == name and jh != h:
                    claimed.add(i)
                    to_update.append((e, m, jh))
                    break
            else:
                to_delete.append(e)
        # 名字不在本地 md 集合里：外部文件条目不动（动了会和 index_cognee
        # 互删），本镜像的 md 条目则是真的被删/改名了，库里跟着删。
        elif not _is_external_entry(e):
            to_delete.append(e)

    # 库里已保留同名同内容、或本地多份完全相同的 md，都不必再入
    added = set()
    for i, (m, h) in enumerate(jobs):
        if i in claimed or (m.stem, h) in seen or (m.stem, h) in added:
            continue
        added.add((m.stem, h))
        to_add.append((m, h))
    return to_add, to_update, to_delete


def sync_dataset(md_root, dataset, key, dry_run=False, log=None):
    """把 <md-root> 下的 md 全量镜像进数据集（幂等，可反复跑）。

    Cognee 的 add 对同一文件的不同版本会建出新条目而不是更新，
    所以按 (name, contentHash) 比对：内容变了的旧条目删掉重加，
    没变的跳过。数据集里的非文本条目（图片等）不动。

    返回 {"added": int, "updated": int, "deleted": int,
          "pending_cognify": bool, "error": str|None}。
    """
    log = log or print
    root = Path(md_root)
    st = {"added": 0, "updated": 0, "deleted": 0,
          "pending_cognify": False, "error": None}
    if not root.is_dir():
        st["error"] = f"目录不存在：{root}"
        return st
    mds = _collect_mds(root)
    if not mds:
        log(f"{root} 下没有 md")
        return st

    dss = _api("/api/v1/datasets", key)
    ds = next((d for d in dss if d.get("name") == dataset), None)
    if not ds:
        st["error"] = f"数据集不存在：{dataset}"
        return st
    ds_id = ds["id"]

    jobs = [(m, md5_of(m)) for m in mds]
    to_add, to_update, to_delete = plan_sync(_fetch_entries(ds_id, key), jobs)

    if dry_run:
        for e in to_delete:
            log(f"  [dry-run] 删除 {e.get('name')}（现有 hash {e.get('contentHash')}）")
        for e, m, h in to_update:
            log(f"  [dry-run] 更新 {e.get('name')} → {m}")
        for m, h in to_add:
            log(f"  [dry-run] 入库 {m}")
        st["deleted"] = len(to_delete)
        st["updated"] = len(to_update)
        st["added"] = len(to_add)
        log("(dry-run，未执行 cognify)")
        return st

    # 先删旧条目：内容变了的旧版本 + 本地已无对应 md 的孤儿
    stale = list(to_delete) + [e for e, _, _ in to_update]
    delete_failed = 0
    for e in stale:
        try:
            _api(f"/api/v1/datasets/{ds_id}/data/{e['id']}", key, method="DELETE")
        except Exception as exc:  # noqa: BLE001
            delete_failed += 1
            log(f"  ! 删除旧条目失败 {e.get('name')}: {exc}")
    log(f"清理旧条目 {len(stale)} 个")

    # 删完重取，得到数据集的真实剩余
    to_add, _, _ = plan_sync(_fetch_entries(ds_id, key), jobs)

    added = 0
    failed: list[str] = []
    for m, _ in to_add:
        try:
            _http_add_file(m, dataset, key)
            added += 1
        except Exception as exc:  # noqa: BLE001
            failed.append(m.name)
            log(f"  ! add 失败 {m.name}: {str(exc)[:160]}")
    log(f"入库 {added}/{len(mds)}（跳过未变 {len(mds) - len(to_add)}）")

    st["deleted"] = len(to_delete)
    st["updated"] = len(to_update)
    st["added"] = added
    if delete_failed or failed:
        st["error"] = (f"{delete_failed} 个旧条目删除失败、" if delete_failed else "") \
            + (f"{len(failed)} 个条目入库失败" if failed else "")
    if stale or to_add:
        # 增量建图策略：reconcile 只负责入库，不再自动 cognify。
        # 原因：增量场景（旧数据 + 少量新增）下 cognify 会长时间卡在
        # classify_documents（20 分钟以上无进展，需 force-recreate 容器
        # 才恢复），而全量重建正常。图谱由手动全量重建维护：
        #   SOCIAL_WORK_ROOT=/srv/social-work python3 scripts/cognee.py cognify --dataset NAME
        # （容器临时 16G 下同步跑，跑完改回 8G，步骤见运维记录）。
        st["pending_cognify"] = True
    return st


def cognify(dataset, key, log=None, timeout=7200):
    """重建数据集的知识图谱，返回是否成功。

    走 HTTP 同步提交（runInBackground=false）而非 CLI/background：
    - 显式带 chunksPerBatch/dataPerBatch，避免默认 2000 chunk/批次 OOM；
    - 同步模式不依赖服务端 background asyncio task（该 task 会在历史 run
      异常后静默死亡，只写库不跑、无日志）。
    超时默认 2 小时（增量规模小，通常 10 分钟内）。
    """
    log = log or print
    if not get_config().cognify_enabled:
        log("· 建图已停用（cognify_enabled: false），跳过 cognify")
        return True
    payload = json.dumps({
        "datasets": [dataset],
        "runInBackground": False,
        "chunksPerBatch": 8,
        "dataPerBatch": 4,
    })
    # 审计 P1-B：原来用 curl -H "X-Api-Key: <key>"，密钥出现在 argv 里所有人可见。
    # 同文件的 _api() 早就在用 urllib，这里改成同样的进程内请求。
    req = urllib.request.Request(API_URL + "/api/v1/cognify", method="POST",
                                 data=payload.encode())
    req.add_header("X-Api-Key", key)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            stdout = resp.read().decode("utf-8", "replace")
        returncode = 0
    except urllib.error.HTTPError as exc:
        stdout = exc.read().decode("utf-8", "replace")
        returncode = 0 if '"pipeline_run_id"' in stdout else exc.code
    except TimeoutError:
        returncode, stdout = 28, ""
    log((stdout or "").strip()[:300])
    if returncode == 28:
        log("cognify 超时，等待下次 reconcile 重试")
        return False
    return '"pipeline_run_id"' in (stdout or "")


def delete_by_name(dataset, name, key, dry_run=False, log=None):
    """删掉数据集里指定 name 的文本条目，返回删了几个。"""
    log = log or print
    dss = _api("/api/v1/datasets", key)
    ds = next((d for d in dss if d.get("name") == dataset), None)
    if not ds:
        raise RuntimeError(f"数据集不存在：{dataset}")
    ds_id = ds["id"]
    n = 0
    for e in _fetch_entries(ds_id, key):
        if not _is_text_entry(e) or e.get("name") != name:
            continue
        if dry_run:
            log(f"  [dry-run] 删除 {name}")
        else:
            _api(f"/api/v1/datasets/{ds_id}/data/{e['id']}", key, method="DELETE")
        n += 1
    return n


def cmd_sync(args, key):
    """把 <md-root> 下的 md 全量镜像进数据集（幂等，可反复跑）。"""
    st = sync_dataset(args.md_root, args.dataset, key, dry_run=args.dry_run, log=print)
    if st.get("error"):
        sys.exit(f"! {st['error']}")


def main():
    p = argparse.ArgumentParser(description="Cognee 客户端（包装 cognee-cli）")
    p.add_argument("--config", metavar="PATH", help="配置文件路径（默认 config/config.yaml）")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("search", help="检索知识库")
    s.add_argument("query")
    s.add_argument("--type", default=AUTO, choices=[AUTO] + SEARCH_TYPES,
                   help="检索类型；默认 auto 按查询形态自动选（日期→TEMPORAL，带引号→CHUNKS_LEXICAL）")
    s.add_argument("--dataset")
    s.add_argument("--auto-dataset", action="store_true",
                   help="按查询里的项目关键词自动选数据集")
    s.add_argument("--top-k", type=int)
    s.set_defaults(func=cmd_search)

    a = sub.add_parser("add", help="入库文件")
    a.add_argument("path")
    a.add_argument("--dataset")
    a.set_defaults(func=cmd_add)

    c = sub.add_parser("cognify", help="重建知识图谱")
    c.add_argument("--dataset")
    c.set_defaults(func=cmd_cognify)

    d = sub.add_parser("datasets", help="列出数据集")
    d.set_defaults(func=cmd_datasets)

    sy = sub.add_parser("sync", help="把 md 目录全量重建进数据集（幂等）")
    sy.add_argument("md_root")
    sy.add_argument("--dataset", required=True)
    sy.add_argument("--dry-run", action="store_true", help="只报计划，不删不加的")
    sy.set_defaults(func=cmd_sync)

    st = sub.add_parser("status", help="检查服务端健康")
    st.set_defaults(func=cmd_status)

    for name in ("prune", "prune-runs"):        # prune-runs 是旧名，保留兼容
        pr = sub.add_parser(name, help="按保留天数清理运行流水账（文档本体不清理）")
        pr.add_argument("--days", type=int, help="保留天数；默认取配置 retention_days（30）")
        pr.add_argument("--dry-run", action="store_true", help="只报待删行数，不真删")
        pr.set_defaults(func=cmd_prune)

    args = p.parse_args()
    global CFG
    try:
        CFG = load_config(args.config)
    except FileNotFoundError as exc:
        sys.exit(f"! {exc}")
    args.func(args, load_key())


if __name__ == "__main__":
    main()
