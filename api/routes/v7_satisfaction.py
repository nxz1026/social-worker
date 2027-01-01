"""v7 满意度测评统计、汇总表生成与签到表扫描识别路由（/api/v7/units/{unit_id}/satisfaction* & /signin/scan）。"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.concurrency import run_in_threadpool

from api import user_creds as _user_creds
from api.deps import current_user, db
from engine.v7 import audit_engine, repo, satisfaction
from .v7_common import finish_v7_write, require_v7_unit, v7_blobs_root
from .v7_schemas import (
    FillSatisfactionBody,
    PutSatisfactionBody,
    ScanSatisfactionBody,
    ScanSigninBody,
)

log = logging.getLogger("social-work.v7.satisfaction")
router = APIRouter(prefix="/api/v7", tags=["v7-satisfaction"])


def _summary_dlv_payload(conn: Any, project_id: str, unit_id: str) -> dict[str, Any] | None:
    dlv = repo.get_deliverable(conn, project_id, satisfaction.SATISFACTION_SUMMARY_KEY, unit_id=unit_id)
    if not dlv:
        return None
    aid = dlv.get("current_asset_id")
    return {
        **dlv,
        "download_url": f"/api/v7/assets/{aid}/download" if aid else None,
        "preview_url": f"/api/v7/assets/{aid}/preview" if aid else None,
    }


def _resolve_llm_override(conn: Any) -> dict[str, Any] | None:
    try:
        return _user_creds.resolve_agency_llm(conn=conn)
    except Exception:
        return None


@router.get("/units/{unit_id}/satisfaction")
def api_v7_get_unit_satisfaction(
    unit_id: str,
    user=Depends(current_user),
    conn=Depends(db),
):
    """只读查询单元满意度明细、统计摘要、事实卡分值与 05 汇总表交付物信息。"""
    _unit, proj = require_v7_unit(conn, user, unit_id, write=False)
    entries = satisfaction.get_unit_satisfaction_entries(conn, unit_id)
    facts = repo.get_unit_facts(conn, unit_id) or {}
    stats = satisfaction.summarize(entries) if entries else (satisfaction.synthesize_stats_from_facts(facts) or satisfaction.summarize([]))
    return {
        "unit_id": unit_id,
        "entries": entries,
        "stats": stats,
        "detail_rows": satisfaction.detail_rows(entries, limit=8),
        "facts": {
            "actual_count": facts.get("actual_count"),
            "questionnaire_count": facts.get("questionnaire_count"),
            "satisfaction_score": facts.get("satisfaction_score"),
            "facts_rev": facts.get("facts_rev") or 1,
        },
        "summary_deliverable": _summary_dlv_payload(conn, proj["id"], unit_id),
    }


@router.put("/units/{unit_id}/satisfaction")
def api_v7_put_unit_satisfaction(
    unit_id: str,
    body: PutSatisfactionBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """人工录分 / 校对问卷分数明细，同步事实卡并可选自动生成 05-满意度测评汇总表.docx。"""
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    if not body.entries and not body.allow_clear:
        raise HTTPException(422, "entries 不能为空数组；如确需清空已录明细请显式传 allow_clear: true")
    username = str(user.get("username") or "")
    saved = satisfaction.save_unit_satisfaction_entries(
        conn,
        unit_id,
        [e.model_dump() for e in body.entries],
        updated_by=username,
    )
    summary_result: dict[str, Any] | None = None
    warnings: list[str] = []
    if body.auto_fill and int(saved["stats"]["份数"]) > 0:
        try:
            summary_result = satisfaction.fill_unit_satisfaction_summary(
                conn,
                unit_id,
                force=body.force_fill,
                blobs_root=v7_blobs_root(),
                uploaded_by=username,
            )
        except satisfaction.SatisfactionWpsLockError as exc:
            warnings.append(str(exc))

    finish_v7_write(
        conn,
        user,
        "v7_put_satisfaction",
        project=proj["slug"],
        target=unit_id,
        detail={
            "entry_count": len(saved["entries"]),
            "valid_count": int(saved["stats"]["份数"]),
            "avg_score": saved["stats"]["平均分"],
            "auto_fill": bool(body.auto_fill),
        },
    )
    aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
    return {
        "ok": True,
        "unit_id": unit_id,
        "entries": saved["entries"],
        "stats": saved["stats"],
        "detail_rows": satisfaction.detail_rows(saved["entries"], limit=8),
        "facts": saved["facts"],
        "summary_result": summary_result,
        "summary_deliverable": _summary_dlv_payload(conn, proj["id"], unit_id),
        "warnings": warnings,
        "audit": aud,
    }


@router.post("/units/{unit_id}/satisfaction/scan")
async def api_v7_scan_unit_satisfaction(
    unit_id: str,
    body: ScanSatisfactionBody | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    """触发满意度问卷扫描件识别（OMR 优先 / 去隐私条带 VLM 拼图 / OCR 兜底），同步事实卡并默认生成汇总表。"""
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    b = body or ScanSatisfactionBody()
    username = str(user.get("username") or "")
    llm_ov = _resolve_llm_override(conn) if b.use_vlm else None
    try:
        res = await run_in_threadpool(
            satisfaction.scan_unit_satisfaction,
            conn,
            unit_id,
            asset_id=b.asset_id,
            use_vlm=b.use_vlm,
            overwrite_manual=b.overwrite_manual,
            auto_fill=b.auto_fill,
            force_fill=b.force_fill,
            blobs_root=v7_blobs_root(),
            uploaded_by=username,
            llm_cfg=llm_ov,
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None

    finish_v7_write(
        conn,
        user,
        "v7_scan_satisfaction",
        project=proj["slug"],
        target=unit_id,
        detail={
            "asset_id": res["asset_id"],
            "page_count": res["page_count"],
            "valid_count": res["valid_count"],
            "blank_count": res["blank_count"],
            "avg_score": res["stats"]["平均分"],
        },
    )
    aud = await run_in_threadpool(audit_engine.run_unit_audit, conn, unit_id, blobs_root=v7_blobs_root())
    return {
        "ok": True,
        **res,
        "detail_rows": satisfaction.detail_rows(res["entries"], limit=8),
        "summary_deliverable": _summary_dlv_payload(conn, proj["id"], unit_id),
        "audit": aud,
    }


@router.post("/units/{unit_id}/satisfaction/fill")
def api_v7_fill_unit_satisfaction(
    unit_id: str,
    body: FillSatisfactionBody | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    """依据已保存的满意度明细或事实卡分值生成并落库 `05-满意度测评汇总表.docx`。"""
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    b = body or FillSatisfactionBody()
    try:
        res = satisfaction.fill_unit_satisfaction_summary(
            conn,
            unit_id,
            force=b.force,
            blobs_root=v7_blobs_root(),
            uploaded_by=str(user.get("username") or ""),
        )
    except satisfaction.SatisfactionWpsLockError as exc:
        raise HTTPException(
            409,
            {
                "code": "WPS_LOCK_CONFLICT",
                "message": str(exc),
                "current_asset_id": exc.current_asset_id,
                "current_sha256": exc.current_sha256,
            },
        ) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None

    finish_v7_write(
        conn,
        user,
        "v7_fill_satisfaction",
        project=proj["slug"],
        target=unit_id,
        detail={
            "force": bool(b.force),
            "valid_count": int(res["stats"]["份数"]),
            "avg_score": res["stats"]["平均分"],
        },
    )
    aid = res["asset"]["id"] if isinstance(res.get("asset"), dict) else None
    return {
        "ok": True,
        "unit_id": unit_id,
        **res,
        "download_url": f"/api/v7/assets/{aid}/download" if aid else None,
        "preview_url": f"/api/v7/assets/{aid}/preview" if aid else None,
        "summary_deliverable": _summary_dlv_payload(conn, proj["id"], unit_id),
    }


@router.post("/units/{unit_id}/signin/scan")
async def api_v7_scan_unit_signin(
    unit_id: str,
    body: ScanSigninBody | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    """触发签到表扫描件识别并可选将识别人数回写 `facts.actual_count`。"""
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    b = body or ScanSigninBody()
    try:
        res = await run_in_threadpool(
            satisfaction.scan_unit_signin,
            conn,
            unit_id,
            asset_id=b.asset_id,
            apply_to_facts=b.apply_to_facts,
            blobs_root=v7_blobs_root(),
            uploaded_by=str(user.get("username") or ""),
        )
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None

    finish_v7_write(
        conn,
        user,
        "v7_scan_signin",
        project=proj["slug"],
        target=unit_id,
        detail={
            "asset_id": res["asset_id"],
            "page_count": res["page_count"],
            "detected_count": res["detected_count"],
            "method": res["method"],
            "facts_updated": res["facts_updated"],
        },
    )
    aud = await run_in_threadpool(audit_engine.run_unit_audit, conn, unit_id, blobs_root=v7_blobs_root())
    return {"ok": True, **res, "audit": aud}
