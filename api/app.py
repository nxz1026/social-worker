#!/usr/bin/env python3
"""社工文档服务 API（FastAPI，纯 v7 架构）。

认证：session token（Header: x-token）与 API Key（Bearer / x-api-key）
权限：role(admin/editor/viewer) + user_projects 项目隔离
审计：写操作落 audit_log
"""
from __future__ import annotations

import contextlib
import logging
import sys
from pathlib import Path

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse

_API_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _API_DIR.parent
for _p in (str(_REPO_ROOT), str(_API_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from api.settings import SETTINGS  # noqa: E402
from api import admin as _admin_module  # noqa: E402
from api import auth as _auth_module  # noqa: E402
from api import keysafe as _keysafe  # noqa: E402,F401
from api.errors import ApiError  # noqa: E402
from api.shared import audit as _audit_mod  # noqa: E402
from api.state import PG_DSN, ROOT  # noqa: E402
from api.routes import ai_tone as _r_ai_tone  # noqa: E402
from api.routes import client_ops as _r_client_ops  # noqa: E402
from api.routes import copilot as _r_copilot  # noqa: E402
from api.routes import kb as _r_kb  # noqa: E402
from api.routes import people as _r_people  # noqa: E402
from api.routes import templates as _r_templates  # noqa: E402
from api.routes import v7_assets as _r_v7_assets  # noqa: E402
from api.routes import v7_calendar as _r_v7_calendar  # noqa: E402
from api.routes import v7_inbox_and_packs as _r_v7_inbox  # noqa: E402
from api.routes import v7_ppt as _r_v7_ppt  # noqa: E402
from api.routes import v7_projects as _r_v7_projects  # noqa: E402
from api.routes import v7_satisfaction as _r_v7_satisfaction  # noqa: E402
from api.routes import v7_units as _r_v7_units  # noqa: E402

app = FastAPI(title="社工文档服务", version="7.0")
log = logging.getLogger("socialwork.api")


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    import traceback
    from engine.alert import emit_alert

    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-600:]
    log.exception("Unhandled 500 on %s %s", request.method, request.url.path)
    emit_alert(
        f"http500:{request.url.path}",
        f"接口发生未捕获 500 异常：{request.method} {request.url.path}",
        f"{type(exc).__name__}: {exc}\n{tb}",
        level="critical",
    )
    return JSONResponse(status_code=500, content={"error": {"code": "INTERNAL", "message": "服务内部错误"}})


app.add_middleware(
    CORSMiddleware,
    allow_origins=SETTINGS.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/features")
def api_features():
    """公开只读：返回独立模块开关状态。"""
    from engine.feature_flags import get_feature_flags

    return get_feature_flags()


@app.get(
    "/api/public/api-doc.md",
    response_class=PlainTextResponse,
    responses={200: {"content": {"text/markdown": {"schema": {"type": "string"}}}}},
)
def api_docs_markdown():
    doc = ROOT / "docs" / "API-使用说明.md"
    if not doc.is_file():
        raise HTTPException(404, "API 文档不存在")
    return PlainTextResponse(doc.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8")


@app.get(
    "/api/public/skill.md",
    response_class=PlainTextResponse,
    responses={200: {"content": {"text/markdown": {"schema": {"type": "string"}}}}},
)
@app.get(
    "/api/sw/skill",
    response_class=PlainTextResponse,
    responses={200: {"content": {"text/markdown": {"schema": {"type": "string"}}}}},
)
def api_skill_markdown():
    doc = ROOT / "docs" / "SKILL.md"
    if not doc.is_file():
        raise HTTPException(404, "Skill 文档不存在")
    return PlainTextResponse(doc.read_text(encoding="utf-8"), media_type="text/markdown; charset=utf-8")


for _router in (
    _auth_module.router,
    _admin_module.router,
    _r_v7_projects.router,
    _r_v7_units.router,
    _r_v7_satisfaction.router,
    _r_v7_inbox.router,
    _r_v7_ppt.router,
    _r_v7_calendar.router,
    _r_v7_assets.router,
    _r_v7_assets.sw_router,
    _r_templates.router,
    _r_copilot.router,
    _r_ai_tone.router,
    _r_kb.router,
    _r_people.router,
    _r_client_ops.router,
):
    app.include_router(_router)

_REAL_AUDIT = _audit_mod.audit


def audit(*a, **k):
    """转发到真实审计函数；测试 patch app.audit 时两处同步生效。"""
    return _REAL_AUDIT(*a, **k)


_audit_mod.audit = audit


def _ensure_api_key_secret_column() -> None:
    try:
        from api import db as _db
        with _db.get_conn(PG_DSN) as conn:
            with conn.cursor() as cur:
                cur.execute("ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS secret_enc text")
            conn.commit()
    except Exception as exc:
        log.warning("启动迁移失败（api_keys.secret_enc 未补）：%s: %s", type(exc).__name__, exc)


@contextlib.asynccontextmanager
async def _lifespan(_app):
    from api import db as _db

    _ensure_api_key_secret_column()
    try:
        _db.run_migrations(PG_DSN)
    except Exception as exc:
        log.warning("启动 SQL 迁移失败：%s: %s", type(exc).__name__, exc)
    try:
        yield
    finally:
        _db.close_pools()


app.router.lifespan_context = _lifespan

_SW_STATUS_CODE = {
    400: "VALIDATION", 401: "UNAUTHORIZED", 403: "FORBIDDEN",
    404: "NOT_FOUND", 409: "CONFLICT", 413: "PAYLOAD_TOO_LARGE",
    500: "INTERNAL", 502: "UPSTREAM_FAILED", 504: "TIMEOUT",
}


@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    body: dict = {"error": {"code": exc.code, "message": exc.message, "hint": exc.hint}}
    headers: dict[str, str] = {}
    if exc.retry_after is not None:
        body["retry_after"] = exc.retry_after
        headers["Retry-After"] = str(exc.retry_after)
    if request.url.path.startswith("/api/sw/"):
        return JSONResponse(status_code=exc.status_code, content=body, headers=headers)
    content: dict = {"detail": exc.message}
    if exc.retry_after is not None:
        content["error"] = body["error"]
        content["retry_after"] = exc.retry_after
    return JSONResponse(status_code=exc.status_code, content=content, headers=headers)


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/sw/"):
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": _SW_STATUS_CODE.get(exc.status_code, "ERROR"), "message": str(exc.detail), "hint": ""}},
        )
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    if request.url.path.startswith("/api/sw/"):
        errors = exc.errors()
        message = "；".join(
            f"{'.'.join(str(x) for x in item.get('loc') or [])}: {item.get('msg')}" for item in errors
        ) or "参数校验失败"
        return JSONResponse(status_code=422, content={"error": {"code": "VALIDATION", "message": message, "hint": ""}})
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})


