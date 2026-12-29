"""统一向量知识库后端（pgvector / cognee / 关键词 3 层兜底）。

配置优先级：Web 用户凭据 (embedding_override_ctx) > 环境变量 (EMBEDDING_*) > config/api.yaml。
失效兜底策略：
  1) 主通道：按 backend 走 pgvector 向量检索或 Cognee 图谱检索；
  2) 一级兜底：向量接口/图谱服务不可用时，自动降级为零模型依赖的关键词片段检索（degraded=True）；
  3) 二级兜底：任何 I/O 异常均记录日志并返回空结果，绝不阻断文书生成与主业务流程。
"""
from __future__ import annotations

import json
import logging
import os
import re
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from .llm_client import embedding_settings

_log = logging.getLogger("social-work.kb_backend")


class EmbeddingError(RuntimeError):
    """向量模型接口调用失败或维度不匹配。"""


def embed_texts(texts: list[str], *, cfg: dict | None = None) -> list[list[float]]:
    """调用 OpenAI 兼容 /embeddings 接口，返回浮点向量列表。"""
    if not texts:
        return []
    conf = cfg or embedding_settings()
    base_url = str(conf.get("base_url") or "").strip()
    model_id = str(conf.get("model_id") or "").strip()
    api_key = str(conf.get("api_key") or "").strip()
    expected_dim = int(conf.get("dimensions") or 0)
    timeout = int(conf.get("timeout_seconds") or 30)

    if not base_url or not model_id:
        raise EmbeddingError("向量模型未配置 base_url 或 model_id")

    url = base_url.rstrip("/") + "/embeddings"
    payload = {"model": model_id, "input": texts}
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        from .url_guard import read_response_bounded, safe_urlopen
        with safe_urlopen(req, timeout=timeout, allow_local=True) as resp:
            data = json.loads(read_response_bounded(resp).decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        from .url_guard import read_response_bounded
        try:
            detail = read_response_bounded(exc, 16384).decode("utf-8", "replace")
        except Exception:
            detail = ""
        if api_key:
            detail = detail.replace(api_key, "[REDACTED]")
        raise EmbeddingError(f"Embedding HTTP {exc.code}：{detail[:300]}") from exc
    except Exception as exc:
        msg = str(exc)
        if api_key:
            msg = msg.replace(api_key, "[REDACTED]")
        raise EmbeddingError(f"Embedding 调用失败：{msg}") from exc

    rows = data.get("data")
    if not isinstance(rows, list) or len(rows) != len(texts):
        raise EmbeddingError("Embedding 返回条数与输入不匹配")
    rows = sorted(rows, key=lambda r: int(r.get("index", 0)))
    vectors: list[list[float]] = []
    for row in rows:
        vec = row.get("embedding")
        if not isinstance(vec, list) or not vec:
            raise EmbeddingError("Embedding 返回空向量")
        if expected_dim and len(vec) != expected_dim:
            raise EmbeddingError(f"向量维度不匹配：期望 {expected_dim}，实际 {len(vec)}")
        vectors.append([float(x) for x in vec])
    return vectors


def _pg_vector_search(dsn: str, query: str, project: str, top_k: int, conf: dict) -> list[dict[str, Any]]:
    import contextlib
    import psycopg

    vec = embed_texts([query], cfg=conf)[0]
    vec_lit = "[" + ",".join(f"{x:.6f}" for x in vec) + "]"

    try:
        from api.db import get_conn as _pool_conn
        conn_cm = _pool_conn(dsn)
    except Exception:
        conn_cm = contextlib.closing(psycopg.connect(dsn))

    with conn_cm as conn:
        with conn.cursor() as cur:
            if project:
                cur.execute(
                    """
                    SELECT title, doc_path, content, 1 - (embedding <=> %s::vector) AS score
                    FROM kb_chunks
                    WHERE project = %s AND embedding IS NOT NULL
                    ORDER BY embedding <=> %s::vector
                    LIMIT %s
                    """,
                    (vec_lit, project, vec_lit, top_k),
                )
            else:
                cur.execute(
                    """
                    SELECT title, doc_path, content, 1 - (embedding <=> %s::vector) AS score
                    FROM kb_chunks
                    WHERE embedding IS NOT NULL
                    ORDER BY embedding <=> %s::vector
                    LIMIT %s
                    """,
                    (vec_lit, vec_lit, top_k),
                )
            rows = cur.fetchall()
    return [
        {
            "title": str(r[0] or ""),
            "path": str(r[1] or ""),
            "snippet": str(r[2] or "")[:400],
            "score": round(float(r[3] or 0.0), 4),
        }
        for r in rows
    ]


def _keyword_fallback_search(root: Path, query: str, project: str, top_k: int) -> list[dict[str, Any]]:
    """零模型依赖兜底：扫描台账或项目 md 文档按关键词命中数打分。"""
    tokens = [t.lower() for t in re.split(r"[\s,，。；;、/|]+", (query or "").strip()) if len(t) >= 2]
    if not tokens:
        q = (query or "").strip().lower()
        tokens = [q] if q else []
    if not tokens:
        return []

    candidates: list[tuple[str, Path]] = []
    root_resolved = root.resolve()
    projects_resolved = (root_resolved / "projects").resolve()
    safe_project = ""
    if project:
        pstr = str(project).strip()
        if ".." in pstr or "/" in pstr or "\\" in pstr:
            return []
        safe_project = pstr
    # 1) 尝试从 manifest.yaml 收集
    try:
        from .common import load_manifest
        files = load_manifest(root).get("files") or {}
        for _tok, entry in files.items():
            if not isinstance(entry, dict):
                continue
            if safe_project and entry.get("project") != safe_project:
                continue
            rel = str(entry.get("md") or "").strip()
            if rel:
                p = (root_resolved / rel).resolve()
                if p.is_relative_to(root_resolved) and p.is_file():
                    candidates.append((str(entry.get("name") or p.stem), p))
    except Exception:
        pass

    # 2) 兜底扫描 projects/<project> 下的 md 文件
    if not candidates and safe_project:
        proj_dir = (projects_resolved / safe_project).resolve()
        if proj_dir.is_relative_to(projects_resolved) and proj_dir.is_dir():
            for p in list(proj_dir.rglob("*.md"))[:100]:
                rp = p.resolve()
                if rp.is_relative_to(proj_dir):
                    candidates.append((p.stem, rp))

    scored: list[tuple[int, dict[str, Any]]] = []
    for title, path in candidates:
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        low = text.lower()
        hits = sum(low.count(tok) for tok in tokens)
        if hits <= 0:
            continue
        pos = min((low.find(tok) for tok in tokens if low.find(tok) >= 0), default=0)
        start = max(0, pos - 80)
        snippet = re.sub(r"\s+", " ", text[start : start + 360]).strip()
        scored.append((
            hits,
            {
                "title": title,
                "path": path.name,
                "snippet": snippet,
                "score": float(hits),
            },
        ))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [item for _, item in scored[:top_k]]


def search_kb(
    query: str,
    *,
    project: str = "",
    root: Path | None = None,
    top_k: int = 5,
    dsn: str = "",
) -> dict[str, Any]:
    """统一知识库检索入口，带 3 层失效兜底。"""
    conf = embedding_settings()
    backend = conf.get("backend") or "auto"
    base_root = Path(root) if root else Path(os.environ.get("SOCIAL_WORK_ROOT") or "/srv/social-work")
    db_dsn = dsn or os.environ.get("SOCIALWORK_DB_DSN") or ""
    primary_err = ""

    # 主通道：pgvector
    if backend in ("pgvector", "auto") and conf.get("base_url") and conf.get("model_id") and db_dsn and not db_dsn.startswith("sqlite"):
        try:
            hits = _pg_vector_search(db_dsn, query, project, top_k, conf)
            return {"backend": "pgvector", "degraded": False, "reason": "", "hits": hits}
        except Exception as exc:
            primary_err = f"pgvector 检索失败：{exc}"
            _log.warning("%s，降级为关键词检索", primary_err)
            from .alert import emit_alert
            emit_alert("embedding_fallback", "向量检索失效，已降级为关键词检索", primary_err, level="warn")
    elif backend == "pgvector":
        primary_err = "pgvector 未配置完整的 EMBEDDING_* 或数据库连接"

    # 一级兜底：零模型依赖关键词检索
    try:
        hits = _keyword_fallback_search(base_root, query, project, top_k)
        return {
            "backend": "keyword_fallback",
            "degraded": backend != "keyword",
            "reason": primary_err or ("按配置使用关键词检索" if backend == "keyword" else "向量后端未启用，使用关键词兜底"),
            "hits": hits,
        }
    except Exception as exc:
        _log.warning("关键词兜底检索失败：%s", exc)
        return {
            "backend": "none",
            "degraded": True,
            "reason": f"{primary_err}; 关键词兜底失败：{exc}",
            "hits": [],
        }
