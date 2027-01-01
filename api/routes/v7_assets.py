"""v7 资产下载、预览缓存与报销品名胶囊标签路由（/api/v7/assets/*）。"""
from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, Response

from api import state as api_state
from api.deps import current_user, db
from api.errors import ApiError
from engine import office_convert as _office_convert
from engine.v7 import blob_store, db as _db
from .v7_common import (
    ALLOWED_AUDIO_EXTS,
    ALLOWED_DELIVERABLE_EXTS,
    content_disposition,
    finish_v7_write,
    is_admin,
    require_v7_project,
    require_v7_unit,
    v7_blobs_root,
)
from .v7_schemas import UpdateAssetTagsBody

log = logging.getLogger("social-work.v7.assets")
router = APIRouter(prefix="/api/v7", tags=["v7-assets"])
sw_router = APIRouter(tags=["sw-compat"])


def _require_asset(conn: Any, user: dict[str, Any], asset_id: str, *, write: bool = False) -> dict[str, Any]:
    asset = blob_store.get_asset(conn, asset_id)
    if asset is None:
        raise HTTPException(404, f"资产不存在：{asset_id}")
    uid = asset.get("unit_id")
    if uid:
        require_v7_unit(conn, user, str(uid), write=write, allow_deleted=True)
        return asset
    pid = asset.get("project_id")
    if pid:
        require_v7_project(conn, user, str(pid), write=write)
    elif not is_admin(user):
        raise HTTPException(403, "仅管理员可访问或修改未归属资产")
    return asset


