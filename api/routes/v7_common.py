"""v7 API 路由公共辅助：Blob 路径解析、项目/单元 RBAC 鉴权与下载响应头。"""
from __future__ import annotations

import logging
import threading
import time
import urllib.parse
from pathlib import Path
from typing import Any

from fastapi import HTTPException, Request, UploadFile

from api import state as api_state
from api.apikey import is_readonly_key
from api.settings import SETTINGS
from engine import suites as _suites
from engine.v7 import db as _db
from engine.v7 import repo as _repo

log = logging.getLogger("social-work.v7.common")

_DASHBOARD_CACHE_LOCK = threading.Lock()
_DASHBOARD_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_DASHBOARD_CACHE_EPOCH = 0
_DASHBOARD_CACHE_TTL_SEC = 30.0


def get_v7_dashboard_cache_epoch() -> int:
    with _DASHBOARD_CACHE_LOCK:
        return _DASHBOARD_CACHE_EPOCH


def invalidate_v7_dashboard_cache() -> None:
    """任意 v7 写操作后调用，使驾驶舱短缓存立即失效。"""
    global _DASHBOARD_CACHE_EPOCH
    with _DASHBOARD_CACHE_LOCK:
        _DASHBOARD_CACHE_EPOCH += 1
        _DASHBOARD_CACHE.clear()


def finish_v7_write(
    conn: Any,
    user: dict[str, Any],
    action: str,
    *,
    project: str = "",
    target: str = "",
    detail: dict[str, Any] | None = None,
    request: Request | None = None,
) -> None:
    """写操作统一收尾：立即失效驾驶舱短缓存并安全写入审计日志。"""
    invalidate_v7_dashboard_cache()
    try:
        from api.shared import audit as _audit_mod
        _audit_mod.audit(
            conn,
            user.get("id"),
            action,
            project=project,
            target=target,
            detail=detail or {},
            ip=client_ip_of(request),
        )
    except Exception as exc:
        log.warning("审计日志写入失败 (%s): %s", action, exc)
        try:
            conn.rollback()
        except Exception:
            pass


def get_v7_dashboard_cache(user_key: tuple[Any, ...]) -> dict[str, Any] | None:
    now = time.monotonic()
    with _DASHBOARD_CACHE_LOCK:
        entry = _DASHBOARD_CACHE.get((user_key, _DASHBOARD_CACHE_EPOCH))
        if entry and (now - entry[0]) < _DASHBOARD_CACHE_TTL_SEC:
            return entry[1]
    return None


def set_v7_dashboard_cache(
    user_key: tuple[Any, ...],
    payload: dict[str, Any],
    *,
    expected_epoch: int | None = None,
) -> None:
    now = time.monotonic()
    with _DASHBOARD_CACHE_LOCK:
        if expected_epoch is not None and expected_epoch != _DASHBOARD_CACHE_EPOCH:
            return
        if len(_DASHBOARD_CACHE) > 64:
            _DASHBOARD_CACHE.clear()
        _DASHBOARD_CACHE[(user_key, _DASHBOARD_CACHE_EPOCH)] = (now, payload)


ALLOWED_DELIVERABLE_EXTS = frozenset({
    ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".pdf",
    ".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif",
    ".txt", ".md", ".csv",
})
ALLOWED_WPS_SYNC_EXTS = frozenset({
    ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt", ".pdf",
})
ALLOWED_AUDIO_EXTS = frozenset({
    ".m4a", ".ogg", ".wav", ".mp3", ".opus", ".aac", ".flac",
})
ALLOWED_INBOX_EXTS = ALLOWED_DELIVERABLE_EXTS | ALLOWED_AUDIO_EXTS


def validate_upload_extension(
    filename: str,
    *,
    allowed: frozenset[str],
    label: str = "文件",
) -> str:
    """校验上传文件扩展名白名单并返回安全文件名，拒绝无后缀或非法后缀。"""
    safe_name = Path(str(filename or "")).name
    ext = Path(safe_name).suffix.lower()
    if not ext or ext not in allowed:
        raise HTTPException(400, f"不支持的{label}类型：{ext or '(无后缀)'}")
    return safe_name


