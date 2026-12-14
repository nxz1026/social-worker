#!/usr/bin/env python3
"""社工文档服务 API（FastAPI）。

认证：session token（PG sessions 表，Header: x-token）
权限：role(admin/editor/viewer) + user_projects 项目隔离
审计：写操作落 audit_log
归档：调 scripts/archive.py
检索：调 scripts/cognee.py search
"""
from __future__ import annotations

import contextlib
import logging
import sys
from pathlib import Path

import psycopg
import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

# 让脚本模式（python3 api/app.py）与包模式（import api.app）都能定位到
# 同目录的 apikey/settings，以及仓库根的 engine/scripts 包。
_API_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _API_DIR.parent
for _p in (str(_REPO_ROOT), str(_API_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import keysafe as _keysafe  # noqa: E402
# 必须用包名 api.settings 而非裸名 settings：api/ 在 sys.path 里，
# 裸名与 api.settings 会被 Python 当成**两个不同模块**各执行一次，
# 产出两个 SETTINGS 单例（实测 is 判断为 False、dataclass 类型也不同）。
# 改一份不影响另一份，是隐性故障源。
from api.settings import SETTINGS  # noqa: E402

from api.deps import project_short  # noqa: E402
from api.errors import ApiError  # noqa: E402
from api.shared.audit import audit  # noqa: E402
# 台账 / 别名 / 流程辅助：统一由 api.shared.domain 提供。
# 必须放在顶部——下面的异常处理器和路由在模块导入期就要用到 ManifestCorrupt。
from api.shared.domain import (  # noqa: E402,F401
    ManifestCorrupt,
    _flow,
    _load_manifest,
    _manifest_file,
    _project_alias_maps,
    check_api_upload_name,
)
from api.state import (  # noqa: E402
    PG_DSN, REPO_ROOT, ROOT, SCRIPTS, _ALIAS_CACHE, _API_OCR_EXTS)

if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))
# engine 是仓库根下的包，不在 scripts 里
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
import name_parse as _np  # noqa: E402
from engine import activity as _activity  # noqa: E402
from engine import caption as _caption  # noqa: E402
from engine import projects as _projects  # noqa: E402
from engine import cognee_index as _cognee_index  # noqa: E402
from engine import fill as _fill  # noqa: E402
from engine import llm as _llm  # noqa: E402

app = FastAPI(title="社工文档服务", version="0.1")

log = logging.getLogger("socialwork.api")


@app.exception_handler(Exception)
async def _unhandled_exception_handler(request: Request, exc: Exception):
    """未捕获的线上 500 异常：打日志并通过飞书 Bot 及时推送告警。"""
    import traceback
    from fastapi.responses import JSONResponse
    from engine.alert import emit_alert

    tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-600:]
    log.exception("Unhandled 500 on %s %s", request.method, request.url.path)
    emit_alert(
        f"http500:{request.url.path}",
        f"接口发生未捕获 500 异常：{request.method} {request.url.path}",
        f"{type(exc).__name__}: {exc}\n{tb}",
        level="critical",
    )
    return JSONResponse(
        status_code=500,
        content={"error": {"code": "INTERNAL", "message": "服务内部错误"}},
    )
app.add_middleware(
    CORSMiddleware,
    allow_origins=SETTINGS.cors_origins,
    allow_methods=["*"],
    allow_headers=["*"],
)

# 已拆出的模块用 APIRouter 定义路由，在这里挂上。
# 顺序无关；路径与方法是路由装饰器里写的，与拆分前完全一致。
from api import admin as _admin_module  # noqa: E402
from api import auth as _auth_module  # noqa: E402
from api.routes import docs as _r_docs  # noqa: E402
from api.routes import activities as _r_activities  # noqa: E402
from api.routes import projects as _r_projects  # noqa: E402
from api.routes import materials as _r_materials  # noqa: E402

@app.get("/api/public/api-doc.md")
def api_docs_markdown():
    """公开 API 使用说明（Markdown 原文，免鉴权，供外部 Agent 直接读取）。"""
    from fastapi.responses import PlainTextResponse
    doc = ROOT / "docs" / "API-使用说明.md"
    if not doc.is_file():
        raise HTTPException(404, "API 文档不存在")
    return PlainTextResponse(doc.read_text(encoding="utf-8"),
                             media_type="text/markdown; charset=utf-8")