def _collect_dep_names(dep) -> set[str]:
    names: set[str] = set()
    if dep is None:
        return names
    call = getattr(dep, "call", None)
    if call is not None:
        names.add(getattr(call, "__name__", ""))
    for sub in getattr(dep, "dependencies", None) or ():
        names |= _collect_dep_names(sub)
    return names


def _iter_api_routes(routes):
    from fastapi.routing import APIRoute

    for r in routes or ():
        if isinstance(r, APIRoute):
            yield r
        orig = getattr(r, "original_router", None)
        if orig is not None:
            yield from _iter_api_routes(getattr(orig, "routes", None))
        sub = getattr(r, "routes", None)
        if sub:
            yield from _iter_api_routes(sub)


def _custom_openapi():
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi

    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    comps = schema.setdefault("components", {})
    comps["securitySchemes"] = {
        "BearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "sk-sw-*"},
        "ApiKeyHeader": {"type": "apiKey", "in": "header", "name": "x-api-key"},
        "WebSessionToken": {"type": "apiKey", "in": "header", "name": "x-token"},
    }
    paths = schema.get("paths") or {}
    for route in _iter_api_routes(app.routes):
        path_item = paths.get(route.path)
        if not isinstance(path_item, dict):
            continue
        dep_names = _collect_dep_names(getattr(route, "dependant", None))
        if "require_web_session" in dep_names or "require_admin" in dep_names or route.path.startswith("/api/admin/"):
            sec = [{"WebSessionToken": []}]
        elif dep_names & {"current_user", "require_write", "require_delete"}:
            sec = [{"BearerAuth": []}, {"ApiKeyHeader": []}, {"WebSessionToken": []}]
        elif route.path.startswith("/api/kb/public/"):
            sec = [{"ApiKeyHeader": []}]
        else:
            sec = []
        for method in route.methods or ():
            op = path_item.get(method.lower())
            if isinstance(op, dict):
                op["security"] = sec
    app.openapi_schema = schema
    return schema


app.openapi = _custom_openapi

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host=SETTINGS.server["host"], port=int(SETTINGS.server["port"]))
