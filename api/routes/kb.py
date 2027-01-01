"""公共知识库（共享参考资料）API。

提供共享知识库的统计、列表、详情、统一语义/关键词检索与直接上传。
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile

from api.apikey import is_readonly_key
from api.deps import current_user, db
from api.shared.audit import audit
from api.state import ROOT
from engine.common import manifest_file as _common_manifest_file
from engine.v7 import db as _v7_db
from pydantic import BaseModel, Field

log = logging.getLogger("social-work.kb")

def _manifest_file() -> Path:
    return _common_manifest_file(ROOT)

router = APIRouter()


SHARED = "共享参考资料"
_HTTP_LINK = re.compile(r"https?://[^\s)\]>\"']+")


class FromDeliverableBody(BaseModel):
    unit_id: str = Field(..., min_length=1)
    deliverable_key: str = Field(..., min_length=1)
    category: str = "机构范例"


def _extract_doc_text(data: bytes, filename: str) -> str:
    """从上传文件字节抽取纯文本（支持 md/txt/csv/docx/pdf）。"""
    import io
    ext = Path(filename or "").suffix.lower()
    if ext in (".md", ".txt", ".csv"):
        return data.decode("utf-8", errors="replace").strip()
    if ext == ".docx":
        try:
            from docx import Document
            doc = Document(io.BytesIO(data))
            parts = [p.text.strip() for p in doc.paragraphs if (p.text or "").strip()]
            for tbl in doc.tables:
                for row in tbl.rows:
                    line = " | ".join((c.text or "").strip() for c in row.cells if (c.text or "").strip())
                    if line:
                        parts.append(line)
            return "\n".join(parts).strip()
        except Exception:
            return ""
    if ext == ".pdf":
        try:
            from pypdf import PdfReader
            reader = PdfReader(io.BytesIO(data))
            return "\n".join((page.extract_text() or "").strip() for page in reader.pages).strip()
        except Exception:
            return ""
    return ""


def _make_summary(text: str, limit: int = 160) -> str:
    cleaned = re.sub(r"\s+", " ", _plain(text or "")).strip()
    return cleaned[:limit]


def _insert_kb_doc(
    conn,
    *,
    title: str,
    category: str,
    source_kind: str = "shared",
    project_id: str | None = None,
    unit_id: str | None = None,
    asset_id: str | None = None,
    filename: str = "",
    content_text: str = "",
    uploaded_by: str = "",
) -> dict:
    doc_id = _v7_db.new_id("kbd")
    summary = _make_summary(content_text)
    _v7_db.execute_write(
        conn,
        """
        INSERT INTO kb_documents
            (id, title, category, source_kind, project_id, unit_id, asset_id, filename, content_text, summary, uploaded_by)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (doc_id, title[:200], category[:80], source_kind, project_id, unit_id, asset_id, filename[:200], content_text[:200000], summary, uploaded_by),
    )
    conn.commit()
    return {"id": doc_id, "token": doc_id, "title": title, "category": category, "source_kind": source_kind, "summary": summary, "filename": filename}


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
def kb_stats(user=Depends(current_user), conn=Depends(db)):
    counts: dict[str, int] = {}
    recent: list[dict] = []
    seen_names: set[str] = set()
    last: str | None = None
    if conn is not None:
        try:
            rows = _v7_db.fetchall_dict(
                conn,
                "SELECT id, title, category, created_at FROM kb_documents ORDER BY created_at DESC",
            )
            for r in rows:
                title = str(r.get("title") or "")
                cat = str(r.get("category") or "")
                ts = str(r.get("created_at") or "")
                seen_names.add(title)
                counts[cat] = counts.get(cat, 0) + 1
                if last is None and ts:
                    last = ts
                if len(recent) < 5:
                    recent.append({
                        "token": r["id"],
                        "name": title,
                        "category": cat,
                        "archived_at": ts or None,
                    })
        except Exception as exc:
            log.warning("知识库统计 DB 查询失败: %s", exc)
            try:
                conn.rollback()
            except Exception:
                pass
    entries = _sorted(_shared_entries())
    for tok, e in entries:
        nm = str(e.get("name") or "")
        if nm in seen_names:
            continue
        cat = str(e.get("category") or "")
        counts[cat] = counts.get(cat, 0) + 1
        if last is None and e.get("archived_at"):
            last = e.get("archived_at")
        if len(recent) < 5:
            recent.append({
                "token": tok,
                "name": nm,
                "category": cat,
                "archived_at": e.get("archived_at"),
            })
    total = sum(counts.values())
    categories = [{"category": k, "count": v}
                  for k, v in sorted(counts.items(), key=lambda x: (-x[1], x[0]))]
    return {"total": total, "categories": categories,
            "recent": recent, "last_archived_at": last}