app.include_router(_auth_module.router)
app.include_router(_admin_module.router)
app.include_router(_r_docs.router)
app.include_router(_r_projects.router)
app.include_router(_r_activities.router)
app.include_router(_r_materials.router)
from api.routes import assets as _r_assets  # noqa: E402
from api.routes import agent as _r_agent
from api.routes import misc as _r_misc  # noqa: E402
from api.routes import kb as _r_kb  # noqa: E402
from api.routes import queue as _r_queue  # noqa: E402
from api.routes import wx as _r_wx  # noqa: E402
from api.routes import backup as _r_backup  # noqa: E402
from api.routes import ai_tone as _r_ai_tone  # noqa: E402
from api.routes import feishu_field as _r_feishu_field  # noqa: E402
# 测试直接按名字调端点函数（tests/test_api_web.py），这里保留同名入口。
from api.routes.projects import (api_check_project, api_create_project,  # noqa: E402,F401
                                 api_create_project_from_docx,
                                 api_delete_project,
                                 api_get_project, api_list_activities,
                                 api_list_projects, api_project_code,
                                 api_project_permissions_audit,
                                 api_update_project)

app.include_router(_r_assets.router)
app.include_router(_r_agent.router)
app.include_router(_r_misc.router)
app.include_router(_r_kb.router)
app.include_router(_r_queue.router)
app.include_router(_r_wx.router)
app.include_router(_r_backup.router)
app.include_router(_r_ai_tone.router)
app.include_router(_r_feishu_field.router)
# 测试的 autouse fixture 只 patch app.audit（7 个测试文件都这么做）。routes 里的
# 端点从 shared.audit 模块全局名取 audit，所以让 shared.audit.audit 与 app.audit
# 指向同一个对象：patch app.audit 后两处同时变成空操作，审计不会落库。
import api.shared.audit as _audit_mod  # noqa: E402
_REAL_AUDIT = _audit_mod.audit


def audit(*a, **k):
    """转发到真实审计函数；测试 patch app.audit 时这层也一起被替掉。"""
    return _REAL_AUDIT(*a, **k)


_audit_mod.audit = audit


def _ensure_api_key_secret_column() -> None:
    """补 api_keys.secret_enc 列（幂等）。

    新建数据库或旧库升级时自动加列，避免部署后第一次查看 Key 报 SQL 错误。
    失败不阻断服务启动：认证只依赖 key_hash，明文展示可稍后修。
    """
    try:
        with psycopg.connect(PG_DSN) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS secret_enc text")
            conn.commit()
    except Exception as exc:
        # 不阻断启动（认证只依赖 key_hash），但**必须留痕**：
        # 原来这里 `except Exception: pass` 零日志，线上缺列无人知（审计 C-07）。
        # 缺列的后果是「查看 API Key 明文」报 SQL 错误，属于要修但不必停服的问题。
        log.warning("启动迁移失败（api_keys.secret_enc 未补）：%s: %s",
                    type(exc).__name__, exc)


# 审计 P4：FastAPI 0.162 起 @app.on_event("startup") 已弃用（每次导入都打
# DeprecationWarning），改注册到 lifespan。直接往 router 的 lifespan 上下文里
# 挂回调，而不是重建 FastAPI 实例 —— 后面那些 @app.exception_handler / @app.get
# 的注册不受影响。
@contextlib.asynccontextmanager
async def _lifespan(_app):
    from api import db as _db
    from api.shared import sw_tasks as _sw_tasks

    _ensure_api_key_secret_column()
    try:
        _db.run_migrations(PG_DSN)
    except Exception as exc:
        log.warning("启动编号 SQL 迁移失败：%s: %s", type(exc).__name__, exc)
    try:
        _sw_tasks.recover_orphaned_tasks()
    except Exception as exc:
        log.warning("启动回收孤儿异步任务失败：%s: %s", type(exc).__name__, exc)
    try:
        yield
    finally:
        _db.close_pools()


from engine import grounding as _grounding
from api.routes.misc import search_datasets as _search_datasets
_grounding.register_kb_searcher(_search_datasets)

app.router.lifespan_context = _lifespan


# ---------- 统一错误 ----------
@app.exception_handler(ApiError)
async def api_error_handler(request: Request, exc: ApiError):
    body: dict = {"error": {"code": exc.code, "message": exc.message,
                            "hint": exc.hint}}
    headers: dict[str, str] = {}
    if exc.retry_after is not None:
        body["retry_after"] = exc.retry_after
        headers["Retry-After"] = str(exc.retry_after)
    if request.url.path.startswith("/api/sw/"):
        return JSONResponse(status_code=exc.status_code, content=body,
                            headers=headers)
    # 非 v1 端点：沿用 FastAPI 默认形状，避免破坏现有 Web 前端；
    # 限速时额外带上 error/retry_after，前端与 Agent 都能识别。
    content: dict = {"detail": exc.message}
    if exc.retry_after is not None:
        content["error"] = body["error"]
        content["retry_after"] = exc.retry_after
    return JSONResponse(status_code=exc.status_code, content=content,
                        headers=headers)