def validate_unit_deliverable_key(suite_name: str, unit_kind: str, deliverable_key: str) -> str:
    """按当前套系配置校验服务单元交付物键（含 packs 派生键如 invoice_detail）。"""
    profile = _suites.suite_unit_profile(
        str(suite_name or "").strip() or _suites.DEFAULT_SUITE_NAME,
        unit_kind=str(unit_kind or "activity").strip() or "activity",
    )
    allowed = {
        str(s.get("key") or "").strip()
        for s in (profile.get("deliverables") or [])
        if isinstance(s, dict) and str(s.get("key") or "").strip()
    }
    for keys in (profile.get("packs") or {}).values():
        if isinstance(keys, (list, tuple, set)):
            allowed.update(str(k).strip() for k in keys if str(k).strip())
    key = str(deliverable_key or "").strip()
    if not key or key not in allowed:
        raise HTTPException(400, f"不支持的服务单元交付物键：{key or '(空)'}")
    return key


def validate_project_deliverable_key(suite_name: str, deliverable_key: str) -> str:
    """按当前套系配置校验项目级交付物键。"""
    specs = _suites.suite_project_deliverables(
        str(suite_name or "").strip() or _suites.DEFAULT_SUITE_NAME
    )
    allowed = {
        str(s.get("key") or "").strip()
        for s in specs
        if isinstance(s, dict) and str(s.get("key") or "").strip()
    }
    key = str(deliverable_key or "").strip()
    if not key or key not in allowed:
        raise HTTPException(400, f"不支持的项目级交付物键：{key or '(空)'}")
    return key


def default_max_upload_bytes() -> int:
    try:
        mb = int((SETTINGS.upload or {}).get("max_mb") or 50)
    except Exception:
        mb = 50
    return max(1, mb) * 1024 * 1024


async def read_upload_bounded(uf: UploadFile, max_bytes: int | None = None) -> bytes:
    """分块读取上传文件并严格限制最大字节数，避免 OOM（超限返回 HTTP 413）。"""
    limit = int(max_bytes) if max_bytes is not None else default_max_upload_bytes()
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await uf.read(1024 * 1024)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(413, f"文件过大，超过上限 {limit // (1024 * 1024)} MB")
        chunks.append(chunk)
    return b"".join(chunks)


def client_ip_of(request: Request | None) -> str:
    if request is None:
        return ""
    xff = str(request.headers.get("x-forwarded-for") or "").strip()
    if xff:
        return xff.split(",")[0].strip()
    return str(getattr(getattr(request, "client", None), "host", "") or "")


def v7_blobs_root() -> Path:
    """动态读取 `api.state.ROOT / 'blobs'`，确保测试 monkeypatch 生效。"""
    return Path(api_state.ROOT) / "blobs"


def is_admin(user: dict[str, Any]) -> bool:
    return str(user.get("role") or "") == "admin"


def is_supervisor(user: dict[str, Any]) -> bool:
    return str(user.get("role") or "") == "supervisor"


def can_review_project(conn: Any, user: dict[str, Any], proj: dict[str, Any]) -> bool:
    """admin 恒可审阅；supervisor 仅可审阅其已授权的项目。"""
    if is_readonly_key(user):
        return False
    if is_admin(user):
        return True
    if is_supervisor(user):
        return _project_access_level(conn, user, proj) is not None
    return False


def can_global_write(user: dict[str, Any]) -> bool:
    if is_readonly_key(user):
        return False
    return str(user.get("role") or "") in ("admin", "supervisor", "editor")


def allowed_project_keys(user: dict[str, Any]) -> set[str] | None:
    """`admin` 返回 `None`（不限制）；其他角色返回授权项目标识集合。"""
    if is_admin(user):
        return None
    raw = user.get("projects")
    if isinstance(raw, dict):
        return {str(k).strip() for k in raw.keys() if str(k).strip()}
    if isinstance(raw, (list, tuple, set)):
        return {str(k).strip() for k in raw if str(k).strip()}
    return set()


