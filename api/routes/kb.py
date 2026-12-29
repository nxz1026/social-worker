"""公共知识库（共享参考资料）API。

提供共享知识库的统计、列表、详情、统一语义/关键词检索与直接上传。
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml
from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute

from api.apikey import is_readonly_key
from api.deps import check_project, current_user, db, scopes_of
from api.errors import ApiError
from api.shared.audit import audit
from api.state import REPO_ROOT, ROOT, SCRIPTS
from engine.common import manifest_file as _common_manifest_file

def _manifest_file() -> Path:
    return _common_manifest_file(ROOT)

router = APIRouter()


class _IngestRoute(APIRoute):
    """本端点契约要求 {"ok":false,"error":{...}}；全局 handler 只对 /api/sw 这样回。"""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request):
            try:
                return await original(request)
            except ApiError as exc:
                return JSONResponse(status_code=exc.status_code, content={
                    "ok": False,
                    "error": {"code": exc.code, "message": exc.message}})
        return handler


SHARED = "共享参考资料"
_HTTP_LINK = re.compile(r"https?://[^\s)\]>\"']+")
_HEADING = re.compile(r"^###\s+(.*?)(?:\s+\(score\s+([\d.]+)\))?\s*$")


# ---------- 台账 / md ----------
def _load_files() -> dict:
    """读台账 files 映射；文件不存在返回空，解析失败 500。"""
    p = _manifest_file()
    if not p.is_file():
        return {}
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (yaml.YAMLError, OSError) as exc:
        raise HTTPException(500, f"台账解析失败：{exc}")
    files = data.get("files") if isinstance(data, dict) else None
    return files if isinstance(files, dict) else {}


def _shared_entries() -> list[tuple[str, dict]]:
    """公共知识库条目：project 精确等于「共享参考资料」。"""
    return [(tok, e) for tok, e in _load_files().items()
            if isinstance(e, dict) and e.get("project") == SHARED]


def _md_path(entry: dict) -> Path | None:
    rel = str(entry.get("md") or "").strip()
    if not rel:
        return None
    p = (ROOT / rel).resolve()
    try:
        p.relative_to(ROOT.resolve())
    except ValueError:
        return None
    return p


def _read_md(entry: dict) -> str | None:
    p = _md_path(entry)
    if not p or not p.is_file():
        return None
    try:
        return p.read_text(encoding="utf-8")
    except OSError:
        return None


def _plain(text: str) -> str:
    """去掉常见 markdown 标记，压成单行。"""
    text = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"[*_`~]+", "", text)
    text = re.sub(r"^\s*(?:[-+*]|\d+\.)\s+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _summary(md: str) -> str:
    """「> 原文：」行之后第一个非空正文段落，截断 120 字。"""
    lines = md.splitlines()
    start = 0
    for i, line in enumerate(lines):
        if line.lstrip().startswith("> 原文"):
            start = i + 1
            break
    for line in lines[start:]:
        s = line.strip()
        if not s or s.startswith(("#", ">", "|", "---")):
            continue
        return _plain(s)[:120]
    return ""


def _url(md: str) -> str | None:
    """md 头部「> 原文：[标题](URL)」里的第一个 http(s) 链接。"""
    for line in md.splitlines()[:40]:
        if line.lstrip().startswith("> 原文"):
            m = _HTTP_LINK.search(line)
            if m:
                return m.group(0)
    m = _HTTP_LINK.search(md[:2000])
    return m.group(0) if m else None


def _item(token: str, e: dict) -> dict:
    md = _read_md(e) or ""
    return {
        "token": token,
        "name": e.get("name") or "",
        "category": e.get("category") or "",
        "archived_at": e.get("archived_at"),
        "status": e.get("status") or "",
        "summary": _summary(md),
        "url": _url(md),
    }


def _sorted(entries: list[tuple[str, dict]]) -> list[tuple[str, dict]]:
    """archived_at 倒序；没有 archived_at 的排最后。"""
    return sorted(entries, key=lambda x: str(x[1].get("archived_at") or ""),
                  reverse=True)


# ---------- 端点 ----------
@router.get("/api/kb/public/stats")
def kb_stats(user=Depends(current_user)):
    entries = _sorted(_shared_entries())
    counts: dict[str, int] = {}
    for _, e in entries:
        cat = str(e.get("category") or "")
        counts[cat] = counts.get(cat, 0) + 1
    categories = [{"category": k, "count": v}
                  for k, v in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]
    recent = [{"token": tok, "name": e.get("name") or "",
               "category": e.get("category") or "",
               "archived_at": e.get("archived_at")}
              for tok, e in entries[:5]]
    last = next((e.get("archived_at") for _, e in entries
                 if e.get("archived_at")), None)
    return {"total": len(entries), "categories": categories,
            "recent": recent, "last_archived_at": last}


@router.get("/api/kb/public/docs")
def kb_docs(category: str = "", q: str = "",
            limit: int = Query(20, ge=1, le=100),
            offset: int = Query(0, ge=0),
            user=Depends(current_user)):
    entries = _sorted(_shared_entries())
    if category:
        entries = [(t, e) for t, e in entries if e.get("category") == category]
    if q:
        needle = q.casefold()
        entries = [(t, e) for t, e in entries
                   if needle in str(e.get("name") or "").casefold()]
    total = len(entries)
    items = [_item(t, e) for t, e in entries[offset:offset + limit]]
    return {"total": total, "items": items}


@router.get("/api/kb/public/doc/{token}")
def kb_doc(token: str, user=Depends(current_user)):
    e = _load_files().get(token)
    if not isinstance(e, dict) or e.get("project") != SHARED:
        raise HTTPException(404, "文档不存在")
    body = _read_md(e)
    if body is None:
        raise HTTPException(404, "md 文件不存在")
    return {
        "token": token,
        "name": e.get("name") or "",
        "category": e.get("category") or "",
        "archived_at": e.get("archived_at"),
        "status": e.get("status") or "",
        "md": e.get("md") or "",
        "original": e.get("original") or "",
        "url": _url(body),
        "summary": _summary(body),
        "body": body,
    }


def _parse_search(stdout: str, limit: int) -> list[dict]:
    """把 cognee.py search 的 `### 名称 (score x)` 输出拆成条目。"""
    items: list[dict] = []
    cur: dict | None = None
    buf: list[str] = []

    def flush():
        if cur is not None:
            text = "\n".join(buf).strip()
            if text:
                cur["text"] = text
                items.append(cur)

    for line in stdout.splitlines():
        m = _HEADING.match(line)
        if m:
            flush()
            cur = {"dataset": SHARED, "source": m.group(1).strip()}
            if m.group(2):
                cur["score"] = float(m.group(2))
            buf = []
        elif cur is not None:
            buf.append(line)
    flush()
    if not items:
        text = stdout.strip()
        if text and text != "(无结果)":
            items = [{"dataset": SHARED, "text": text}]
    return items[:limit]


@router.get("/api/kb/public/search")
def kb_search(q: str, limit: int = Query(10, ge=1, le=50),
              user=Depends(current_user)):
    from engine import kb_backend as _kb

    res = _kb.search_kb(q, project=SHARED, root=ROOT, top_k=limit)
    items = []
    for hit in (res.get("hits") or [])[:limit]:
        items.append({
            "dataset": SHARED,
            "title": str(hit.get("title") or hit.get("path") or ""),
            "text": str(hit.get("snippet") or hit.get("content") or ""),
            "score": hit.get("score"),
        })
    return {"items": items, "backend": res.get("backend"), "degraded": res.get("degraded", False)}


@router.post("/api/kb/public/upload")
def kb_upload(
    request: Request,
    file: UploadFile = File(...),
    category: str = Form("其他"),
    user=Depends(current_user),
    conn=Depends(db),
):
    """直接上传文档归档入公共知识库（共享参考资料），不再依赖旧 archive.py 子进程。"""
    if is_readonly_key(user) or user.get("role") not in ("admin", "editor"):
        raise HTTPException(403, "无写权限（需 editor/admin 且非只读 Key）")

    import hashlib
    from datetime import datetime
    from api.settings import SETTINGS

    raw_cat = str(category or "其他").strip()
    if raw_cat in (".", "..") or ".." in raw_cat:
        raise HTTPException(400, "非法的分类目录名")
    cat = re.sub(r'[\\/:*?"<>|]+', "_", raw_cat).strip(" .") or "其他"
    filename = Path(file.filename or "upload.bin").name or "upload.bin"
    allowed_exts = {".md", ".txt", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".csv", ".png", ".jpg", ".jpeg", ".webp"}
    if Path(filename).suffix.lower() not in allowed_exts:
        raise HTTPException(400, "不支持的知识库文件类型")
    max_mb = int(SETTINGS.upload.get("max_mb", 50))
    max_bytes = max_mb * 1024 * 1024

    shared_root = (ROOT / "projects" / SHARED).resolve()
    target_dir = (shared_root / cat).resolve()
    if not target_dir.is_relative_to(shared_root):
        raise HTTPException(400, "分类目录越界")
    target_dir.mkdir(parents=True, exist_ok=True)
    target_path = (target_dir / filename).resolve()
    if not target_path.is_relative_to(shared_root):
        raise HTTPException(400, "目标文件路径越界")
    if target_path.exists():
        stem, suffix = target_path.stem, target_path.suffix
        target_path = target_dir / f"{stem}_{datetime.now().strftime('%Y%m%d%H%M%S')}{suffix}"

    h = hashlib.sha256()
    size = 0
    tmp_path = target_path.with_suffix(target_path.suffix + ".tmp")
    try:
        with tmp_path.open("wb") as out:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    raise HTTPException(413, f"文件超过上限 {max_mb} MB")
                h.update(chunk)
                out.write(chunk)
        os.replace(tmp_path, target_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    sha = h.hexdigest()
    token = f"local-{sha[:16]}"
    if conn is not None:
        audit(conn, user.get("id"), "kb_upload", SHARED, target_path.name,
              {"sha256": sha, "size": size, "token": token, "category": cat},
              request.client.host if request.client else "")
    return {
        "ok": True,
        "project": SHARED,
        "category": cat,
        "name": target_path.name,
        "token": token,
        "sha256": sha,
        "size": size,
        "path": str(target_path.relative_to(ROOT)),
    }
