"""Agent 接口 /api/sw/*：能力自述、项目活动查询、一步生成、批量、检索、照片、项目资料。"""
from __future__ import annotations

import logging
import os
import subprocess
import time
from pathlib import Path

from fastapi import (APIRouter, Depends, File, Form, HTTPException, Request,
                     UploadFile)

logger = logging.getLogger(__name__)

_STARTED_AT = time.time()


def _detect_git_sha() -> str:
    env = (os.environ.get("SOCIALWORK_GIT_SHA") or "").strip()
    if env:
        return env
    repo_root = Path(__file__).resolve().parents[2]
    sha_file = repo_root / ".git-sha"
    if sha_file.is_file():
        val = sha_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=2,
            cwd=str(repo_root),
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


_GIT_SHA = _detect_git_sha()

from api.deps import (can_write, current_user, db, ensure_write,
                      require_delete)
from api.errors import ApiError
from api.shared.agent_ops import (SW_VERSION, _atomic_write,
                                  _sw_activity_dir, _sw_decode_upload,
                                  _sw_project_meta, _sw_run_impl,
                                  delete_activity_file, execute_batch,
                                  list_activity_trash, unified_search,
                                  upload_project_file)
from api.shared.domain import project_allowed
from api.shared.photos import (_archive_collect, _match_activity_dir,
                               precheck_photos, upload_photos,
                               upload_photos_archive)
from api.state import (_ARCHIVE_MAX_BYTES, _ARCHIVE_MAX_UNCOMPRESSED,
                       _PHOTO_MAX_PIXELS, _PHOTO_MAX_TOTAL_BYTES)
from engine import projects as _projects
from engine import llm as _llm

__all__ = [
    "router",
    "SW_VERSION",
    "_ARCHIVE_MAX_BYTES",
    "_ARCHIVE_MAX_UNCOMPRESSED",
    "_PHOTO_MAX_PIXELS",
    "_PHOTO_MAX_TOTAL_BYTES",
    "_archive_collect",
    "_atomic_write",
    "_match_activity_dir",
    "_sw_decode_upload",
]

router = APIRouter()


@router.get("/api/sw/capabilities")
def api_sw_capabilities():
    """能力自描述。不需要认证：Agent 先探能力，再拿 Key 干活。"""
    # 文风清单随 config/llm_style.yaml 走，让调用方不必读配置文件就知道能传什么
    try:
        style_config = _llm.load_style_config()
        styles = sorted(style_config.get("styles") or {})
        default_style = str(style_config.get("default") or "")
    except Exception:  # 文风配置坏了不该拖垮能力探测，只告警
        logger.warning("读文风配置失败，capabilities 里的 styles 留空", exc_info=True)
        styles, default_style = [], ""
    return {
        "version": SW_VERSION,
        "git_sha": _GIT_SHA,
        "started_at": _STARTED_AT,
        "auth": {
            "header": "Authorization: Bearer sk-sw-xxx",
            "alt": "x-api-key: sk-sw-xxx",
            "issue": "POST /api/sw/keys (需 admin)",
        },
        "permissions": {
            "model": "项目级 readonly/write，admin 全权",
            "list_projects": "GET /api/sw/projects",
        },
        "llm": {
            "tasks": sorted(_llm.TASKS),
            "styles": styles,
            "default_style": default_style,
        },
        "endpoints": [
            {"method": "GET", "path": "/api/sw/projects", "desc": "列项目", "params": {}},
            {"method": "GET", "path": "/api/sw/projects/{p}/activities",
             "desc": "列活动", "params": {"p": "项目名"}},
            {"method": "GET", "path": "/api/sw/projects/{p}/activities/{a}",
             "desc": "活动详情", "params": {}},
            {"method": "POST", "path": "/api/sw/run", "desc": "一步生成文件",
             "params": {"project": "项目名", "activity": "活动目录名",
                        "template": "模板名（与 task 二选一）",
                        "task": "LLM 任务（与 template 二选一）",
                        "style": "文风", "data": "覆盖字段",
                        "output": "输出文件名", "dry_run": "只预演"}},
            {"method": "POST", "path": "/api/sw/batch", "desc": "批量操作",
             "params": {"action": "check|generate|readme|backfill_code|tidy|upload", "project": "可选",
                        "activities": "可选", "params": "动作参数"}},
            {"method": "GET", "path": "/api/sw/tasks/{id}",
             "desc": "查询异步任务状态（pending/running/done/failed）",
             "params": {}},
            {"method": "GET", "path": "/api/sw/search", "desc": "检索",
             "params": {"q": "关键词", "project": "可选", "limit": "默认 10"}},
            {"method": "GET", "path": "/api/sw/me", "desc": "当前身份与权限",
             "params": {}},
            {"method": "GET", "path": "/api/sw/keys", "desc": "列 API Key", "params": {}},
        ],
        "errors": {
            "PROJECT_NOT_FOUND": "项目不存在",
            "ACTIVITY_NOT_FOUND": "活动目录不存在",
            "FORBIDDEN": "无该项目权限",
            "READONLY": "该项目只读",
            "CODE_MISSING": "项目编号未配置（调 PATCH /api/projects/{p}/activities/{a}/code 补编号）",
            "TEMPLATE_NOT_FOUND": "模板不存在",
            "VALIDATION": "参数校验失败",
            "LLM_FAILED": "LLM 生成失败",
        },
    }