@router.get("/api/kb/public/docs")
def kb_docs(category: str = "", source_kind: str = "", q: str = "",
            limit: int = Query(50, ge=1, le=100),
            offset: int = Query(0, ge=0),
            user=Depends(current_user),
            conn=Depends(db)):
    items: list[dict] = []
    seen_names: set[str] = set()
    if conn is not None:
        try:
            clauses: list[str] = []
            params: list = []
            if category:
                clauses.append("category = %s")
                params.append(category)
            if source_kind:
                clauses.append("source_kind = %s")
                params.append(source_kind)
            if q:
                clauses.append("(title LIKE %s OR content_text LIKE %s OR category LIKE %s)")
                like = f"%{q}%"
                params.extend([like, like, like])
            where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
            rows = _v7_db.fetchall_dict(
                conn,
                f"SELECT id, title, category, source_kind, filename, summary, uploaded_by, created_at FROM kb_documents {where} ORDER BY created_at DESC",
                tuple(params),
            )
            for r in rows:
                seen_names.add(str(r.get("title") or ""))
                items.append({
                    "token": r["id"],
                    "name": r.get("title") or "",
                    "category": r.get("category") or "",
                    "source_kind": r.get("source_kind") or "shared",
                    "filename": r.get("filename") or "",
                    "summary": r.get("summary") or "",
                    "uploaded_by": r.get("uploaded_by") or "",
                    "archived_at": str(r.get("created_at") or ""),
                    "status": "indexed",
                })
        except Exception as exc:
            log.warning("知识库文档列表 DB 查询失败: %s", exc)
            try:
                conn.rollback()
            except Exception:
                pass
    if not source_kind or source_kind == "shared":
        entries = _sorted(_shared_entries())
        if category:
            entries = [(t, e) for t, e in entries if e.get("category") == category]
        if q:
            needle = q.casefold()
            entries = [(t, e) for t, e in entries if needle in str(e.get("name") or "").casefold()]
        for t, e in entries:
            if str(e.get("name") or "") in seen_names:
                continue
            items.append({**_item(t, e), "source_kind": "shared"})
    total = len(items)
    return {"total": total, "items": items[offset:offset + limit]}


@router.get("/api/kb/public/doc/{token}")
def kb_doc(token: str, user=Depends(current_user), conn=Depends(db)):
    if token.startswith("kbd_") and conn is not None:
        row = _v7_db.fetchone_dict(conn, "SELECT * FROM kb_documents WHERE id = %s", (token,))
        if not row:
            raise HTTPException(404, "文档不存在")
        return {
            "token": row["id"],
            "name": row.get("title") or "",
            "category": row.get("category") or "",
            "source_kind": row.get("source_kind") or "shared",
            "filename": row.get("filename") or "",
            "uploaded_by": row.get("uploaded_by") or "",
            "created_at": str(row.get("created_at") or ""),
            "archived_at": str(row.get("created_at") or ""),
            "summary": row.get("summary") or "",
            "body": row.get("content_text") or "",
        }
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


@router.delete("/api/kb/public/doc/{token}")
def kb_delete_doc(token: str, user=Depends(current_user), conn=Depends(db)):
    if is_readonly_key(user) or user.get("role") not in ("admin", "supervisor", "editor"):
        raise HTTPException(403, "无写权限（需 editor/supervisor/admin 且非只读 Key）")
    if not token.startswith("kbd_"):
        raise HTTPException(400, "仅支持删除通过资料中心入库的文档")
    row = _v7_db.fetchone_dict(
        conn,
        "SELECT id, uploaded_by, source_kind, category, filename FROM kb_documents WHERE id = %s",
        (token,),
    )
    if not row:
        raise HTTPException(404, "文档不存在")
    role = str(user.get("role") or "")
    if role not in ("admin", "supervisor") and str(row.get("uploaded_by") or "") != str(user.get("username") or ""):
        raise HTTPException(403, "仅上传者本人、督导或管理员可删除该文档")
    rc = _v7_db.execute_write(conn, "DELETE FROM kb_documents WHERE id = %s", (token,))
    conn.commit()
    if int(rc or 0) <= 0:
        raise HTTPException(404, "文档不存在")
    if str(row.get("source_kind") or "") == "shared" and str(row.get("filename") or "").strip():
        fname = Path(str(row["filename"])).name
        raw_cat = str(row.get("category") or "其他").strip()
        if raw_cat not in (".", "..") and ".." not in raw_cat:
            cat = re.sub(r'[\\/:*?"<>|]+', "_", raw_cat).strip(" .") or "其他"
            ref = _v7_db.fetchone_dict(
                conn,
                "SELECT 1 AS hit FROM kb_documents WHERE category = %s AND filename = %s LIMIT 1",
                (row.get("category") or "", row["filename"]),
            )
            if not ref:
                shared_root = (ROOT / "projects" / SHARED).resolve()
                target_path = (shared_root / cat / fname).resolve()
                if target_path.is_relative_to(shared_root) and target_path.is_file():
                    try:
                        target_path.unlink(missing_ok=True)
                    except OSError as exc:
                        log.warning("删除知识库物理文件失败 (%s): %s", target_path, exc)
    audit(conn, user.get("id"), "kb_delete", SHARED, token, {})
    return {"ok": True, "deleted": token}


