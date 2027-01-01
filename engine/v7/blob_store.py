"""v7 内容寻址二进制资产池（Blob Store）。

物理存储布局：`<blobs_root>/<sha256[:2]>/<sha256><ext>`。
特点：
- 全局 SHA-256 内容去重：相同字节文件只落盘一次；
- 纯 Pillow 64-bit dHash 感知哈希（9x8 灰度差分，零新增依赖），支持跨活动相似图查重；
- 发票号索引查询，支持跨活动重票拦截；
- 全路径严格防穿越校验。
"""
from __future__ import annotations

import logging
import mimetypes
import os
from io import BytesIO
from pathlib import Path
from typing import Any, Iterable

from engine.common import atomic_write_bytes, sha256_of
from . import db as _db

log = logging.getLogger("social-work.v7.blob_store")

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif"}
PDF_EXTS = {".pdf"}
DOCX_EXTS = {".docx", ".doc"}
XLSX_EXTS = {".xlsx", ".xls"}
AUDIO_EXTS = {".m4a", ".ogg", ".wav", ".mp3", ".opus", ".aac", ".flac"}


def default_blobs_root() -> Path:
    """默认资产池根目录：`<SOCIAL_WORK_ROOT>/blobs`。"""
    root = os.environ.get("SOCIAL_WORK_ROOT", "/srv/social-work").strip() or "/srv/social-work"
    return Path(root) / "blobs"


def _resolve_blobs_root(blobs_root: Path | str | None = None) -> Path:
    return Path(blobs_root) if blobs_root is not None else default_blobs_root()


def _safe_ext(orig_filename: str) -> str:
    ext = Path(str(orig_filename or "")).suffix.lower()
    if not ext:
        return ""
    if len(ext) > 16 or not ext.startswith(".") or not ext[1:].isalnum():
        return ""
    return ext


def infer_media_kind(filename: str, mime_type: str = "") -> str:
    """按扩展名/MIME 粗分媒体类型。"""
    ext = _safe_ext(filename)
    mt = str(mime_type or "").lower()
    if ext in IMAGE_EXTS or mt.startswith("image/"):
        return "photo"
    if ext in PDF_EXTS or mt == "application/pdf":
        return "pdf"
    if ext in DOCX_EXTS:
        return "docx"
    if ext in XLSX_EXTS:
        return "xlsx"
    if ext in AUDIO_EXTS or mt.startswith("audio/"):
        return "audio"
    return "doc"


def compute_dhash(data: bytes) -> tuple[str, int | None, int | None]:
    """用 Pillow 计算图片 64-bit dHash（9×8 灰度差分哈希），返回 (hex16, width, height)。

    非图片或解码失败返回 ("", None, None)，不抛异常。
    """
    if not data:
        return "", None, None
    try:
        from PIL import Image, ImageOps

        with Image.open(BytesIO(data)) as img:
            img = ImageOps.exif_transpose(img)
            width, height = int(img.width), int(img.height)
            if width < 1 or height < 1:
                return "", None, None
            gray = img.convert("L").resize((9, 8), Image.Resampling.LANCZOS)
            pixels = list(gray.tobytes())
    except Exception:
        return "", None, None

    bits = 0
    for row in range(8):
        offset = row * 9
        for col in range(8):
            bits = (bits << 1) | (1 if pixels[offset + col] > pixels[offset + col + 1] else 0)
    return f"{bits:016x}", width, height


def hamming_distance(h1: str, h2: str) -> int:
    """计算两个 16 位十六进制 64-bit 哈希的汉明距离。"""
    s1 = str(h1 or "").strip().lower()
    s2 = str(h2 or "").strip().lower()
    if len(s1) != 16 or len(s2) != 16:
        raise ValueError(f"哈希格式非法（需 16 位十六进制）：{h1!r} / {h2!r}")
    v1 = int(s1, 16)
    v2 = int(s2, 16)
    return (v1 ^ v2).bit_count()


def blob_rel_path_for(sha256: str, ext: str = "") -> str:
    """计算相对路径：`blobs/<sha[:2]>/<sha><ext>`。"""
    digest = str(sha256 or "").strip().lower()
    if len(digest) != 64:
        raise ValueError(f"无效的 sha256：{sha256!r}")
    return f"{digest[:2]}/{digest}{ext}"