@router.get("/api/sw/projects")
def api_sw_projects(user=Depends(current_user)):
    """列当前 Key / 账号可见的项目，并标出 access。"""
    items = []
    for item in _projects.list_projects():
        if not project_allowed(user, item):
            continue
        access = "write" if can_write(user, item["name"]) else "readonly"
        items.append({**item, "access": access})
    return {"total": len(items), "items": items}


@router.get("/api/sw/projects/{p}/activities")
def api_sw_activities(p: str, user=Depends(current_user)):
    """列活动（直接复用 Web 端点的数据结构）。"""
    from api.routes.projects import api_list_activities

    try:
        return api_list_activities(p, user)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise ApiError(404, "PROJECT_NOT_FOUND", str(exc.detail))
        if exc.status_code == 403:
            raise ApiError(403, "FORBIDDEN", str(exc.detail))
        raise ApiError(400, "VALIDATION", str(exc.detail))


@router.get("/api/sw/projects/{p}/activities/{a}")
def api_sw_activity_detail(p: str, a: str, user=Depends(current_user)):
    """活动详情（直接复用 Web 端点的数据结构）。"""
    from api.routes.activities import api_activity_detail

    try:
        return api_activity_detail(p, a, user)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise ApiError(404, "ACTIVITY_NOT_FOUND", str(exc.detail))
        if exc.status_code == 403:
            raise ApiError(403, "FORBIDDEN", str(exc.detail))
        raise ApiError(400, "VALIDATION", str(exc.detail))


@router.post("/api/sw/run")
def api_sw_run(body: dict, request: Request, conn=Depends(db),
               user=Depends(current_user)):
    """一步生成：template 走模板填充，task 走 LLM 生成后填充。支持 async=true 后台执行。"""
    if body.get("async"):
        from fastapi.responses import JSONResponse
        from api.shared.sw_tasks import submit_task

        client_ip = request.client.host if (request and request.client) else ""
        payload = dict(body)

        def _bg_run():
            bg_conn = None
            try:
                from api.deps import PG_DSN
                import psycopg
                if PG_DSN and not PG_DSN.startswith("sqlite"):
                    bg_conn = psycopg.connect(PG_DSN)
            except Exception:
                bg_conn = None
            try:
                return _sw_run_impl(payload, None, bg_conn, user, client_ip=client_ip)
            finally:
                if bg_conn is not None:
                    bg_conn.close()

        task_id = submit_task(_bg_run, owner_user_id=user.get("id"))
        return JSONResponse(status_code=202,
                            content={"task_id": task_id, "status": "pending"})
    try:
        return _sw_run_impl(body, request, conn, user)
    except ApiError:
        raise
    except HTTPException as exc:
        # 兜底：引擎里仍有用 HTTPException 抛出的参数错误，统一成机器可读格式
        code = "VALIDATION" if exc.status_code < 500 else "INTERNAL"
        raise ApiError(exc.status_code, code, str(exc.detail))


@router.post("/api/sw/batch")
def api_sw_batch(body: dict, request: Request, conn=Depends(db),
                 user=Depends(current_user)):
    """批量核对 / 生成 / README / 补编号 / 自动整理 / 上传。每项独立执行，单项失败不影响其余项。"""
    action = str(body.get("action") or "").strip()
    allowed = ("check", "generate", "readme", "backfill_code", "tidy", "upload")
    if action not in allowed:
        raise ApiError(400, "VALIDATION", f"action 必须是 {' / '.join(allowed)}")
    params = body.get("params") or {}
    if not isinstance(params, dict):
        raise ApiError(400, "VALIDATION", "params 必须是对象")
    picked = body.get("activities") or []
    if picked and not isinstance(picked, list):
        raise ApiError(400, "VALIDATION", "activities 必须是数组")

    return execute_batch(action, params, picked, body, request, conn, user)


