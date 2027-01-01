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
from api.shared import audit as _audit_mod  # noqa: F401 - 供测试 monkeypatch
from engine import llm_client as _llm_client
from engine.v7 import (
    audit_engine,
    blob_store,
    db as _db,
    inbox_pipeline,
    pack_generator,
    repo,
    series_and_case,
)
from .v7_common import (
    ALLOWED_INBOX_EXTS,
    ALLOWED_WPS_SYNC_EXTS,
    finish_v7_write,
    invalidate_v7_dashboard_cache,
    read_upload_bounded,
    require_v7_project,
    require_v7_unit,
    v7_blobs_root,
    validate_unit_deliverable_key,
    validate_upload_extension,
)
from .v7_schemas import (
    BatchResolveInboxBody,
    DismissAuditBody,
    GenerateUnitImageBody,
    INBOX_OPENAPI_EXTRA,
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
    skipped_duplicates: list[dict[str, Any]] = []

    if "multipart/form-data" in content_type:
        form = await request.form()
        raw_text = str(form.get("raw_text") or "").strip()
        raw_auto = form.get("auto_apply")
        explicit_auto = None if raw_auto is None or str(raw_auto).strip() == "" else (str(raw_auto).strip().lower() in ("1", "true", "yes"))
        uploads = list(form.getlist("files")) + list(form.getlist("file"))
        if len(uploads) > 30:
            raise HTTPException(400, "单次收件箱最多上传 30 个文件")
        for uf in uploads:
            if not hasattr(uf, "read"):
                continue
            fname = validate_upload_extension(
                str(getattr(uf, "filename", "") or ""),
                allowed=ALLOWED_INBOX_EXTS,
                label="收件箱附件",
            )
            data = await read_upload_bounded(uf)
            if not data:
                continue
            item = await run_in_threadpool(
                inbox_pipeline.ingest_inbox_item,
                conn,
                project_id=pid,
                unit_id=unit_id,
                data=data,
                orig_filename=fname,
                mime_type=str(getattr(uf, "content_type", "") or ""),
                uploaded_by=username,
                auto_apply=bool(explicit_auto) if explicit_auto is not None else False,
                blobs_root=broot,
            )
            if item.get("duplicate"):
                skipped_duplicates.append({
                    "filename": fname,
                    "sha256": item.get("sha256") or "",
                    "existing_asset_id": item.get("duplicate_of_asset_id"),
                    "existing_inbox_id": item.get("duplicate_of_inbox_id"),
                    "existing_filename": item.get("duplicate_of_filename") or "",
                    "reason": item.get("duplicate_reason") or "同字节重复，已按 sha256 自动拦截",
                })
                continue
            # 未显式指定 auto_apply=false 时，高置信度的活动照/物资照自动入账，发票/签字扫描件/文档留待确认
            if (
                explicit_auto is None
                and item.get("status") == "pending"
                and item.get("detected_kind") in ("photo_activity", "photo_material")
                and float(item.get("confidence") or 0.0) >= 0.8
            ):
                try:
                    item = inbox_pipeline.resolve_inbox_item(conn, item["id"], decision="apply", blobs_root=broot)
                except Exception as exc:
                    log.debug("收件箱自动入账跳过 (%s): %s", item.get("id"), exc)
                    try:
                        conn.rollback()
                    except Exception:
                        pass
            created.append(item)
        if raw_text:
            item = await run_in_threadpool(
                inbox_pipeline.ingest_inbox_item,
                conn,
                project_id=pid,
                unit_id=unit_id,
                raw_text=raw_text,
                uploaded_by=username,
                auto_apply=bool(explicit_auto) if explicit_auto is not None else True,
                blobs_root=broot,
            )
            created.append(item)
    else:
        try:
            raw_body = await request.json()
        except ValueError:
            raise HTTPException(400, "请求体必须是合法 JSON") from None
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

    if not created and not skipped_duplicates:
        raise HTTPException(400, "未收到有效文件或文本")
    invalidate_v7_dashboard_cache()
    aud = await run_in_threadpool(audit_engine.run_unit_audit, conn, unit_id, blobs_root=broot)
    return {"items": created, "skipped_duplicates": skipped_duplicates, "audit": aud}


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
            blobs_root=v7_blobs_root(),
        )
    except PermissionError as exc:
        raise HTTPException(403, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    finish_v7_write(conn, user, "v7_resolve_inbox", project=proj["slug"], target=inbox_id, detail={"decision": decision})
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
    if use_llm:
        try:
            llm_ov = _user_creds.resolve_agency_llm(conn=conn)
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
                res = series_and_case.generate_case_deliverables(
                    conn, unit_id, keys=b.keys, force_overwrite_keys=forced, blobs_root=broot
                )
            else:
                raise HTTPException(400, f"不支持的打包类型：{pack_kind}")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None

    finish_v7_write(
        conn,
        user,
        "v7_run_pack",
        project=proj["slug"],
        target=unit_id,
        detail={"pack_kind": pk, "keys": b.keys, "use_llm": use_llm},
    )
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
    key = validate_unit_deliverable_key(
        str(proj.get("suite_id") or ""),
        str(unit.get("unit_kind") or "activity"),
        key,
    )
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
    finish_v7_write(
        conn,
        user,
        "v7_rollback_deliverable",
        project=proj["slug"],
        target=unit["id"],
        detail={**meta, "reason": b.reason, "by": str(user.get("username") or "")},
    )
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
    key = validate_unit_deliverable_key(
        str(proj.get("suite_id") or ""),
        str(unit.get("unit_kind") or "activity"),
        key,
    )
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
    # 上传大文件窗口期结束后复核 expected_sha256，防止并发覆盖远端更新
    if exp_sha:
        latest_dlv = repo.get_deliverable(conn, pid, key, unit_id=unit_id)
        if latest_dlv and latest_dlv.get("current_asset_id"):
            cur_asset = blob_store.get_asset(conn, latest_dlv["current_asset_id"])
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
    fname = validate_upload_extension(
        str(file.filename if file.filename else f"{key}.docx"),
        allowed=ALLOWED_WPS_SYNC_EXTS,
        label="WPS 回传文件",
    )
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

    finish_v7_write(conn, user, "v7_wps_sync", project=proj["slug"], target=unit_id, detail={"key": key, "asset_id": asset["id"]})
    aud = await run_in_threadpool(audit_engine.run_unit_audit, conn, unit_id, blobs_root=broot)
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


@router.post("/units/{unit_id}/inbox/batch-resolve")
def api_v7_batch_resolve_inbox(
    unit_id: str,
    body: BatchResolveInboxBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """批量确认/忽略服务单元内待处理的收件箱条目。"""
    require_v7_unit(conn, user, unit_id, write=True)
    pending = inbox_pipeline.list_inbox_items(conn, unit_id, status="pending")
    target_ids = {str(x).strip() for x in body.inbox_ids if str(x).strip()} if body.inbox_ids is not None else None
    resolved: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for it in pending:
        iid = str(it["id"])
        if target_ids is not None and iid not in target_ids:
            continue
        try:
            resolved.append(inbox_pipeline.resolve_inbox_item(conn, iid, decision=body.decision))
        except Exception as exc:
            errors.append({"id": iid, "error": str(exc)})
    invalidate_v7_dashboard_cache()
    aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
    return {"resolved_count": len(resolved), "errors": errors, "audit": aud}


@router.post("/units/{unit_id}/ai-image")
async def api_v7_generate_unit_ai_image(
    unit_id: str,
    body: GenerateUnitImageBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """为服务单元生成 AI 宣传海报/封面/插画，严格归入 extra_evidence（不混入真实活动照）。"""
    from engine.feature_flags import is_image_gen_enabled
    from engine import image_gen as _image_gen

    if not is_image_gen_enabled():
        raise HTTPException(503, "AI 配图未启用或未配置（请配置 IMAGE_GEN_BASE_URL / IMAGE_GEN_MODEL / IMAGE_GEN_API_KEY）")

    unit, proj = require_v7_unit(conn, user, unit_id, write=True)

    facts = repo.get_unit_facts(conn, unit_id) or {}
    final_prompt = (body.prompt or "").strip() or _image_gen.build_activity_image_prompt(
        unit, facts, proj, scene=body.scene, style=body.style,
    )
    try:
        res = await run_in_threadpool(
            _image_gen.generate_image,
            final_prompt,
            model=body.model,
            size=body.size,
        )
    except _image_gen.ImageGenError as exc:
        raise HTTPException(502, str(exc)) from None

    scene_label = {"poster": "海报", "cover": "封面", "illustration": "插画"}.get(body.scene, "配图")
    safe_title = "".join(ch for ch in str(unit.get("title") or "活动") if ch not in '\\/:*?"<>|\r\n')[:32] or "活动"
    fname = f"AI{scene_label}-{safe_title}{res['ext']}"

    asset = blob_store.put_blob(
        conn,
        res["bytes"],
        orig_filename=fname,
        project_id=proj["id"],
        unit_id=unit_id,
        mime_type=res["mime_type"],
        media_kind="photo",
        uploaded_by=str(user.get("username") or ""),
        extracted_meta={
            "collection_key": "extra_evidence",
            "ai_generated": True,
            "scene": body.scene,
            "style": body.style,
            "model": res["model"],
            "size": res["size"],
        },
        blobs_root=v7_blobs_root(),
    )
    finish_v7_write(
        conn,
        user,
        "v7_ai_image",
        project=proj["slug"],
        target=unit_id,
        detail={"asset_id": asset["id"], "model": res["model"], "scene": body.scene, "size": res["size"]},
    )
    aid = asset["id"]
    return {
        "asset": asset,
        "model": res["model"],
        "size": res["size"],
        "prompt": final_prompt,
        "revised_prompt": res["revised_prompt"],
        "preview_url": f"/api/v7/assets/{aid}/preview",
        "download_url": f"/api/v7/assets/{aid}/download",
    }
