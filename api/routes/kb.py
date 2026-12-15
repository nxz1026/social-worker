"""公共知识库（共享参考资料）API。

读接口的数据源是 state/manifest.yaml；md 正文从 vault 读取。POST /ingest 会
写 inbox、触发归档与 Cognee，其余端点只读。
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
from api.shared.domain import _manifest_file
from api.state import REPO_ROOT, ROOT, SCRIPTS

# scripts/ 不在包里；从仓库源码目录加载，避免 dev 根目录（/srv）缺新脚本。
_REPO_SCRIPTS = REPO_ROOT / "scripts"
if str(_REPO_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_REPO_SCRIPTS))
import wx_ingest as _wx_ingest  # noqa: E402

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
    cmd = ["python3", str(SCRIPTS / "cognee.py"), "search",
           "--dataset", SHARED, "--type", "CHUNKS", "--", q]
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                              text=True, timeout=20)
    except subprocess.TimeoutExpired:
        return {"items": []}
    return {"items": _parse_search(proc.stdout or "", limit)}


def kb_ingest(payload: dict | None = Body(default=None),
              user=Depends(current_user), conn=Depends(db)):
    """按公众号 URL 同步入库：抓正文/OCR/摘要 → inbox → 归档 → Cognee。"""
    if is_readonly_key(user):
        raise ApiError(403, "FORBIDDEN", "该 API Key 为只读权限，不能执行写操作")

    data = payload if isinstance(payload, dict) else {}
    url = str(data.get("url") or "").strip()
    category = str(data.get("category") or "时事资讯").strip()
    if not _wx_ingest.valid_url(url):
        raise ApiError(400, "INVALID_URL", "仅支持 http(s)://mp.weixin.qq.com/ 链接")
    if category not in ("时事资讯", "政策文件", "其他"):
        raise ApiError(400, "INVALID_CATEGORY",
                       "category 只接受：时事资讯|政策文件|其他")

    try:
        result = _wx_ingest.ingest(url, category, root=ROOT, scripts=SCRIPTS)
    except _wx_ingest.DuplicateError as exc:
        raise ApiError(409, "DUPLICATE", "该链接已入库") from exc
    except _wx_ingest.BusyError as exc:
        raise ApiError(409, "BUSY", str(exc) or "已有入库任务在处理") from exc
    except _wx_ingest.InvalidError as exc:
        raise ApiError(400, "INVALID", str(exc)) from exc
    except _wx_ingest.FetchError as exc:
        raise ApiError(502, "FETCH_FAILED", str(exc)) from exc
    except _wx_ingest.ArchiveError as exc:
        raise ApiError(503, "ARCHIVE_FAILED", str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 端点不留裸异常
        logging.getLogger(__name__).exception("kb_ingest failed")
        raise ApiError(500, "INGEST_FAILED", "入库失败，请稍后重试") from exc

    try:
        if conn is not None:
            audit(conn, user.get("id"), "kb_ingest", project=SHARED, target=url,
                  detail={"title": result.get("title") or ""})
    except Exception as exc:  # noqa: BLE001 - 审计失败不影响主流程
        logging.getLogger(__name__).warning("kb_ingest audit failed: %s", exc)
    return result


router.add_api_route("/api/kb/public/ingest", kb_ingest, methods=["POST"],
                     route_class_override=_IngestRoute)


def kb_text_ingest(payload: dict | None = Body(default=None),
                   user=Depends(current_user), conn=Depends(db)):
    """外部工具直接推送标题+正文入库：写 inbox → 归档 → Cognee。

    端点必须是普通 def：Starlette 会把它丢线程池，subprocess.run 不会堵住事件循环。
    """
    if is_readonly_key(user):
        raise ApiError(403, "FORBIDDEN", "该 API Key 为只读权限，不能执行写操作")

    data = payload if isinstance(payload, dict) else {}
    from text_ingest import ArchiveError, DuplicateError, InvalidError, ingest

    try:
        result = ingest(data, root=ROOT, scripts=SCRIPTS)
    except DuplicateError as exc:
        raise ApiError(409, "DUPLICATE", str(exc) or "该文章已入库") from exc
    except InvalidError as exc:
        raise ApiError(400, "INVALID", str(exc)) from exc
    except ArchiveError as exc:
        raise ApiError(503, "ARCHIVE_FAILED", str(exc)) from exc
    except Exception as exc:  # noqa: BLE001 - 端点不留裸异常
        logging.getLogger(__name__).exception("kb_text_ingest failed")
        raise ApiError(500, "INGEST_FAILED", "入库失败，请稍后重试") from exc

    try:
        if conn is not None:
            audit(conn, user.get("id"), "kb_text_ingest", project=SHARED,
                  target=result.get("title"),
                  detail={"title": result.get("title") or "",
                          "chars": len(str(data.get("content") or "").strip())})
    except Exception as exc:  # noqa: BLE001 - 审计失败不影响主流程
        logging.getLogger(__name__).warning("kb_text_ingest audit failed: %s", exc)
    return result


router.add_api_route("/api/kb/public/text-ingest", kb_text_ingest, methods=["POST"],
                     route_class_override=_IngestRoute)


@router.post("/api/kb/public/upload")
def kb_upload(
    request: Request,
    file: UploadFile = File(...),
    category: str = Form("其他"),
    user=Depends(current_user),
    conn=Depends(db),
):
    """直接上传文档归档入公共知识库（共享参考资料），全员可写。"""
    if is_readonly_key(user):
        raise HTTPException(403, "该 API Key 为只读权限，不能执行写操作")

    from api.routes.docs import (
        _archive_timeout,
        _parse_archive_receipt,
        _upload_archive_cmd,
        _upload_audit_create,
        _upload_duplicate,
        _upload_timeout_response,
        _upload_write_tmp,
    )
    from api.settings import SETTINGS
    from api.shared.domain import run_archive

    cat = str(category or "其他").strip() or "其他"
    filename = Path(file.filename or "upload.bin").name or "upload.bin"
    max_mb = int(SETTINGS.upload.get("max_mb", 50))
    tmpdir = tempfile.mkdtemp()
    tmp_path = os.path.join(tmpdir, filename)
    try:
        size, sha = _upload_write_tmp(file, tmp_path, max_mb)
        token_hint = f"local-{sha[:16]}"
        dup = _upload_duplicate(user, conn, request, sha, size)
        if dup is not None:
            return dup

        if conn is not None:
            audit(conn, user.get("id"), "kb_upload_accepted", SHARED, filename,
                  {"sha256": sha, "size": size, "token": token_hint, "category": cat},
                  request.client.host if request.client else "")

        rc, out, err, timed_out = run_archive(
            _upload_archive_cmd(tmp_path, SHARED, cat), _archive_timeout())
        receipt = _parse_archive_receipt(out)
        if timed_out or rc == 6:
            return _upload_timeout_response(
                conn, user, request, SHARED, receipt, token_hint, sha, size, cat)
        _upload_audit_create(conn, user, request, SHARED, receipt, filename, rc, size, sha)
        if rc != 0:
            raise HTTPException(500, f"归档失败：{(out or err)[-300:]}")
        if not receipt.get("ok"):
            raise HTTPException(500, f"归档结果未通过校验：{(out or err)[-300:]}")
        receipt["project"] = SHARED
        return receipt
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