def blob_abs_path(blob_rel_path: str, blobs_root: Path | str | None = None) -> Path:
    """把库内 `blob_rel_path` 解析为绝对路径并做防目录穿越校验。"""
    root = _resolve_blobs_root(blobs_root).resolve()
    rel = str(blob_rel_path or "").strip().lstrip("/")
    if not rel or ".." in Path(rel).parts:
        raise ValueError(f"非法的资产相对路径：{blob_rel_path!r}")
    # 兼容存成 `blobs/<xx>/<sha>.ext` 或 `<xx>/<sha>.ext` 两种写法
    if rel.startswith("blobs/"):
        rel = rel[len("blobs/"):]
    if not rel:
        raise ValueError(f"非法的资产相对路径：{blob_rel_path!r}")
    target = (root / rel).resolve()
    try:
        target.relative_to(root)
    except ValueError as exc:
        raise ValueError(f"资产路径越界：{blob_rel_path!r}") from exc
    return target


def read_blob(blob_rel_path: str, blobs_root: Path | str | None = None) -> bytes:
    """读取资产二进制内容。"""
    return blob_abs_path(blob_rel_path, blobs_root=blobs_root).read_bytes()


def _hydrate_asset_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["extracted_meta"] = _db.json_loads(out.get("extracted_meta"), {})
    return out


def get_asset(conn: Any, asset_id: str) -> dict[str, Any] | None:
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_assets WHERE id = %s", (asset_id,))
    return _hydrate_asset_row(row)


def write_blob_only(
    data: bytes | Path,
    orig_filename: str,
    *,
    blobs_root: Path | str | None = None,
) -> tuple[str, str, int]:
    """仅把二进制按 SHA-256 原子写入资产池，返回 `(sha256, blob_rel_path, byte_size)`。"""
    raw = data.read_bytes() if isinstance(data, Path) else bytes(data)
    digest = sha256_of(raw)
    ext = _safe_ext(orig_filename)
    inner_rel = blob_rel_path_for(digest, ext)
    root = _resolve_blobs_root(blobs_root)
    dst = root / inner_rel
    if not dst.is_file():
        atomic_write_bytes(dst, raw)
    return digest, f"blobs/{inner_rel}", len(raw)


