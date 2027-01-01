"""v7 PPT 预览、同步生成与异步任务路由（独立可开关模块）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, field_validator, model_validator
from .v7_schemas import validate_date_range, validate_iso_date_str

from api import state as api_state
from api.apikey import is_readonly_key
from api.deps import current_user, db
from engine.feature_flags import is_ppt_enabled
from engine.v7 import blob_store, repo
from .v7_common import (
    can_access_unit,
    can_global_write,
    content_disposition,
    require_v7_project,
    v7_blobs_root,
)

router = APIRouter(prefix="/api/v7", tags=["v7-ppt"])

_MAX_PPT_SLIDES = 60


def _validate_deck_spec_access(conn: Any, user: dict[str, Any], proj: dict[str, Any], deck_spec: dict[str, Any]) -> None:
    """校验 deck_spec 页数上限、docx_member 安全性及全部引用 Blob 归属当前项目与可访问单元。"""
    slides = deck_spec.get("slides")
    if slides is not None:
        if not isinstance(slides, list):
            raise HTTPException(400, "deck_spec.slides 必须是数组")
        if len(slides) > _MAX_PPT_SLIDES:
            raise HTTPException(400, f"PPT 页数超过上限（最多 {_MAX_PPT_SLIDES} 页）")

    pid = str(proj["id"])
    checked_paths: set[str] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, list):
            for el in node:
                _walk(el)
            return
        if not isinstance(node, dict):
            return
        member = node.get("docx_member")
        if member is not None:
            mstr = str(member).strip()
            if mstr and (mstr.startswith("/") or "\\" in mstr or ".." in mstr.split("/")):
                raise HTTPException(400, "deck_spec.docx_member 路径非法")
        rel = node.get("blob_rel_path")
        if rel is not None:
            rstr = str(rel).strip()
            if rstr and rstr not in checked_paths:
                checked_paths.add(rstr)
                if rstr.startswith("/") or "\\" in rstr or ".." in rstr.split("/"):
                    raise HTTPException(400, "deck_spec.blob_rel_path 路径非法")
                rows = blob_store._find_assets_by_rel_path(conn, rstr) if hasattr(blob_store, "_find_assets_by_rel_path") else None
                if rows is None:
                    from engine.v7 import db as _v7_db
                    rows = _v7_db.fetchall_dict(
                        conn,
                        "SELECT id, project_id, unit_id FROM v7_assets WHERE blob_rel_path = %s",
                        (rstr,),
                    )
                if not rows:
                    raise HTTPException(403, "deck_spec 引用了不存在或无权访问的资产")
                allowed_hit = False
                for r in rows:
                    if str(r.get("project_id") or "") != pid:
                        continue
                    uid = r.get("unit_id")
                    if uid:
                        u = repo.get_unit(conn, str(uid))
                        if u is None or not can_access_unit(conn, user, u, proj):
                            continue
                    allowed_hit = True
                    break
                if not allowed_hit:
                    raise HTTPException(403, "deck_spec 引用了非本项目或无权访问的资产")
        for v in node.values():
            if isinstance(v, (dict, list)):
                _walk(v)

    _walk(deck_spec)


def _require_ai_ppt_permission(user: dict[str, Any], body: _PptRequestBody) -> None:
    if (body.use_llm or body.ai_cover_image) and (is_readonly_key(user) or not can_global_write(user)):
        raise HTTPException(403, "仅具备写权限且非只读 Key 的账号可调用 AI 生成能力")


class _PptRequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    unit_ids: list[str] | None = None
    date_start: str | None = None
    date_end: str | None = None
    purpose: str = "evaluation"
    style: str = "务实"
    template_id: str = "huadu_classic"
    compact_max_10: bool = False
    hide_expense_detail: bool = False
    highlight_stories: bool = False
    include_pending_slide: bool = False
    custom_prompt: str = ""
    title: str = ""
    use_llm: bool = False
    ai_cover_image: bool = False
    deck_spec: dict[str, Any] | None = None

    @field_validator("date_start", "date_end", mode="after")
    @classmethod
    def _val_ppt_dates(cls, v: str | None) -> str | None:
        return validate_iso_date_str(v)

    @model_validator(mode="after")
    def _val_ppt_range(self) -> "_PptRequestBody":
        validate_date_range(self.date_start, self.date_end)
        return self


@router.post("/projects/{project_id}/ppt/preview")
def api_v7_ppt_preview(
    project_id: str,
    body: _PptRequestBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """预览 PPT 即将纳入的已开展活动数量与被自动跳过的未开展/范围外数量。"""
    if not is_ppt_enabled():
        raise HTTPException(503, "PPT 模块已关闭")
    proj = require_v7_project(conn, user, project_id)
    if body.deck_spec is not None:
        _validate_deck_spec_access(conn, user, proj, body.deck_spec)
    from engine.v7 import ppt_builder
    mat = ppt_builder.collect_project_ppt_materials(
        conn,
        proj["id"],
        unit_ids=body.unit_ids,
        date_start=body.date_start,
        date_end=body.date_end,
    )
    return {
        "included_count": mat["included_count"],
        "skipped_count": mat["skipped_count"],
        "included_titles": [u["title"] for u in mat["included"]],
        "stats": mat["stats"],
    }


@router.post("/projects/{project_id}/ppt/plan")
def api_v7_ppt_plan(
    project_id: str,
    body: _PptRequestBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """生成纯 JSON 可编辑 DeckSpec（可先改标题/要点，再 0-Token 渲染 .pptx）。"""
    if not is_ppt_enabled():
        raise HTTPException(503, "PPT 模块已关闭")
    proj = require_v7_project(conn, user, project_id)
    _require_ai_ppt_permission(user, body)
    if body.deck_spec is not None:
        _validate_deck_spec_access(conn, user, proj, body.deck_spec)
    from engine.v7 import ppt_builder
    try:
        return ppt_builder.plan_project_ppt(
            conn,
            proj["id"],
            unit_ids=body.unit_ids,
            date_start=body.date_start,
            date_end=body.date_end,
            purpose=body.purpose,
            style=body.style,
            template_id=body.template_id,
            compact_max_10=body.compact_max_10,
            hide_expense_detail=body.hide_expense_detail,
            highlight_stories=body.highlight_stories,
            include_pending_slide=body.include_pending_slide,
            custom_prompt=body.custom_prompt,
            title=body.title,
            use_llm=body.use_llm,
            blobs_root=v7_blobs_root(),
        )
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc)) from None


@router.post("/projects/{project_id}/ppt/jobs", status_code=202)
def api_v7_ppt_job_submit(
    project_id: str,
    body: _PptRequestBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """异步提交 PPT 生成任务，立即返回 job_id（刷新页面不中断）。"""
    if not is_ppt_enabled():
        raise HTTPException(503, "PPT 模块已关闭")
    from api.settings import SETTINGS
    from engine.v7 import ppt_jobs

    proj = require_v7_project(conn, user, project_id)
    _require_ai_ppt_permission(user, body)
    if isinstance(body.deck_spec, dict):
        _validate_deck_spec_access(conn, user, proj, body.deck_spec)
    dsn = str(api_state.PG_DSN or "").strip() or SETTINGS.db_dsn
    meta = ppt_jobs.submit_ppt_job(
        dsn=dsn,
        project_id=proj["id"],
        blobs_root=v7_blobs_root(),
        params=body.model_dump(),
    )
    return meta


@router.get("/ppt/jobs/{job_id}")
def api_v7_ppt_job_status(
    job_id: str,
    user=Depends(current_user),
    conn=Depends(db),
):
    """查询异步 PPT 任务状态（含项目级权限校验）。"""
    if not is_ppt_enabled():
        raise HTTPException(503, "PPT 模块已关闭")
    from engine.v7 import ppt_jobs

    meta = ppt_jobs.get_ppt_job(job_id)
    if meta is None:
        raise HTTPException(404, f"任务不存在：{job_id}")
    project_id = str(meta.get("project_id") or "")
    if not project_id:
        raise HTTPException(404, f"任务缺少项目归属：{job_id}")
    require_v7_project(conn, user, project_id)
    return meta


@router.get(
    "/ppt/jobs/{job_id}/download",
    response_class=FileResponse,
    responses={
        200: {
            "description": "已完成的汇报 PPTX 文件流",
            "content": {
                "application/vnd.openxmlformats-officedocument.presentationml.presentation": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
)
def api_v7_ppt_job_download(
    job_id: str,
    user=Depends(current_user),
    conn=Depends(db),
):
    """下载已完成的异步 PPT 文件（含项目级权限校验）。"""
    if not is_ppt_enabled():
        raise HTTPException(503, "PPT 模块已关闭")
    from fastapi.responses import FileResponse
    from engine.v7 import ppt_jobs

    meta = ppt_jobs.get_ppt_job(job_id)
    if meta is None:
        raise HTTPException(404, f"任务不存在：{job_id}")
    project_id = str(meta.get("project_id") or "")
    if not project_id:
        raise HTTPException(404, f"任务缺少项目归属：{job_id}")
    require_v7_project(conn, user, project_id)
    if meta.get("status") != "done":
        raise HTTPException(409, f"任务尚未完成：{meta.get('status')}")
    fpath = ppt_jobs.get_ppt_job_file(job_id)
    if fpath is None:
        raise HTTPException(404, "PPT 文件不存在或已被清理")
    fname = str(meta.get("filename") or "report.pptx")
    return FileResponse(
        path=str(fpath),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={
            "Content-Disposition": content_disposition(fname),
        },
    )
