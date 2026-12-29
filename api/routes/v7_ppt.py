"""v7 PPT 预览、同步生成与异步任务路由（独立可开关模块）。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict

from api.deps import current_user, db
from engine.feature_flags import is_ppt_enabled
from .v7_common import require_v7_project, v7_blobs_root

router = APIRouter(prefix="/api/v7", tags=["v7-ppt"])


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
    deck_spec: dict[str, Any] | None = None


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
    require_v7_project(conn, user, project_id)
    from engine.v7 import ppt_builder
    mat = ppt_builder.collect_project_ppt_materials(
        conn,
        project_id,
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
    require_v7_project(conn, user, project_id)
    from engine.v7 import ppt_builder
    try:
        return ppt_builder.plan_project_ppt(
            conn,
            project_id,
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


@router.post("/projects/{project_id}/ppt/generate")
def api_v7_ppt_generate(
    project_id: str,
    body: _PptRequestBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """按时间范围 + 已开展硬校验生成原生可编辑 .pptx 汇报文件并直接下载。"""
    if not is_ppt_enabled():
        raise HTTPException(503, "PPT 模块已关闭")
    from urllib.parse import quote
    from fastapi.responses import Response
    from engine.v7 import ppt_builder

    require_v7_project(conn, user, project_id)
    try:
        data, filename, meta = ppt_builder.generate_project_ppt_bytes(
            conn,
            project_id,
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
            blobs_root=v7_blobs_root(),
            use_llm=body.use_llm,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None

    encoded = quote(filename)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={
            "Content-Disposition": f"attachment; filename=\"report.pptx\"; filename*=UTF-8''{encoded}",
            "X-PPT-Included": str(meta["included_count"]),
            "X-PPT-Skipped": str(meta["skipped_count"]),
            "X-PPT-Slides": str(meta["slide_count"]),
        },
    )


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

    require_v7_project(conn, user, project_id)
    meta = ppt_jobs.submit_ppt_job(
        dsn=SETTINGS.db_dsn,
        project_id=project_id,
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


@router.get("/ppt/jobs/{job_id}/download")
def api_v7_ppt_job_download(
    job_id: str,
    user=Depends(current_user),
    conn=Depends(db),
):
    """下载已完成的异步 PPT 文件（含项目级权限校验）。"""
    if not is_ppt_enabled():
        raise HTTPException(503, "PPT 模块已关闭")
    from urllib.parse import quote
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
    encoded = quote(fname)
    return FileResponse(
        path=str(fpath),
        media_type="application/vnd.openxmlformats-officedocument.presentationml.presentation",
        headers={
            "Content-Disposition": f"attachment; filename=\"report.pptx\"; filename*=UTF-8''{encoded}",
        },
    )