def put_blob(
    conn: Any,
    data: bytes | Path,
    *,
    orig_filename: str,
    project_id: str | None = None,
    unit_id: str | None = None,
    mime_type: str = "",
    media_kind: str = "",
    uploaded_by: str = "",
    ocr_text: str = "",
    invoice_no: str = "",
    extracted_meta: dict[str, Any] | None = None,
    blobs_root: Path | str | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """将二进制写入内容寻址池并在 `v7_assets` 登记元数据，返回完整资产记录。"""
    raw = data.read_bytes() if isinstance(data, Path) else bytes(data)
    filename = Path(str(orig_filename or "file")).name or "file"
    guessed_mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    mt = str(mime_type or "").strip() or guessed_mime
    kind = str(media_kind or "").strip() or infer_media_kind(filename, mt)

    digest, stored_rel, byte_size = write_blob_only(raw, filename, blobs_root=blobs_root)

    phash = ""
    width: int | None = None
    height: int | None = None
    if kind == "photo":
        phash, width, height = compute_dhash(raw)

    aid = _db.new_id("ast")
    meta_dict = dict(extracted_meta or {})
    inv = str(invoice_no or "").strip()

    try:
        _db.execute_write(
            conn,
            """
            INSERT INTO v7_assets (
                id, project_id, unit_id, sha256, phash, blob_rel_path,
                orig_filename, mime_type, byte_size, width, height,
                media_kind, ocr_text, invoice_no, extracted_meta, uploaded_by
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                aid,
                project_id,
                unit_id,
                digest,
                phash,
                stored_rel,
                filename,
                mt,
                byte_size,
                width,
                height,
                kind,
                str(ocr_text or ""),
                inv,
                _db.json_dumps(meta_dict),
                str(uploaded_by or ""),
            ),
        )
        if commit:
            conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    return get_asset(conn, aid) or {
        "id": aid,
        "project_id": project_id,
        "unit_id": unit_id,
        "sha256": digest,
        "phash": phash,
        "blob_rel_path": stored_rel,
        "orig_filename": filename,
        "mime_type": mt,
        "byte_size": byte_size,
        "width": width,
        "height": height,
        "media_kind": kind,
        "ocr_text": str(ocr_text or ""),
        "invoice_no": inv,
        "extracted_meta": meta_dict,
        "uploaded_by": str(uploaded_by or ""),
    }


FORM_DOC_KEYWORDS: tuple[str, ...] = (
    "签到", "满意度", "调查表", "测评表", "领取表", "发放表",
    "登记表", "记录表", "排查", "监督记录", "决算", "报销",
    "证明单", "申请单", "发票", "收据", "回执", "清单",
    "汇总表", "统计表", "台账", "合同", "协议", "签字", "补贴",
)


def is_form_or_document_image(orig_filename: str, extracted_meta: Any = None) -> bool:
    """判断图片是否为标准化表单/票据/签字扫描件（版式高度相似，不应做感知哈希 dHash 查重）。"""
    meta = _db.json_loads(extracted_meta, {})
    if not isinstance(meta, dict):
        meta = {}
    if meta.get("signed_for"):
        return True
    if str(meta.get("collection_key") or "") in {"invoices", "extra_evidence", "satisfaction_raw"}:
        return True
    hay = f"{orig_filename or ''} {meta.get('legacy_rel') or ''}"
    return any(kw in hay for kw in FORM_DOC_KEYWORDS)


def load_photo_index(conn: Any) -> list[dict[str, Any]]:
    """一次性轻量读取全库仍归属于有效服务单元的照片查重索引（排除已忽略解绑废片）。"""
    return _db.fetchall_dict(
        conn,
        """
        SELECT id, project_id, unit_id, orig_filename, sha256, phash, extracted_meta
        FROM v7_assets
        WHERE media_kind = 'photo'
          AND unit_id IS NOT NULL
          AND (phash <> '' OR sha256 <> '')
        """,
    )


def find_duplicate_photos(
    conn: Any,
    phash: str,
    *,
    sha256: str = "",
    exclude_unit_id: str | None = None,
    max_hamming: int = 4,
    exact_only: bool = False,
    preloaded_photos: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """跨活动查找内容完全相同（sha256）或感知哈希相似（汉明距离 <= max_hamming）的照片。

    `exact_only=True` 时仅比对 `sha256` 完全一致的文件（用于表单/扫描件，避免统一版式误报）。
    """
    norm_hash = str(phash or "").strip().lower()
    norm_sha = str(sha256 or "").strip().lower()
    if not norm_hash and not norm_sha:
        return []

    if preloaded_photos is not None:
        rows = [
            r for r in preloaded_photos
            if r.get("unit_id") is not None and (exclude_unit_id is None or r.get("unit_id") != exclude_unit_id)
        ]
    elif exclude_unit_id is not None:
        rows = _db.fetchall_dict(
            conn,
            """
            SELECT id, project_id, unit_id, orig_filename, sha256, phash, extracted_meta
            FROM v7_assets
            WHERE media_kind = 'photo'
              AND unit_id IS NOT NULL
              AND unit_id <> %s
              AND (phash <> '' OR sha256 = %s)
            """,
            (exclude_unit_id, norm_sha),
        )
    else:
        rows = _db.fetchall_dict(
            conn,
            """
            SELECT id, project_id, unit_id, orig_filename, sha256, phash, extracted_meta
            FROM v7_assets
            WHERE media_kind = 'photo'
              AND unit_id IS NOT NULL
              AND (phash <> '' OR sha256 = %s)
            """,
            (norm_sha,),
        )

    hits: list[dict[str, Any]] = []
    for row in rows:
        row_sha = str(row.get("sha256") or "").strip().lower()
        row_ph = str(row.get("phash") or "").strip().lower()
        if norm_sha and row_sha == norm_sha:
            item = dict(row)
            item["match_type"] = "sha256"
            item["distance"] = 0
            hits.append(item)
            continue
        if exact_only:
            continue
        if len(norm_hash) == 16 and len(row_ph) == 16:
            dist = hamming_distance(norm_hash, row_ph)
            if dist <= max_hamming:
                item = dict(row)
                item["match_type"] = "dhash"
                item["distance"] = dist
                hits.append(item)
    hits.sort(key=lambda x: (int(x.get("distance", 99)), str(x.get("id", ""))))
    return hits


def find_duplicate_invoices(
    conn: Any,
    invoice_no: str,
    *,
    exclude_unit_id: str | None = None,
) -> list[dict[str, Any]]:
    """跨活动查找相同发票号（`v7_assets` 表）的票据资产。"""
    inv = str(invoice_no or "").strip()
    if not inv:
        return []
    if exclude_unit_id is not None:
        rows = _db.fetchall_dict(
            conn,
            """
            SELECT * FROM v7_assets
            WHERE invoice_no = %s
              AND (unit_id IS NULL OR unit_id <> %s)
            """,
            (inv, exclude_unit_id),
        )
    else:
        rows = _db.fetchall_dict(
            conn,
            "SELECT * FROM v7_assets WHERE invoice_no = %s",
            (inv,),
        )
    return [_hydrate_asset_row(r) for r in rows if r is not None]


def store_generated_deliverable(
    conn: Any,
    data: bytes,
    *,
    project_id: str,
    unit_id: str | None,
    deliverable_key: str,
    filename: str,
    media_kind: str = "docx",
    mime_type: str = "",
    uploaded_by: str = "",
    extracted_meta: dict[str, Any] | None = None,
    source: str = "generated",
    based_on_facts_rev: int | None = None,
    facts_snapshot: dict[str, Any] | None = None,
    blobs_root: Path | str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """统一交付物落盘：写入 content-addressed blob 并单事务原子 upsert v7_deliverables。"""
    from . import repo as _repo

    asset = put_blob(
        conn,
        data,
        orig_filename=filename,
        project_id=project_id,
        unit_id=unit_id,
        mime_type=mime_type,
        media_kind=media_kind,
        uploaded_by=uploaded_by,
        extracted_meta=extracted_meta,
        blobs_root=blobs_root,
        commit=False,
    )
    try:
        dlv = _repo.upsert_deliverable(
            conn,
            project_id=project_id,
            unit_id=unit_id,
            deliverable_key=deliverable_key,
            current_asset_id=asset["id"],
            source=source,
            based_on_facts_rev=based_on_facts_rev,
            facts_snapshot=facts_snapshot,
            commit=False,
        )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise
    return asset, dlv


def gc_orphan_blobs(
    conn: Any,
    candidates: Iterable[tuple[str, str]],
    *,
    blobs_root: Path | str | None = None,
) -> int:
    """删除无任何 `v7_assets` 记录引用的物理 blob 文件及对应 `preview_cache` 预览缓存。"""
    rel_set: set[str] = set()
    sha_set: set[str] = set()
    for rel, sha in candidates:
        r = str(rel or "").strip()
        s = str(sha or "").strip().lower()
        if r:
            rel_set.add(r)
        if len(s) == 64:
            sha_set.add(s)

    removed = 0
    for rel in sorted(rel_set):
        ref = _db.fetchone_dict(
            conn,
            "SELECT 1 AS hit FROM v7_assets WHERE blob_rel_path = %s LIMIT 1",
            (rel,),
        )
        if ref:
            continue
        try:
            target = blob_abs_path(rel, blobs_root=blobs_root)
            if target.is_file():
                target.unlink(missing_ok=True)
                removed += 1
        except (OSError, ValueError) as exc:
            log.debug("清理孤儿 blob 跳过 (%s): %s", rel, exc)

    cache_dir = _resolve_blobs_root(blobs_root).parent / "var" / "preview_cache"
    for sha in sorted(sha_set):
        ref = _db.fetchone_dict(
            conn,
            "SELECT 1 AS hit FROM v7_assets WHERE sha256 = %s LIMIT 1",
            (sha,),
        )
        if ref:
            continue
        cached = cache_dir / f"{sha}.pdf"
        try:
            if cached.is_file():
                cached.unlink(missing_ok=True)
                removed += 1
        except OSError as exc:
            log.debug("清理预览缓存跳过 (%s): %s", cached, exc)
    return removed