def _project_access_level(conn: Any, user: dict[str, Any], proj: dict[str, Any]) -> str | None:
    """返回 `'write'` / `'read'` / `None`（无权）。"""
    if is_admin(user):
        return "write"
    raw = user.get("projects")
    if isinstance(raw, dict):
        mapping = {str(k).strip(): str(v or "read").strip().lower() for k, v in raw.items()}
    elif isinstance(raw, (list, tuple, set)):
        mapping = {str(k).strip(): "write" for k in raw if str(k).strip()}
    else:
        return None

    keys = {
        str(proj.get("id") or "").strip(),
        str(proj.get("slug") or "").strip(),
        str(proj.get("name") or "").strip(),
    }
    alias_rows = _db.fetchall_dict(
        conn, "SELECT alias_name FROM v7_project_aliases WHERE project_id = %s", (proj["id"],)
    )
    keys.update(str(r.get("alias_name") or "").strip() for r in alias_rows)

    best: str | None = None
    for k in keys:
        if not k or k not in mapping:
            continue
        lvl = mapping[k]
        if lvl == "write":
            best = "write"
            break
        best = "read"
    return best


def require_v7_project(
    conn: Any,
    user: dict[str, Any],
    project_id: str,
    *,
    write: bool = False,
) -> dict[str, Any]:
    """解析项目并校验当前用户读/写权限。"""
    proj = _repo.get_project(conn, project_id)
    if proj is None:
        raise HTTPException(404, f"项目不存在：{project_id}")

    access = _project_access_level(conn, user, proj)
    if access is None:
        raise HTTPException(403, "无权访问该项目")

    if write:
        if not can_global_write(user):
            raise HTTPException(403, "无写权限（需 editor/admin 且非只读 Key）")
        if access != "write":
            raise HTTPException(403, "仅对该项目拥有只读权限")
    return proj


def can_access_unit(conn: Any, user: dict[str, Any], unit: dict[str, Any], proj: dict[str, Any]) -> bool:
    """个案保密隔离：指定 case_owner_id 的个案仅 admin / 项目督导 / 责任社工本人可访问。"""
    if unit.get("unit_kind") != "case":
        return True
    owner_id = unit.get("case_owner_id")
    if owner_id is None:
        return True
    if is_admin(user):
        return True
    if is_supervisor(user) and _project_access_level(conn, user, proj) is not None:
        return True
    return int(user.get("id") or 0) == int(owner_id)


def require_v7_unit(
    conn: Any,
    user: dict[str, Any],
    unit_id: str,
    *,
    write: bool = False,
    allow_deleted: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """加载服务单元与所属项目，并执行项目级 RBAC、软删与个案保密隔离校验。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None or (not allow_deleted and unit.get("deleted_at")):
        raise HTTPException(404, f"服务单元不存在：{unit_id}")
    proj = require_v7_project(conn, user, unit["project_id"], write=write)
    if not can_access_unit(conn, user, unit, proj):
        raise HTTPException(403, "个案档案受保密伦理保护，仅责任社工与授权督导可见")
    return unit, proj


def content_disposition(filename: str, *, inline: bool = False) -> str:
    """RFC 5987 UTF-8 编码下载/内联响应头，安全兼容中文文件名与可读 ASCII 回退。"""
    import re as _re

    safe = str(filename or "file").replace("\r", "").replace("\n", "").replace("\\", "_").replace('"', "_")
    mode = "inline" if inline else "attachment"
    p = Path(safe)
    ext = p.suffix.encode("ascii", "ignore").decode("ascii")
    raw_stem = p.stem.encode("ascii", "ignore").decode("ascii")
    ascii_stem = _re.sub(r"[^A-Za-z0-9._-]+", "-", raw_stem).strip("-_.")
    if not ascii_stem:
        ascii_stem = "download"
    elif ascii_stem.isdigit():
        ascii_stem = f"download-{ascii_stem}"
    fallback = f"{ascii_stem}{ext}"
    quoted = urllib.parse.quote(safe, safe="")
    return f"{mode}; filename=\"{fallback}\"; filename*=UTF-8''{quoted}"