@router.get("/api/kb/public/search")
def kb_search(q: str, limit: int = Query(10, ge=1, le=50),
              user=Depends(current_user), conn=Depends(db)):
    items: list[dict] = []
    seen_titles: set[str] = set()
    q_clean = str(q or "").strip()
    tokens = [t for t in re.split(r"[\s,，。；;、/|]+", q_clean) if t][:6] if q_clean else []
    pg_ok = False
    if conn is not None and tokens:
        def _query_pg(op: str) -> list[dict]:
            conds = []
            params: list = []
            for tok in tokens:
                conds.append("(LOWER(title) LIKE LOWER(%s) OR LOWER(content_text) LIKE LOWER(%s) OR LOWER(category) LIKE LOWER(%s))")
                like = f"%{tok}%"
                params.extend([like, like, like])
            where_sql = f" {op} ".join(conds)
            return _v7_db.fetchall_dict(
                conn,
                f"""
                SELECT id, title, category, source_kind, content_text, summary
                FROM kb_documents
                WHERE {where_sql}
                ORDER BY updated_at DESC
                LIMIT %s
                """,
                tuple(params + [limit * 2]),
            )

        try:
            rows = _query_pg("AND")
            if not rows and len(tokens) > 1:
                rows = _query_pg("OR")
            pg_ok = True
            for r in rows:
                title = str(r.get("title") or "")
                body = str(r.get("content_text") or "")
                hay = f"{title} {body}".lower()
                hit_cnt = sum(1 for t in tokens if t.lower() in hay)
                low = body.lower()
                pos = min((low.find(t.lower()) for t in tokens if low.find(t.lower()) >= 0), default=-1)
                if pos >= 0:
                    start = max(0, pos - 40)
                    snippet = body[start:start + 180].replace("\n", " ")
                else:
                    snippet = str(r.get("summary") or body[:180])
                seen_titles.add(title)
                items.append({
                    "token": r["id"],
                    "dataset": r.get("category") or SHARED,
                    "source_kind": r.get("source_kind") or "shared",
                    "title": title,
                    "text": snippet,
                    "score": round(hit_cnt / max(len(tokens), 1), 3),
                })
        except Exception as exc:
            log.warning("知识库检索 DB 查询失败，降级后端检索: %s", exc)
            try:
                conn.rollback()
            except Exception:
                pass

    # 融合 manifest.yaml 中尚未迁入 kb_documents 的历史共享资料（按标题去重）
    manifest_hits = 0
    if q_clean:
        try:
            for tok, e in _shared_entries():
                nm = str(e.get("name") or "").strip()
                if nm in seen_titles:
                    continue
                md = _read_md(e) or ""
                hay = f"{nm} {e.get('category') or ''} {md}".lower()
                hit_cnt = sum(1 for t in tokens if t.lower() in hay)
                if hit_cnt <= 0:
                    continue
                pos = min((md.lower().find(t.lower()) for t in tokens if md.lower().find(t.lower()) >= 0), default=-1)
                if pos >= 0:
                    start = max(0, pos - 40)
                    snippet = re.sub(r"\s+", " ", md[start:start + 180]).strip()
                else:
                    snippet = _summary(md)
                seen_titles.add(nm)
                manifest_hits += 1
                items.append({
                    "token": tok,
                    "dataset": str(e.get("category") or SHARED),
                    "source_kind": "shared",
                    "title": nm,
                    "text": snippet,
                    "score": round(hit_cnt / max(len(tokens), 1), 3),
                })
        except Exception as exc:
            log.warning("知识库检索 manifest 融合失败: %s", exc)

    if items:
        items.sort(key=lambda x: float(x.get("score") or 0.0), reverse=True)
        return {
            "items": items[:limit],
            "backend": "pg_index" if pg_ok else "keyword_fallback",
            "degraded": not pg_ok,
            "reason": "" if pg_ok else "数据库索引不可用，已回退本地关键词检索",
        }

    from engine import kb_backend as _kb
    res = _kb.search_kb(q_clean, project=SHARED, root=ROOT, top_k=limit)
    for hit in (res.get("hits") or [])[:limit]:
        items.append({
            "dataset": SHARED,
            "title": str(hit.get("title") or hit.get("path") or ""),
            "text": str(hit.get("snippet") or hit.get("content") or ""),
            "score": hit.get("score"),
        })
    return {
        "items": items,
        "backend": res.get("backend"),
        "degraded": res.get("degraded", False),
        "reason": str(res.get("reason") or ""),
    }