# /api/sw/* 里由 FastAPI 抛出的普通 HTTPException（多为认证失败）也统一成错误码；
# 其它路径继续走 FastAPI 默认 {"detail": ...}，Web 界面行为不变。
_SW_STATUS_CODE = {
    400: "VALIDATION", 401: "UNAUTHORIZED", 403: "FORBIDDEN",
    404: "NOT_FOUND", 409: "CONFLICT", 413: "PAYLOAD_TOO_LARGE",
    500: "INTERNAL", 502: "UPSTREAM_FAILED", 504: "TIMEOUT",
}


@app.exception_handler(HTTPException)
async def http_error_handler(request: Request, exc: HTTPException):
    if request.url.path.startswith("/api/sw/"):
        return JSONResponse(status_code=exc.status_code, content={
            "error": {
                "code": _SW_STATUS_CODE.get(exc.status_code, "ERROR"),
                "message": str(exc.detail),
                "hint": "",
            }})
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.exception_handler(ManifestCorrupt)
async def manifest_corrupt_handler(request: Request, exc: ManifestCorrupt):
    """台账损坏：返回 503 结构化错误，不泄露未捕获 500。"""
    if request.url.path.startswith("/api/sw/"):
        return JSONResponse(status_code=503, content={
            "error": {
                "code": "MANIFEST_CORRUPT",
                "message": f"台账文件损坏，请先核查并恢复 state/manifest.yaml：{exc}",
                "hint": "检查最近备份或运行 scripts/reconcile.py",
            }})
    return JSONResponse(status_code=503,
                        content={"detail": f"台账文件损坏：{exc}"})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """参数校验失败：/api/sw/* 也给出 VALIDATION 错误码。"""
    if request.url.path.startswith("/api/sw/"):
        errors = exc.errors()
        message = "；".join(
            f"{'.'.join(str(x) for x in item.get('loc') or [])}: {item.get('msg')}"
            for item in errors) or "参数校验失败"
        return JSONResponse(status_code=422, content={
            "error": {"code": "VALIDATION", "message": message, "hint": ""}})
    return JSONResponse(status_code=422,
                        content={"detail": jsonable_encoder(exc.errors())})


# ---------- 项目别名 ----------
from api.shared.domain import _cached_project_aliases, _legacy_project_name  # noqa: E402,F401

def _legacy_project_name(value: str) -> str:
    """把历史台账 / 归档回执里的 huimin、huadu 归一到中文项目名。

    只用于读旧数据：user_projects 授权键本身只存项目名或 short，
    不再经过这里的别名兜底。
    """
    raw = str(value or "").strip()
    if not raw:
        return ""
    # 已经是项目名 / short：直接归一
    try:
        for item in _projects.list_projects():
            name = str(item.get("name") or "")
            if raw in (name, project_short(item)):
                return name
    except Exception as exc:
        log.debug("按项目列表归一旧项目名失败 (%s): %s", raw, exc)
    # 旧别名：config/project_aliases.yaml 里 huimin → 惠民、huadu → 花都
    group = _cached_project_aliases().get(raw) or []
    if group:
        try:
            for item in _projects.list_projects():
                name = str(item.get("name") or "")
                short = project_short(item)
                if any(word in name or word in short for word in group):
                    return name
        except Exception as exc:
            log.debug("按旧别名匹配项目名失败 (%s): %s", raw, exc)
    return raw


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
    """补齐 OpenAPI 3.x components.securitySchemes 与全量 operation.security 标注。"""
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi

    schema = get_openapi(
        title=app.title,
        version=app.version,
        routes=app.routes,
    )
    comps = schema.setdefault("components", {})
    comps["securitySchemes"] = {
        "BearerAuth": {
            "type": "http",
            "scheme": "bearer",
            "bearerFormat": "sk-sw-*",
            "description": "社工工作台 API Key（Authorization: Bearer sk-sw-...）",
        },
        "ApiKeyHeader": {
            "type": "apiKey",
            "in": "header",
            "name": "x-api-key",
            "description": "社工工作台或公共知识库 API Key（x-api-key 头）",
        },
        "WebSessionToken": {
            "type": "apiKey",
            "in": "header",
            "name": "x-token",
            "description": "Web 登录会话令牌（x-token 头；/api/admin/* 与飞书绑定仅允许此方式）",
        },
        "FeishuCallbackToken": {
            "type": "apiKey",
            "in": "header",
            "name": "X-Feishu-Verification-Token",
            "description": "飞书事件/卡片回调校验令牌（实际位于请求体 token / header.token）",
        },
    }

    paths = schema.get("paths") or {}
    for route in _iter_api_routes(app.routes):
        path_item = paths.get(route.path)
        if not isinstance(path_item, dict):
            continue
        dep_names = _collect_dep_names(getattr(route, "dependant", None))
        if route.path in ("/api/feishu/events", "/api/feishu/card"):
            sec = [{"FeishuCallbackToken": []}]
        elif (
            "require_web_session" in dep_names
            or "require_admin" in dep_names
            or route.path.startswith("/api/admin/")
        ):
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
