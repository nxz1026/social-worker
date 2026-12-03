"""公共知识库（共享参考资料）只读 API。

数据源是 state/manifest.yaml；md 正文从 vault 读取。本模块不写台账、
不触发归档/索引，只做读与检索。
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query

from api.deps import current_user, scopes_of
from api.state import ROOT, SCRIPTS

router = APIRouter()

SHARED = "共享参考资料"
_HTTP_LINK = re.compile(r"https?://[^\s)\]>\"']+")
_HEADING = re.compile(r"^###\s+(.*?)(?:\s+\(score\s+([\d.]+)\))?\s*$")


# ---------- 台账 / md ----------
def _manifest_file() -> Path:
    return ROOT / "state" / "manifest.yaml"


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
    scopes_of(user, SHARED)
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
    scopes_of(user, SHARED)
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
    scopes_of(user, SHARED)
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
    scopes_of(user, SHARED)
    cmd = ["python3", str(SCRIPTS / "cognee.py"), "search",
           "--dataset", SHARED, "--type", "CHUNKS", "--", q]
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                              text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return {"items": []}
    return {"items": _parse_search(proc.stdout or "", limit)}