@router.get(
    "/assets/{asset_id}/download",
    response_class=FileResponse,
    responses={
        200: {
            "description": "资产原始二进制文件流",
            "content": {"application/octet-stream": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
def api_v7_download_asset(asset_id: str, user=Depends(current_user), conn=Depends(db)):
    asset = _require_asset(conn, user, asset_id, write=False)
    try:
        path = blob_store.blob_abs_path(asset["blob_rel_path"], blobs_root=v7_blobs_root())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not path.is_file():
        raise HTTPException(404, "资产物理文件缺失")
    orig_name = str(asset.get("orig_filename") or asset["id"])
    ext = Path(orig_name).suffix.lower()
    raw_mime = str(asset.get("mime_type") or "application/octet-stream").strip() or "application/octet-stream"
    low_mime = raw_mime.lower()
    if (
        ext not in (ALLOWED_DELIVERABLE_EXTS | ALLOWED_AUDIO_EXTS)
        or any(tok in low_mime for tok in ("svg", "html", "javascript", "xml"))
    ):
        media_type = "application/octet-stream"
    else:
        media_type = raw_mime
    headers = {
        "Content-Disposition": content_disposition(orig_name),
        "ETag": f"\"{asset['sha256']}\"",
        "X-Content-Type-Options": "nosniff",
    }
    return FileResponse(str(path), media_type=media_type, headers=headers)


@router.get(
    "/assets/{asset_id}/preview",
    response_class=FileResponse,
    responses={
        200: {
            "description": "资产预览流（图片/PDF 内联，其余强制下载）",
            "content": {
                "application/pdf": {"schema": {"type": "string", "format": "binary"}},
                "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
                "image/png": {"schema": {"type": "string", "format": "binary"}},
                "application/octet-stream": {"schema": {"type": "string", "format": "binary"}},
            },
        }
    },
)
def api_v7_preview_asset(asset_id: str, user=Depends(current_user), conn=Depends(db)):
    """图片与 PDF 直接内联返回；Office 文件通过 LibreOffice 转 PDF 按 sha256 缓存。"""
    asset = _require_asset(conn, user, asset_id, write=False)
    try:
        src_path = blob_store.blob_abs_path(asset["blob_rel_path"], blobs_root=v7_blobs_root())
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if not src_path.is_file():
        raise HTTPException(404, "资产物理文件缺失")

    ext = Path(str(asset.get("orig_filename") or src_path.name)).suffix.lower()
    _safe_inline_mimes = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".gif": "image/gif",
        ".bmp": "image/bmp",
        ".webp": "image/webp",
        ".pdf": "application/pdf",
    }
    if ext in _safe_inline_mimes:
        headers = {
            "Content-Disposition": content_disposition(str(asset.get("orig_filename") or asset["id"]), inline=True),
            "ETag": f"\"{asset['sha256']}\"",
            "X-Content-Type-Options": "nosniff",
        }
        if ext == ".pdf":
            headers["Content-Security-Policy"] = "sandbox"
        return FileResponse(
            str(src_path),
            media_type=_safe_inline_mimes[ext],
            headers=headers,
        )

    if ext in (".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt"):
        cache_dir = Path(api_state.ROOT) / "var" / "preview_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)
        cached_file = cache_dir / f"{asset['sha256']}.pdf"
        if cached_file.is_file():
            return FileResponse(
                str(cached_file),
                media_type="application/pdf",
                headers={
                    "Content-Disposition": content_disposition(f"{Path(asset['orig_filename']).stem}.pdf", inline=True),
                    "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "sandbox",
                },
            )
        if not _office_convert.available():
            raise HTTPException(503, "服务器未安装 LibreOffice，暂不支持 Office 在线预览")
        fd, tmp_name = tempfile.mkstemp(prefix="sw-prev-", suffix=ext)
        os.close(fd)
        tmp_src = Path(tmp_name)
        try:
            tmp_src.write_bytes(src_path.read_bytes())
            pdf_path = _office_convert.to_pdf(tmp_src, cache_dir)
            if pdf_path.is_file() and pdf_path != cached_file:
                os.replace(pdf_path, cached_file)
            return FileResponse(
                str(cached_file),
                media_type="application/pdf",
                headers={
                    "Content-Disposition": content_disposition(f"{Path(asset['orig_filename']).stem}.pdf", inline=True),
                    "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "sandbox",
                },
            )
        except Exception as exc:
            log.warning("Office 预览转换失败 (%s): %s", asset_id, exc)
            raise HTTPException(500, "文档预览转换失败，请下载后查看") from None
        finally:
            tmp_src.unlink(missing_ok=True)
            if "pdf_path" in locals() and pdf_path is not None and pdf_path != cached_file:
                Path(pdf_path).unlink(missing_ok=True)

    # 非白名单类型（含 .html/.svg 等）强制流式下载，杜绝存储型 XSS 与整文件读入内存 OOM
    return FileResponse(
        str(src_path),
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": content_disposition(str(asset.get("orig_filename") or asset["id"]), inline=False),
            "X-Content-Type-Options": "nosniff",
        },
    )


def _do_update_asset_tags(
    asset_id: str,
    body: UpdateAssetTagsBody,
    user: dict[str, Any],
    conn: Any,
):
    """更新照片的报销品名胶囊标签（`matched_items`）及可选归类目录（`collection_key`）。"""
    asset = _require_asset(conn, user, asset_id, write=True)
    meta = dict(asset.get("extracted_meta") or {})
    if body.matched_items is not None:
        meta["matched_items"] = [str(x).strip() for x in body.matched_items if str(x).strip()]
    if body.collection_key is not None and body.collection_key.strip():
        meta["collection_key"] = body.collection_key.strip()
    _db.execute_write(
        conn,
        "UPDATE v7_assets SET extracted_meta = %s WHERE id = %s",
        (_db.json_dumps(meta), asset_id),
    )
    conn.commit()
    finish_v7_write(conn, user, "v7_update_asset_tags", target=asset_id, detail=meta)
    return blob_store.get_asset(conn, asset_id)


@router.patch("/assets/{asset_id}/tags", operation_id="api_v7_patch_asset_tags")
def api_v7_patch_asset_tags(
    asset_id: str,
    body: UpdateAssetTagsBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    return _do_update_asset_tags(asset_id, body, user, conn)


@router.put("/assets/{asset_id}/tags", operation_id="api_v7_put_asset_tags")
def api_v7_put_asset_tags(
    asset_id: str,
    body: UpdateAssetTagsBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    return _do_update_asset_tags(asset_id, body, user, conn)


@sw_router.post("/api/sw/transcribe")
def api_sw_transcribe(
    file: UploadFile = File(...),
    language: str = Form("zh"),
    _user=Depends(current_user),
):
    """服务端语音转文字兜底（Web 端语音速记 / 移动端调用）。"""
    from engine import asr as _asr

    raw = file.file.read(_asr.MAX_AUDIO_BYTES + 1)
    if not raw:
        raise ApiError(400, "EMPTY_AUDIO", "音频文件为空")
    if len(raw) > _asr.MAX_AUDIO_BYTES:
        mb = _asr.MAX_AUDIO_BYTES // (1024 * 1024)
        raise ApiError(413, "AUDIO_TOO_LARGE", f"音频文件超过上限 {mb} MB")
    try:
        return _asr.transcribe_audio_bytes(raw, filename=file.filename or "audio.m4a", language=language)
    except ValueError as exc:
        raise ApiError(400, "INVALID_AUDIO", str(exc)) from exc
    except OverflowError as exc:
        raise ApiError(413, "AUDIO_TOO_LARGE", str(exc)) from exc
    except _asr.AsrUnavailableError as exc:
        raise ApiError(503, "ASR_UNAVAILABLE", str(exc), "请检查本机 faster-whisper 环境") from exc