@router.post("/api/kb/public/from-deliverable")
def kb_from_deliverable(
    body: FromDeliverableBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """将已有的 v7 服务单元交付物沉淀为机构范例库文档（立即解析入库可检索）。"""
    if is_readonly_key(user) or user.get("role") not in ("admin", "supervisor", "editor"):
        raise HTTPException(403, "无写权限（需 editor/supervisor/admin 且非只读 Key）")
    from api.routes.v7_common import require_v7_unit, v7_blobs_root
    from engine.v7 import blob_store, repo as v7_repo

    unit, proj = require_v7_unit(conn, user, body.unit_id, write=True)
    if unit.get("unit_kind") == "case":
        raise HTTPException(403, "个案档案受保密伦理保护，禁止发布到公共知识库")
    dlv = v7_repo.get_deliverable(conn, proj["id"], body.deliverable_key, unit_id=body.unit_id)
    if not dlv or not dlv.get("current_asset_id"):
        raise HTTPException(404, "交付物不存在或尚未生成")
    asset = blob_store.get_asset(conn, dlv["current_asset_id"])
    if not asset:
        raise HTTPException(404, "交付物资产不存在")
    raw = blob_store.read_blob(asset["blob_rel_path"], blobs_root=v7_blobs_root())
    fname = str(asset.get("orig_filename") or f"{body.deliverable_key}.docx")
    content_text = _extract_doc_text(raw, fname)
    title = f"{proj.get('short_name') or proj['slug']} · {unit.get('title')} · {Path(fname).stem}"
    cat = str(body.category or "机构范例").strip() or "机构范例"
    rec = _insert_kb_doc(
        conn,
        title=title,
        category=cat,
        source_kind="exemplar",
        project_id=proj["id"],
        unit_id=body.unit_id,
        asset_id=asset["id"],
        filename=fname,
        content_text=content_text,
        uploaded_by=str(user.get("username") or ""),
    )
    audit(conn, user.get("id"), "kb_from_deliverable", proj["slug"], rec["id"], {"key": body.deliverable_key})
    return {"ok": True, **rec}


@router.post("/api/kb/public/upload")
def kb_upload(
    request: Request,
    file: UploadFile = File(...),
    category: str = Form("其他"),
    user=Depends(current_user),
    conn=Depends(db),
):
    """直接上传文档归档入公共知识库（共享参考资料），不再依赖旧 archive.py 子进程。"""
    if is_readonly_key(user) or user.get("role") not in ("admin", "supervisor", "editor"):
        raise HTTPException(403, "无写权限（需 editor/supervisor/admin 且非只读 Key）")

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
    fd, tmp_name = tempfile.mkstemp(prefix=".kb-", suffix=".tmp", dir=str(target_dir))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out:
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
        try:
            text_exts = {".md", ".txt", ".csv", ".docx", ".pdf"}
            if target_path.suffix.lower() in text_exts and size <= 20 * 1024 * 1024:
                content_text = _extract_doc_text(target_path.read_bytes(), target_path.name)
            else:
                content_text = ""
            rec = _insert_kb_doc(
                conn,
                title=Path(target_path.name).stem,
                category=cat,
                source_kind="shared",
                filename=target_path.name,
                content_text=content_text,
                uploaded_by=str(user.get("username") or ""),
            )
            token = rec["id"]
        except Exception as exc:
            log.warning("知识库上传入索引失败 (%s): %s", target_path.name, exc)
            try:
                conn.rollback()
            except Exception:
                pass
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
