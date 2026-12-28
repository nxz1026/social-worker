"""v7 统一收件箱、三脉冲生成包、WPS 精修回传冲突保护与红黄灯体检路由。"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from api import user_creds as _user_creds
from api.deps import current_user, db
from api.shared import audit as _audit_mod
from engine import llm_client as _llm_client
from engine.v7 import (
    audit_engine,
    blob_store,
    contact_sheet_matcher,
    db as _db,
    inbox_pipeline,
    pack_generator,
    repo,
    series_and_case,
)
from .v7_common import (
    invalidate_v7_dashboard_cache,
    read_upload_bounded,
    require_v7_project,
    require_v7_unit,
    v7_blobs_root,
)
from .v7_schemas import (
    DismissAuditBody,
    INBOX_OPENAPI_EXTRA,
    MatchPhotosBody,
    ResolveInboxBody,
    RollbackBody,
    RunPackBody,
)

log = logging.getLogger("social-work.v7.inbox_packs")
router = APIRouter(prefix="/api/v7", tags=["v7-inbox-packs"])


class _InboxJsonBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    raw_text: str = Field(..., min_length=1)
    auto_apply: bool = False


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


@router.post("/projects/{project_id}/ppt/preview")
def api_v7_ppt_preview(
    project_id: str,
    body: _PptRequestBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """预览 PPT 即将纳入的已开展活动数量与被自动跳过的未开展/范围外数量。"""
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


@router.post("/projects/{project_id}/ppt/generate")
def api_v7_ppt_generate(
    project_id: str,
    body: _PptRequestBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """按时间范围 + 已开展硬校验生成原生可编辑 .pptx 汇报文件并直接下载。"""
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
):
    """查询异步 PPT 任务状态。"""
    from engine.v7 import ppt_jobs

    meta = ppt_jobs.get_ppt_job(job_id)
    if meta is None:
        raise HTTPException(404, f"任务不存在：{job_id}")
    return meta


@router.get("/ppt/jobs/{job_id}/download")
def api_v7_ppt_job_download(
    job_id: str,
    user=Depends(current_user),
):
    """下载已完成的异步 PPT 文件。"""
    from urllib.parse import quote
    from fastapi.responses import FileResponse
    from engine.v7 import ppt_jobs

    meta = ppt_jobs.get_ppt_job(job_id)
    if meta is None:
        raise HTTPException(404, f"任务不存在：{job_id}")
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


@router.get("/units/{unit_id}/inbox")
def api_v7_list_inbox(
    unit_id: str,
    status: str | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    require_v7_unit(conn, user, unit_id)
    items = inbox_pipeline.list_inbox_items(conn, unit_id, status=status)
    return {"total": len(items), "items": items}


@router.post("/units/{unit_id}/inbox", openapi_extra=INBOX_OPENAPI_EXTRA)
async def api_v7_ingest_inbox(
    unit_id: str,
    request: Request,
    user=Depends(current_user),
    conn=Depends(db),
):
    """混合多模态投喂口：同时支持 JSON `{raw_text, auto_apply}` 或 multipart 多文件 `files` + `raw_text`。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    pid = proj["id"]
    broot = v7_blobs_root()
    username = str(user.get("username") or "")
    content_type = str(request.headers.get("content-type") or "").lower()
    created: list[dict[str, Any]] = []

    if "multipart/form-data" in content_type:
        form = await request.form()
        raw_text = str(form.get("raw_text") or "").strip()
        auto_apply = str(form.get("auto_apply") or "").strip().lower() in ("1", "true", "yes")
        uploads = list(form.getlist("files")) + list(form.getlist("file"))
        for uf in uploads:
            if not hasattr(uf, "read"):
                continue
            data = await read_upload_bounded(uf)
            fname = Path(str(getattr(uf, "filename", "") or "upload.bin")).name
            if not data:
                continue
            created.append(
                await run_in_threadpool(
                    inbox_pipeline.ingest_inbox_item,
                    conn,
                    project_id=pid,
                    unit_id=unit_id,
                    data=data,
                    orig_filename=fname,
                    mime_type=str(getattr(uf, "content_type", "") or ""),
                    uploaded_by=username,
                    auto_apply=auto_apply,
                    blobs_root=broot,
                )
            )
        if raw_text:
            created.append(
                await run_in_threadpool(
                    inbox_pipeline.ingest_inbox_item,
                    conn,
                    project_id=pid,
                    unit_id=unit_id,
                    raw_text=raw_text,
                    uploaded_by=username,
                    auto_apply=auto_apply,
                    blobs_root=broot,
                )
            )
    else:
        raw_body = await request.json()
        try:
            parsed = _InboxJsonBody.model_validate(raw_body or {})
        except ValidationError as exc:
            raise HTTPException(422, exc.errors()) from None
        raw_text = parsed.raw_text.strip()
        auto_apply = parsed.auto_apply
        if not raw_text:
            raise HTTPException(422, "请提供上传文件或非空 raw_text")
        created.append(
            await run_in_threadpool(
                inbox_pipeline.ingest_inbox_item,
                conn,
                project_id=pid,
                unit_id=unit_id,
                raw_text=raw_text,
                uploaded_by=username,
                auto_apply=auto_apply,
                blobs_root=broot,
            )
        )

    if not created:
        raise HTTPException(400, "未收到有效文件或文本")
    invalidate_v7_dashboard_cache()
    aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=broot)
    return {"items": created, "audit": aud}