@router.get("/api/sw/tasks/{task_id}")
def api_sw_task(task_id: str, user=Depends(current_user)):
    """查询异步任务状态（仅 admin 或任务发起人可见）。"""
    from api.shared.sw_tasks import get_task

    task = get_task(task_id)
    if task is None:
        raise ApiError(404, "TASK_NOT_FOUND", f"任务不存在：{task_id}")
    owner_id = task.get("owner_user_id")
    if user.get("role") != "admin" and owner_id is not None and owner_id != user.get("id"):
        raise ApiError(403, "FORBIDDEN", "无权查看该任务")
    return task


@router.get("/api/sw/search")
def api_sw_search(q: str, project: str = "", limit: int = 10,
                  user=Depends(current_user)):
    """统一检索：文档台账 + Cognee 图谱。"""
    query = str(q or "").strip()
    if not query:
        raise ApiError(400, "VALIDATION", "q 不能为空")
    limit = max(1, min(int(limit or 10), 50))
    return unified_search(query, project, limit, user)


@router.post("/api/sw/project-files/upload")
def api_sw_project_file_upload(
    project: str = Form(...),
    file: UploadFile = File(...),
    user=Depends(current_user),
    conn=Depends(db),
):
    """上传项目级文件（不属于任何活动的资料）。"""
    return upload_project_file(project, file, user, conn)


@router.post("/api/sw/photos/precheck")
def api_sw_photos_precheck(body: dict, user=Depends(current_user)):
    """body: {project, activity, hashes: [sha256...]}

    只比对不落盘。返回 {new: int, duplicated: [hash...], duplicate_batch: str|None}
    """
    data = body if isinstance(body, dict) else {}
    project = str(data.get("project") or "").strip()
    activity = str(data.get("activity") or "").strip()
    if not project or not activity:
        raise ApiError(400, "VALIDATION", "project 与 activity 都必填")
    act_dir, _meta = _sw_activity_dir(project, activity, user, write=False)

    hashes = data.get("hashes") or []
    if not isinstance(hashes, list):
        raise ApiError(400, "VALIDATION", "hashes 必须是字符串数组")
    return precheck_photos(
        act_dir,
        [str(h) for h in hashes],
        shot_date=str(data.get("shot_date") or "").strip(),
        scene=str(data.get("scene") or ""),
    )


@router.post("/api/sw/photos/upload")
def api_sw_photos_upload(
        project: str = Form(...), activity: str = Form(...),
        shot_date: str = Form(""), scene: str = Form(""), note: str = Form(""),
        allow_duplicate: bool = Form(False), compress: bool = Form(True),
        files: list[UploadFile] = File(...),
        user=Depends(current_user), conn=Depends(db)):
    """多文件批量上传。张数与单张体积见 api/state.py 的 _PHOTO_MAX_*；返回协议 §3.1 的结构。"""
    act_dir, meta = _sw_activity_dir(project, activity, user, write=True)
    return upload_photos(
        act_dir, meta, activity, files, shot_date, scene, note,
        allow_duplicate, compress, user, conn,
    )


@router.post("/api/sw/photos/upload-archive")
def api_sw_photos_upload_archive(
        project: str = Form(...), archive: UploadFile = File(...),
        shot_date: str = Form(""), allow_duplicate: bool = Form(False),
        user=Depends(current_user), conn=Depends(db)):
    """zip 上传。一级目录名 = 活动目录名（允许前缀匹配，如 '11' 匹配 '11-共治行动-第一期'）。"""
    meta = _sw_project_meta(project)
    ensure_write(user, meta["name"])
    return upload_photos_archive(meta, archive, shot_date, allow_duplicate, user, conn)


@router.delete("/api/sw/projects/{p}/activities/{a}/files")
def api_sw_delete_activity_file(p: str, a: str, body: dict,
                                request: Request,
                                user=Depends(require_delete),
                                conn=Depends(db)):
    """删除活动内单个文件（软删除到 .trash/，可恢复）。"""
    if str(body.get("confirm") or "") != "DELETE":
        raise ApiError(400, "CONFIRM_REQUIRED",
                       "删除需要显式确认：请求体带 confirm=\"DELETE\"",
                       "这是防误删；确认可恢复后再发")
    rel_in = str(body.get("path") or "").strip()
    if not rel_in:
        raise ApiError(400, "VALIDATION", "缺 path")
    return delete_activity_file(p, a, rel_in, request, user, conn)


@router.get("/api/sw/projects/{p}/activities/{a}/trash")
def api_sw_list_trash(p: str, a: str, user=Depends(current_user)):
    """列出活动回收站内容（删除后想找回时用）。"""
    return list_activity_trash(p, a, user)
