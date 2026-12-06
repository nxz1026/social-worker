"""知识库后端适配层：cognee / pgvector。

统一接口（两条后端同形）：
  - search(dataset, query, top_k)                 → list[dict]
  - index_document(dataset, doc_id, title, content)
  - list_datasets()                               → list[dict]
  - search_many(datasets, query, qtype=None)      → (ok, 合并文本, 是否全部超时)

后端由环境变量 KB_BACKEND 选择，默认 cognee。cognee 分支完全复用
scripts/cognee.py 与 engine/cognee_index.py 的既有行为，不改协议；
pgvector 分支把切片写进业务 PostgreSQL 的 kb_chunks 表，按 dataset 隔离。

pgvector 依赖：
  - 数据库已安装 pgvector 扩展（首次连接会执行 CREATE EXTENSION IF NOT EXISTS
    vector，需要建表权限；生产库请让 DBA 预先创建扩展）。
  - 环境变量 EMBEDDING_BASE_URL / EMBEDDING_API_KEY / EMBEDDING_MODEL，
    以及可选 EMBEDDING_DIMENSIONS（默认 1024，必须与模型输出维度一致）。
  - 连接串优先取环境变量 PG_DSN，其次取业务库连接 api.state.PG_DSN。
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

from api.settings import SETTINGS
from api.state import PG_DSN, ROOT, SCRIPTS

COGNEE = "cognee"
PGVECTOR = "pgvector"

_DEFAULT_TOP_K = 10
_CHUNK_SIZE = 500
_CHUNK_OVERLAP = 50
_EMBED_BATCH = 32
_EMBED_TIMEOUT = 120

_HEADING = re.compile(r"^###\s+(.*?)(?:\s+\(score\s+([\d.]+)\))?\s*$")

# 已建过表的连接串：CREATE EXTENSION/TABLE 每个进程只做一次，避免每次检索
# 都去拿 DDL 锁。维度变化需要重启进程（正常部署本就会重启）。
_SCHEMA_READY: set[str] = set()


# ---------- 后端选择 ----------
def backend_name() -> str:
    """当前知识库后端；非法值直接报错，不静默回退。"""
    name = (os.environ.get("KB_BACKEND") or COGNEE).strip().lower()
    if name not in (COGNEE, PGVECTOR):
        raise RuntimeError(
            f"KB_BACKEND 只支持 {COGNEE} / {PGVECTOR}，当前值：{name!r}")
    return name


def is_pgvector() -> bool:
    return backend_name() == PGVECTOR


# ---------- cognee 分支 ----------
def _parse_cognee_output(stdout: str) -> list[dict]:
    """把 cognee.py search 的 `### 名称 (score x)` 输出拆成条目。"""
    items: list[dict] = []
    cur: dict | None = None
    buf: list[str] = []

    def flush() -> None:
        if cur is None:
            return
        text = "\n".join(buf).strip()
        if text:
            cur["text"] = text
            items.append(cur)

    for line in stdout.splitlines():
        m = _HEADING.match(line)
        if m:
            flush()
            cur = {"source": m.group(1).strip(), "title": m.group(1).strip()}
            if m.group(2):
                cur["score"] = float(m.group(2))
            buf = []
        elif cur is not None:
            buf.append(line)
    flush()
    if not items:
        text = stdout.strip()
        if text and text != "(无结果)":
            items = [{"text": text}]
    return items


def _cognee_search(dataset: str, query: str, top_k: int,
                   qtype: str | None) -> list[dict]:
    cmd = ["python3", str(SCRIPTS / "cognee.py"), "search", "--dataset", dataset]
    if qtype:
        cmd += ["--type", qtype]
    if top_k:
        cmd += ["--top-k", str(int(top_k))]
    cmd += ["--", query]
    proc = subprocess.run(
        cmd, cwd=str(ROOT), capture_output=True, text=True,
        timeout=int(SETTINGS.search["timeout_seconds"]))
    if proc.returncode != 0:
        raise RuntimeError(
            f"cognee 检索失败（dataset={dataset}）："
            f"{(proc.stderr or proc.stdout or '').strip()[:500]}")
    hits = _parse_cognee_output(proc.stdout or "")
    for hit in hits:
        hit.setdefault("dataset", dataset)
    return hits[: int(top_k or _DEFAULT_TOP_K)]


# ---------- pgvector 分支 ----------
def _dsn() -> str:
    return os.environ.get("PG_DSN") or PG_DSN


def _connect():
    import psycopg

    dsn = _dsn()
    if not dsn:
        raise RuntimeError(
            "pgvector 后端缺少数据库连接：设置环境变量 PG_DSN 或 SOCIALWORK_DB_DSN")
    return psycopg.connect(dsn, connect_timeout=10)


def _embedding_dim() -> int:
    raw = os.environ.get("EMBEDDING_DIMENSIONS") or "1024"
    try:
        dim = int(raw)
    except (TypeError, ValueError):
        raise RuntimeError(f"EMBEDDING_DIMENSIONS 必须是整数，当前：{raw!r}") from None
    if dim <= 0:
        raise RuntimeError(f"EMBEDDING_DIMENSIONS 必须为正数，当前：{dim}")
    return dim


def _ensure_schema(conn) -> None:
    """建扩展与 kb_chunks 表（幂等，进程内只执行一次）。"""
    key = f"{_dsn()}|{_embedding_dim()}"
    if key in _SCHEMA_READY:
        return
    dim = _embedding_dim()
    with conn.cursor() as cur:
        cur.execute("CREATE EXTENSION IF NOT EXISTS vector")
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS kb_chunks (
                id           BIGSERIAL PRIMARY KEY,
                dataset      TEXT NOT NULL,
                doc_id       TEXT NOT NULL,
                title        TEXT NOT NULL DEFAULT '',
                chunk_index  INTEGER NOT NULL DEFAULT 0,
                content      TEXT NOT NULL,
                embedding    vector({dim}) NOT NULL,
                created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        cur.execute("""
            CREATE INDEX IF NOT EXISTS kb_chunks_dataset_doc_idx
                ON kb_chunks (dataset, doc_id)
        """)
    _SCHEMA_READY.add(key)


def _vector_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{float(x):.8g}" for x in vec) + "]"


def _embed(texts: list[str]) -> list[list[float]]:
    """调用 OpenAI 兼容 Embedding 接口，按输入顺序返回向量。"""
    if not texts:
        return []
    base = (os.environ.get("EMBEDDING_BASE_URL") or "").strip()
    model = (os.environ.get("EMBEDDING_MODEL") or "").strip()
    api_key = (os.environ.get("EMBEDDING_API_KEY") or "").strip()
    if not base or not model:
        raise RuntimeError(
            "pgvector 后端未配置 Embedding：需要 EMBEDDING_BASE_URL 与 "
            "EMBEDDING_MODEL（可选 EMBEDDING_API_KEY）")

    url = base.rstrip("/") + "/embeddings"
    out: list[list[float]] = []
    for start in range(0, len(texts), _EMBED_BATCH):
        batch = texts[start:start + _EMBED_BATCH]
        body = json.dumps({"model": model, "input": batch},
                          ensure_ascii=False).encode("utf-8")
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=_EMBED_TIMEOUT) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")
            raise RuntimeError(
                f"Embedding 接口返回 HTTP {exc.code}：{detail[:500]}") from exc
        except Exception as exc:  # noqa: BLE001 - 端点不留裸异常
            raise RuntimeError(f"Embedding 接口不可用：{exc}") from exc
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"Embedding 响应不是 JSON：{raw[:300]}") from exc
        rows = data.get("data") if isinstance(data, dict) else None
        if not isinstance(rows, list) or len(rows) != len(batch):
            raise RuntimeError(
                f"Embedding 响应条数异常：期望 {len(batch)}，实际 "
                f"{len(rows) if isinstance(rows, list) else '非数组'}")
        rows = sorted(rows, key=lambda r: int(r.get("index") or 0))
        for row in rows:
            vec = row.get("embedding")
            if not isinstance(vec, list) or not vec:
                raise RuntimeError("Embedding 响应缺少 embedding 字段")
            out.append([float(x) for x in vec])
    return out


def chunk_text(text: str, size: int = _CHUNK_SIZE,
               overlap: int = _CHUNK_OVERLAP) -> list[str]:
    """按字符切片，优先在段落/换行处断开，块间保留 overlap 个字符重叠。"""
    text = (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        return []
    if size <= 0:
        raise ValueError("chunk size 必须为正数")
    overlap = max(0, min(overlap, size - 1))
    chunks: list[str] = []
    start = 0
    total = len(text)
    while start < total:
        end = min(start + size, total)
        if end < total:
            window = text[start:end]
            # 后半段里的最后一个换行，比硬切更不容易把一句话拆断
            cut = max(window.rfind("\n\n"), window.rfind("\n"))
            if cut >= int(size * 0.6):
                end = start + cut
        piece = text[start:end].strip()
        if piece:
            chunks.append(piece)
        if end >= total:
            break
        start = max(end - overlap, start + 1)
    return chunks


def _pg_index_document(dataset: str, doc_id: str, title: str,
                       content: str) -> dict:
    chunks = chunk_text(content)
    vectors = _embed(chunks)
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM kb_chunks WHERE dataset = %s AND doc_id = %s",
                (dataset, doc_id))
            if chunks:
                cur.executemany(
                    """INSERT INTO kb_chunks
                           (dataset, doc_id, title, chunk_index, content, embedding)
                       VALUES (%s, %s, %s, %s, %s, %s::vector)""",
                    [(dataset, doc_id, title or doc_id, i, chunk,
                      _vector_literal(vec))
                     for i, (chunk, vec) in enumerate(zip(chunks, vectors))])
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
    return {"dataset": dataset, "doc_id": doc_id, "chunks": len(chunks)}


def _pg_search(dataset: str, query: str, top_k: int) -> list[dict]:
    vector = _vector_literal(_embed([query])[0])
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                """SELECT doc_id, title, chunk_index, content,
                          1 - (embedding <=> %s::vector) AS score
                     FROM kb_chunks
                    WHERE dataset = %s
                    ORDER BY embedding <=> %s::vector
                    LIMIT %s""",
                (vector, dataset, vector, int(top_k)))
            rows = cur.fetchall()
        conn.commit()
    finally:
        conn.close()
    return [{
        "dataset": dataset,
        "doc_id": row[0],
        "source": row[1] or row[0],
        "title": row[1] or row[0],
        "chunk_index": row[2],
        "score": float(row[4]) if row[4] is not None else 0.0,
        "text": row[3],
    } for row in rows]


def _pg_list_datasets() -> list[dict]:
    conn = _connect()
    try:
        _ensure_schema(conn)
        with conn.cursor() as cur:
            cur.execute(
                """SELECT dataset,
                          count(DISTINCT doc_id) AS docs,
                          count(*)               AS chunks,
                          min(created_at)        AS created_at
                     FROM kb_chunks
                    GROUP BY dataset
                    ORDER BY dataset""")
            rows = cur.fetchall()
        conn.commit()
    finally:
        conn.close()
    return [{
        "id": row[0],
        "name": row[0],
        "count": int(row[1] or 0),
        "chunks": int(row[2] or 0),
        "nodes": None,
        "created_at": row[3].isoformat() if row[3] else None,
    } for row in rows]


# ---------- 统一接口 ----------
def search(dataset: str, query: str, top_k: int = _DEFAULT_TOP_K,
           qtype: str | None = None) -> list[dict]:
    """检索单个数据集，返回 [{dataset, source, title, score, text, ...}]。"""
    if is_pgvector():
        return _pg_search(dataset, query, top_k)
    return _cognee_search(dataset, query, top_k, qtype)


def search_many(datasets: list[str], query: str,
                qtype: str | None = None) -> tuple[bool, str, bool]:
    """按数据集逐个检索并合并，返回 (ok, 合并文本, 是否全部超时)。

    合并文本保持 `### 名称  (score x)` + 正文的格式，与 scripts/cognee.py
    的 stdout 一致，misc.search_datasets 的下游无需区分后端。
    """
    if is_pgvector():
        outs: list[str] = []
        limit = int(SETTINGS.search["snippet_chars"])
        for ds in datasets:
            parts: list[str] = []
            for hit in _pg_search(ds, query, _DEFAULT_TOP_K):
                head = f"### {hit['source']}"
                if hit.get("score") is not None:
                    head += f"  (score {hit['score']:.3f})"
                parts.append(head + "\n" + str(hit.get("text") or "").strip())
            text = "\n\n".join(parts)[:limit].strip()
            if text:
                outs.append(text)
        return True, "\n\n".join(outs), False

    oks, outs, timeouts = [], [], 0
    for ds in datasets:
        # 选项在前、`--` 后再放 query：避免以 `-` 开头的检索词被 argparse 当成参数
        cmd = ["python3", str(SCRIPTS / "cognee.py"), "search", "--dataset", ds]
        if qtype:
            cmd += ["--type", qtype]
        cmd += ["--", query]
        try:
            proc = subprocess.run(
                cmd, cwd=str(ROOT), capture_output=True, text=True,
                timeout=int(SETTINGS.search["timeout_seconds"]))
        except subprocess.TimeoutExpired:
            timeouts += 1
            continue
        oks.append(proc.returncode == 0)
        # 取开头：cognee 输出里得分最高的片段在前，原来取尾部等于只把
        # 得分最低的几条喂给 LLM。
        text = re.sub(
            r"<[^>]+>", "",
            proc.stdout[:int(SETTINGS.search["snippet_chars"])]).strip()
        if text:
            outs.append(text)
    all_timeout = bool(datasets) and timeouts == len(datasets)
    return (any(oks) if oks else True), "\n\n".join(outs), all_timeout


def index_document(dataset: str, doc_id: str, title: str,
                   content: str) -> dict:
    """写入/覆盖一份文档（同 dataset+doc_id 先删后插，幂等）。"""
    if is_pgvector():
        return _pg_index_document(dataset, doc_id, title, content)

    from engine import cognee_index

    data_id = cognee_index.add_text(
        ROOT, dataset, content, title or f"{doc_id}.md")
    return {"dataset": dataset, "doc_id": doc_id, "chunks": 1,
            "data_id": data_id}


def list_datasets() -> list[dict]:
    """数据集列表：{id, name, count(文档数), chunks, nodes, created_at}。"""
    if is_pgvector():
        return _pg_list_datasets()

    from engine import cognee_index

    out: list[dict] = []
    for ds in cognee_index.list_datasets(ROOT):
        if not isinstance(ds, dict):
            continue
        did = str(ds.get("id") or "")
        try:
            count = cognee_index.data_count(ROOT, did) if did else None
        except Exception:
            count = None
        out.append({
            "id": did,
            "name": ds.get("name"),
            "count": count,
            "chunks": None,
            "nodes": None,
            "created_at": ds.get("createdAt"),
        })
    return out


# ---------- pgvector 全量入库（供 /api/cognee/index 后台任务） ----------
def _load_index_cognee(root: Path):
    """按文件路径加载 scripts/index_cognee.py，避免被旧部署根的同名模块抢先。"""
    import importlib.util

    repo_root = Path(__file__).resolve().parent.parent.parent
    scripts_dir = root / "scripts"
    for path in (str(repo_root), str(scripts_dir)):
        if path not in sys.path:
            sys.path.insert(0, path)
    target = scripts_dir / "index_cognee.py"
    spec = importlib.util.spec_from_file_location("_sw_index_cognee", target)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载脚本：{target}")
    module = importlib.util.module_from_spec(spec)
    # Python 3.14 的 dataclasses 会按 cls.__module__ 反查 sys.modules；
    # 不先注册会报 'NoneType' object has no attribute '__dict__'。
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(spec.name, None)
        raise
    return module


def index_project(root: Path, project: str = "") -> dict:
    """扫描 projects/ 下的资料，逐条写入 pgvector。

    与 scripts/index_cognee.py 共用扫描与转 md 逻辑（含 docx/xlsx/pdf 转换、
    照片清单、导航文件排除），只是把终点从 Cognee 换成 kb_chunks。
    """
    mod = _load_index_cognee(root)
    items = mod.scan(Path(root), project or None)
    if not items:
        return {"projects": [], "added": 0, "errors": [], "empty": True}

    grouped: dict[str, list] = {}
    for item in items:
        grouped.setdefault(item.project, []).append(item)

    errors: list[str] = []
    added = 0
    for proj, pitems in grouped.items():
        for item in pitems:
            try:
                text = mod.item_text(item)
            except Exception as exc:  # noqa: BLE001 - 单文件失败不中断整批
                sys.stderr.write(f"[error] {item.rel} 转换失败：{exc}\n")
                errors.append(item.rel)
                continue
            if not text.strip():
                continue
            doc_id = mod.upload_name(item)
            _pg_index_document(proj, doc_id, doc_id.removesuffix(".md"), text)
            added += 1
    return {"projects": list(grouped), "added": added,
            "errors": errors, "empty": False}