@router.post("/inbox/{inbox_id}/resolve")
def api_v7_resolve_inbox(
    inbox_id: str,
    body: ResolveInboxBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_inbox_items WHERE id = %s", (inbox_id,))
    if row is None:
        raise HTTPException(404, f"收件箱条目不存在：{inbox_id}")
    if row.get("unit_id"):
        _unit, proj = require_v7_unit(conn, user, str(row["unit_id"]), write=True)
    else:
        proj = require_v7_project(conn, user, str(row["project_id"]), write=True)
    decision = body.decision
    override = body.override_action
    try:
        item = inbox_pipeline.resolve_inbox_item(
            conn,
            inbox_id,
            decision=decision,
            override_action=override,
            resolved_by=str(user.get("username") or ""),
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    invalidate_v7_dashboard_cache()
    try:
        _audit_mod.audit(conn, user.get("id"), "v7_resolve_inbox", project=proj["slug"], target=inbox_id, detail={"decision": decision})
    except Exception:
        pass
    aud = audit_engine.run_unit_audit(conn, str(row["unit_id"]), blobs_root=v7_blobs_root()) if row.get("unit_id") else None
    return {"item": item, "audit": aud}


@router.post("/units/{unit_id}/packs/{pack_kind}")
def api_v7_run_pack(
    unit_id: str,
    pack_kind: str,
    body: RunPackBody | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    """触发三脉冲打包生成（pre_pack / post_pack / finance_pack / case_pack）。

    - `dry_run: true`：纯只读预演，返回 `{keys, templates, missing_templates, lock_conflicts, llm_calls}`；
    - `keys: ["brief"]`：选择性生成指定交付物；
    - `use_llm: false`：纯模板确定性填充，不调用 LLM。
    """
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    b = body or RunPackBody()
    forced = set(b.force_overwrite_keys or [])
    de_ai = bool(b.de_ai)
    use_llm = bool(b.use_llm)
    broot = v7_blobs_root()
    username = str(user.get("username") or "")
    pk = str(pack_kind or "").strip().lower()

    if b.dry_run:
        try:
            return pack_generator.plan_pack(
                conn,
                unit_id,
                pk,
                keys=b.keys,
                force_overwrite_keys=forced,
                use_llm=use_llm,
                de_ai=de_ai,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    style = str(b.style or "务实").strip() or "务实"
    llm_fn = (
        (lambda task, facts, context_block="": pack_generator.default_llm_writer(task, facts, context_block=context_block, style=style))
        if use_llm
        else None
    )
    llm_ov = None
    if use_llm and user.get("id") is not None:
        try:
            llm_ov = _user_creds.resolve_for_user(int(user["id"]), "llm", conn=conn)
        except Exception:
            llm_ov = None

    with _llm_client.llm_override_ctx(llm_ov):
        try:
            if pk == "pre_pack":
                res = pack_generator.generate_pre_pack(
                    conn, unit_id, keys=b.keys, force_overwrite_keys=forced, llm_fn=llm_fn, de_ai=de_ai, blobs_root=broot, uploaded_by=username
                )
            elif pk == "post_pack":
                res = pack_generator.generate_post_pack(
                    conn, unit_id, keys=b.keys, force_overwrite_keys=forced, llm_fn=llm_fn, de_ai=de_ai, blobs_root=broot, uploaded_by=username
                )
            elif pk == "finance_pack":
                res = pack_generator.generate_finance_pack(
                    conn, unit_id, keys=b.keys, force_overwrite_keys=forced, blobs_root=broot, uploaded_by=username
                )
            elif pk == "case_pack":
                res = series_and_case.generate_case_deliverables(conn, unit_id, keys=b.keys, blobs_root=broot)
            else:
                raise HTTPException(400, f"不支持的打包类型：{pack_kind}")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    invalidate_v7_dashboard_cache()
    try:
        _audit_mod.audit(
            conn,
            user.get("id"),
            "v7_run_pack",
            project=proj["slug"],
            target=unit_id,
            detail={"pack_kind": pk, "keys": b.keys, "use_llm": use_llm},
        )
    except Exception:
        pass
    aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=broot)
    return {"result": res, "audit": aud}


@router.post("/units/{unit_id}/deliverables/{key}/rollback")
def api_v7_rollback_deliverable(
    unit_id: str,
    key: str,
    body: RollbackBody | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    b = body or RollbackBody()
    try:
        dlv, meta = pack_generator.rollback_deliverable(conn, proj["id"], key, unit_id=unit["id"], force=b.force)
    except pack_generator.WpsLockRollbackError as exc:
        raise HTTPException(
            409,
            {
                "code": "WPS_LOCK_ROLLBACK",
                "message": str(exc),
                "current_asset_id": exc.current_asset_id,
                "current_sha256": exc.current_sha256,
            },
        ) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from None
    invalidate_v7_dashboard_cache()
    try:
        _audit_mod.audit(
            conn,
            user.get("id"),
            "v7_rollback_deliverable",
            project=proj["slug"],
            target=unit["id"],
            detail={**meta, "reason": b.reason, "by": str(user.get("username") or "")},
        )
    except Exception:
        pass
    return {"deliverable": dlv, "rollback": meta}


@router.post("/units/{unit_id}/deliverables/{key}/wps-sync")
async def api_v7_wps_sync_deliverable(
    unit_id: str,
    key: str,
    file: UploadFile = File(...),
    expected_sha256: str = Form(""),
    auto_sync_facts: bool = Form(False),
    user=Depends(current_user),
    conn=Depends(db),
):
    """桌面端 WPS/Word/Excel 保存静默回传专用协议（expected_sha256 冲突返回 409 + 精修锁 + 反向金额感知）。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    pid = proj["id"]
    broot = v7_blobs_root()
    existing = repo.get_deliverable(conn, pid, key, unit_id=unit_id)

    exp_sha = str(expected_sha256 or "").strip().lower()
    if exp_sha and existing and existing.get("current_asset_id"):
        cur_asset = blob_store.get_asset(conn, existing["current_asset_id"])
        cur_sha = str((cur_asset or {}).get("sha256") or "").strip().lower()
        if cur_sha and cur_sha != exp_sha:
            raise HTTPException(
                409,
                {
                    "code": "SHA256_CONFLICT",
                    "message": "远端文件已被他人或 AI 更新，为避免覆盖已中止回传",
                    "current_sha256": cur_sha,
                    "expected_sha256": exp_sha,
                },
            )

    raw = await read_upload_bounded(file)
    if not raw:
        raise HTTPException(400, "上传文件内容为空")
    fname = Path(str(file.filename or f"{key}.docx")).name
    asset = blob_store.put_blob(
        conn,
        raw,
        orig_filename=fname,
        project_id=pid,
        unit_id=unit_id,
        mime_type=str(file.content_type or ""),
        uploaded_by=str(user.get("username") or ""),
        extracted_meta={"deliverable_key": key, "wps_synced": True},
        blobs_root=broot,
    )
    dlv = repo.upsert_deliverable(
        conn,
        project_id=pid,
        unit_id=unit_id,
        deliverable_key=key,
        current_asset_id=asset["id"],
        source="wps_edited",
    )

    # 反向感知：WPS 手改决算表或报销单时检测合计金额变化
    detected_fact_updates: dict[str, Any] = {}
    if key == "settlement":
        total = audit_engine._settlement_docx_total(raw)
        if total is not None:
            detected_fact_updates["settled_amount"] = round(total, 2)
    elif key == "reimbursement":
        total, _upper = audit_engine._xlsx_reimburse_totals(raw)
        if total is not None:
            detected_fact_updates["settled_amount"] = round(total, 2)

    facts_synced = False
    if auto_sync_facts and detected_fact_updates:
        repo.update_unit_facts(conn, unit_id, detected_fact_updates, updated_by=str(user.get("username") or ""))
        facts_synced = True

    invalidate_v7_dashboard_cache()
    try:
        _audit_mod.audit(conn, user.get("id"), "v7_wps_sync", project=proj["slug"], target=unit_id, detail={"key": key, "asset_id": asset["id"]})
    except Exception:
        pass
    aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=broot)
    return {
        "deliverable": dlv,
        "asset": asset,
        "detected_fact_updates": detected_fact_updates,
        "facts_synced": facts_synced,
        "audit": aud,
    }


@router.get("/units/{unit_id}/audit")
def api_v7_get_audit(unit_id: str, user=Depends(current_user), conn=Depends(db)):
    require_v7_unit(conn, user, unit_id)
    return audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())


@router.post("/units/{unit_id}/audit/dismiss")
def api_v7_dismiss_audit(
    unit_id: str,
    body: DismissAuditBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    require_v7_unit(conn, user, unit_id, write=True)
    rule_code = body.rule_code.strip()
    if not rule_code:
        raise HTTPException(400, "rule_code 不能为空")
    rec = audit_engine.dismiss_audit_warning(
        conn,
        unit_id,
        rule_code,
        fingerprint=body.fingerprint,
        reason=body.reason or "已核实无误",
        dismissed_by=str(user.get("username") or ""),
    )
    invalidate_v7_dashboard_cache()
    aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
    return {"dismissal": rec, "audit": aud}


@router.post("/units/{unit_id}/audit/match-photos")
def api_v7_match_photos(
    unit_id: str,
    body: MatchPhotosBody | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    """按需触发九宫格编号拼图单次闭卷找图（自动取未匹配的非耗材报销品名）。"""
    require_v7_unit(conn, user, unit_id, write=True)
    b = body or MatchPhotosBody()
    target_items = b.target_items
    if not target_items:
        aud_before = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
        target_items = [
            str(a["item_name"])
            for a in aud_before["amber_lights"]
            if str(a.get("rule_code") or "").startswith("EXPENSE_MISSING_IN_BRIEF:") and a.get("item_name")
        ]
    apply_tags = bool(b.apply_tags)
    res = contact_sheet_matcher.match_expenses_on_contact_sheet(
        conn,
        unit_id,
        [str(x) for x in target_items],
        blobs_root=v7_blobs_root(),
        apply_tags=apply_tags,
    )
    invalidate_v7_dashboard_cache()
    aud_after = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
    return {"match": res, "audit": aud_after}
