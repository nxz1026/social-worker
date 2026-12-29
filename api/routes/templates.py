"""模板套管理、预检与 LLM 指标只读端点。"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from api.deps import current_user, db, require_admin
from api.shared import audit as _audit_mod
from api.state import _root
from engine import fill as _fill
from engine import llm_metrics as _llm_metrics
from engine import suites as _suites

router = APIRouter(tags=["templates"])

_ARCHIVE_MAX_BYTES = 50 * 1024 * 1024


def _lib_dir() -> Path:
    return _root() / "templates" / "library"


def _validate_suite(suite: str | None = None) -> str:
    try:
        return _suites.validate_suite_name(suite)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None


def _template_entry(p: Path, suite_name: str, lib: Path) -> dict:
    try:
        placeholders = _fill.scan_placeholders(p)
    except Exception:
        placeholders = []
    name = p.stem
    _suites.canonical_template_name(name, library_dir=lib)
    schema = _suites.load_suite_schema(suite_name, library_dir=lib) if hasattr(_suites, "load_suite_schema") else {}
    reason = ""
    if isinstance(schema, dict):
        disabled = schema.get("no_generate") or {}
        if isinstance(disabled, dict) and name in disabled:
            reason = str(disabled[name] or "")
    return {
        "name": name,
        "suite": suite_name,
        "kind": p.suffix.lower().lstrip("."),
        "placeholders": placeholders,
        "fillable": not bool(reason),
        "reason": reason,
    }


@router.get("/api/template-suites")
def api_template_suites(_user=Depends(current_user)):
    lib = _lib_dir()
    return {
        "suites": _suites.list_template_suites(library_dir=lib),
        "default": _suites.DEFAULT_TEMPLATE_SUITE,
    }


@router.get("/api/templates")
def api_templates(suite: str | None = None, _user=Depends(current_user)):
    suite_name = _validate_suite(suite)
    lib = _lib_dir()
    suite_dir = lib / suite_name
    if not suite_dir.is_dir():
        return []
    return [
        _template_entry(p, suite_name, lib)
        for p in sorted(suite_dir.iterdir(), key=lambda x: x.name)
        if p.is_file() and p.suffix.lower() in (".docx", ".xlsx")
    ]


@router.post("/api/template-suites")
def api_create_template_suite(body: dict, user=Depends(require_admin), conn=Depends(db)):
    raw = str((body or {}).get("name") or "").strip()
    if not raw:
        raise HTTPException(400, "模板套名称不能为空")
    suite_name = _validate_suite(raw)
    suite_dir = _lib_dir() / suite_name
    if suite_dir.exists():
        raise HTTPException(409, f"模板套已存在：{suite_name}")
    suite_dir.mkdir(parents=True, exist_ok=True)
    _audit_mod.audit(conn, user["id"], "create_template_suite", target=suite_name)
    return {"ok": True, "suite": suite_name}


@router.post("/api/template-suites/{suite}/templates")
def api_upload_template(
    suite: str,
    file: UploadFile = File(...),
    user=Depends(require_admin),
    conn=Depends(db),
):
    suite_name = _validate_suite(suite)
    lib = _lib_dir()
    suite_dir = lib / suite_name
    if not suite_dir.is_dir():
        raise HTTPException(404, f"模板套不存在：{suite_name}")
    filename = Path(str(file.filename or "")).name.strip()
    if not filename or filename in (".", "..") or "/" in filename or "\\" in filename:
        raise HTTPException(400, "文件名非法")
    if Path(filename).suffix.lower() not in (".docx", ".xlsx"):
        raise HTTPException(400, "仅支持 .docx 或 .xlsx 模板文件")
    content = file.file.read(_ARCHIVE_MAX_BYTES + 1)
    if len(content) > _ARCHIVE_MAX_BYTES:
        raise HTTPException(413, f"模板文件过大，超过上限 {_ARCHIVE_MAX_BYTES // (1024 * 1024)}MB")
    if not content:
        raise HTTPException(400, "上传文件为空")
    dest = suite_dir / filename
    from engine.common import atomic_write_bytes
    atomic_write_bytes(dest, content)
    _audit_mod.audit(conn, user["id"], "upload_template", target=f"{suite_name}/{filename}")
    return {"ok": True, **_template_entry(dest, suite_name, lib)}


@router.post("/api/templates/inspect")
def api_templates_inspect(file: UploadFile = File(...), _user=Depends(current_user)):
    raw_name = Path(file.filename or "template.docx").name or "template.docx"
    if Path(raw_name).suffix.lower() not in (".docx", ".xlsx", ".doc", ".xls"):
        raise HTTPException(400, f"仅支持 .docx / .xlsx / .doc / .xls 模板：{raw_name}")
    tmpdir = Path(tempfile.mkdtemp(prefix="tpl-inspect-"))
    tmp_path = tmpdir / raw_name
    try:
        total = 0
        with tmp_path.open("wb") as out:
            while True:
                chunk = file.file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > _ARCHIVE_MAX_BYTES:
                    raise HTTPException(413, f"模板文件超过上限（{_ARCHIVE_MAX_BYTES // (1024 * 1024)} MB）")
                out.write(chunk)
        return _fill.inspect_template(tmp_path)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


@router.get("/api/template-suites/{suite}/schema")
def api_template_suite_schema(suite: str, _user=Depends(current_user)):
    sname = _validate_suite(suite)
    lib = _lib_dir()
    sdir = lib / sname
    if not sdir.is_dir():
        raise HTTPException(404, f"模板套不存在：{sname}")
    cfg = _suites.load_suite(sname, library_dir=lib)
    errors = _suites.validate_suite_config(cfg) if cfg else []
    tpls = []
    for p in sorted(sdir.iterdir(), key=lambda x: x.name):
        if p.is_file() and p.suffix.lower() in (".docx", ".xlsx") and not p.name.startswith("."):
            try:
                phs = sorted(_fill.scan_placeholders(p))
            except Exception:
                phs = []
            tpls.append({"name": p.stem.strip(), "file": p.name, "kind": p.suffix.lower().lstrip("."), "placeholders": phs})
    return {"suite": sname, "config": cfg, "validation_errors": errors, "templates": tpls}


@router.get("/api/admin/llm-metrics")
def api_admin_llm_metrics(days: int = 30, _admin=Depends(require_admin)):
    return _llm_metrics.summarize_llm_metrics(days=days)
