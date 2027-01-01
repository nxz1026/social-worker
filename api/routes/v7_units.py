"""v7 多态服务单元工作台路由（单请求首屏聚合 / 事实卡 / 速记 / 参与人员 / 督导流转 / 单包导出）。"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response

from api import user_creds as _user_creds
from api.deps import current_user, db
from api.routes import client_ops as _client_ops
from engine import suites
from engine.v7 import audit_engine, blob_store, catalog, db as _db, exporter, inbox_pipeline, repo, satisfaction, series_and_case
from .v7_common import (
    ALLOWED_DELIVERABLE_EXTS,
    can_access_unit,
    can_review_project,
    content_disposition,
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
    AddGroupSessionBody,
    AddNoteBody,
    CreateUnitBody,
    DeliverableStatusBody,
    GenerateCatalogBody,
    PutParticipantsBody,
    ReviewCommentBody,
    UpdateFactsBody,
    UpdateUnitBody,
    WorkflowBody,
)

log = logging.getLogger("social-work.v7.units")
router = APIRouter(prefix="/api/v7", tags=["v7-units"])


def _check_case_confidentiality(conn: Any, user: dict[str, Any], unit: dict[str, Any], proj: dict[str, Any]) -> None:
    """兼容旧调用签名，委托至公共 can_access_unit。"""
    if not can_access_unit(conn, user, unit, proj):
        raise HTTPException(403, "个案档案受保密伦理保护，仅责任社工与授权督导可见")


def _has_person_projects_table(conn: Any) -> bool:
    if _db.is_sqlite(conn):
        row = _db.fetchone_dict(conn, "SELECT name FROM sqlite_master WHERE type='table' AND name='person_projects'")
        return bool(row)
    row = _db.fetchone_dict(conn, "SELECT to_regclass('public.person_projects') AS tbl")
    return bool(row and row.get("tbl"))


def _validate_person_in_project(conn: Any, proj: dict[str, Any], person_id: int) -> None:
    row = _db.fetchone_dict(conn, "SELECT id FROM people WHERE id = %s", (person_id,))
    if not row:
        raise HTTPException(404, f"人员不存在：{person_id}")
    if not _has_person_projects_table(conn):
        return
    proj_rows = _db.fetchall_dict(conn, "SELECT project FROM person_projects WHERE person_id = %s", (person_id,))
    if not proj_rows:
        return  # 公共库人员允许加入
    proj_keys = {
        str(proj.get("id") or "").strip(),
        str(proj.get("slug") or "").strip(),
        str(proj.get("name") or "").strip(),
    }
    alias_rows = _db.fetchall_dict(
        conn, "SELECT alias_name FROM v7_project_aliases WHERE project_id = %s", (proj["id"],)
    )
    proj_keys.update(str(r.get("alias_name") or "").strip() for r in alias_rows)
    person_projs = {str(r.get("project") or "").strip() for r in proj_rows}
    if not (person_projs & proj_keys):
        raise HTTPException(403, f"人员 {person_id} 不属于当前项目或公共库")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_push_event(fn, *args, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except Exception as exc:
        log.warning("推送桌面通知失败 (%s): %s", getattr(fn, "__name__", fn), exc, exc_info=True)


def _safe_audit(conn, user, action: str, project: str = "", target: str = "", detail: dict | None = None) -> None:
    finish_v7_write(conn, user, action, project=project, target=target, detail=detail)


@router.get("/projects/{project_id}/units")
def api_v7_list_units(
    project_id: str,
    unit_kind: str | None = None,
    parent_unit_id: str | None = None,
    include_deleted: bool = False,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id)
    units = repo.list_units(
        conn,
        proj["id"],
        unit_kind=unit_kind,
        parent_unit_id=parent_unit_id,
        include_deleted=include_deleted,
    )
    out: list[dict[str, Any]] = []
    for u in units:
        if not can_access_unit(conn, user, u, proj):
            continue
        facts = repo.get_unit_facts(conn, u["id"]) or {}
        aud_sum = repo.parse_unit_audit_summary(u)
        pending_row = _db.fetchone_dict(
            conn,
            "SELECT COUNT(*) AS cnt FROM v7_inbox_items WHERE unit_id = %s AND status = 'pending'",
            (u["id"],),
        )
        out.append({
            **u,
            "occurred_date": facts.get("occurred_date") or "",
            "actual_count": facts.get("actual_count"),
            "settled_amount": facts.get("settled_amount"),
            "facts_rev": facts.get("facts_rev") or 1,
            "red_count": int(aud_sum.get("red_count") or 0),
            "amber_count": int(aud_sum.get("amber_count") or 0),
            "pending_inbox_count": int((pending_row or {}).get("cnt") or 0),
        })
    return {"total": len(out), "items": out}


@router.post("/projects/{project_id}/units")
def api_v7_create_unit(
    project_id: str,
    body: CreateUnitBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    pid = proj["id"]
    title = body.title.strip()
    if not title:
        raise HTTPException(400, "服务单元 title 不能为空")
    unit_kind = body.unit_kind

    existing = repo.list_units(conn, pid)
    default_seq = max((int(u.get("seq_no") or 0) for u in existing), default=0) + 1
    seq_no = int(body.seq_no or default_seq)
    initial_facts = body.initial_facts

    if unit_kind == "group" and int(body.session_count or 0) >= 1:
        res = series_and_case.create_group_with_sessions(
            conn,
            project_id=pid,
            title=title,
            session_count=int(body.session_count or 5),
            member_person_ids=body.member_person_ids,
            seq_start=seq_no,
            indicator_id=body.indicator_id,
            code_prefix=str(body.code or proj.get("code_prefix") or "").strip(),
            initial_facts=initial_facts,
        )
        invalidate_v7_dashboard_cache()
        return res

    unit = repo.create_unit(
        conn,
        project_id=pid,
        title=title,
        unit_kind=unit_kind,
        indicator_id=body.indicator_id,
        parent_unit_id=body.parent_unit_id,
        seq_no=seq_no,
        session_no=body.session_no,
        code=body.code.strip(),
        case_person_id=body.case_person_id,
        case_pseudonym=body.case_pseudonym.strip(),
        case_stage=str(body.case_stage or ("intake" if unit_kind == "case" else "")).strip(),
        case_owner_id=(
            int(body.case_owner_id)
            if body.case_owner_id is not None
            else (int(user["id"]) if unit_kind == "case" and user.get("id") is not None else None)
        ),
        initial_facts=initial_facts,
    )
    invalidate_v7_dashboard_cache()
    return {"unit": unit, "facts": repo.get_unit_facts(conn, unit["id"])}


@router.get("/units/{unit_id}")
def api_v7_get_unit_workspace(unit_id: str, user=Depends(current_user), conn=Depends(db)):
    """前端工作台首屏单请求聚合：一次返回事实卡、速记、支出、配图、交付物、收件箱与红黄灯体检。"""
    unit, proj = require_v7_unit(conn, user, unit_id)
    pid = proj["id"]
    suite_name = str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME)
    profile = suites.suite_unit_profile(suite_name, unit_kind=str(unit.get("unit_kind") or "activity"))

    facts = repo.ensure_unit_facts(conn, unit_id)
    notes = repo.list_unit_notes(conn, unit_id)
    expenses = repo.list_unit_expenses(conn, unit_id)
    photo_slots = repo.list_photo_slots(conn, unit_id)
    participants = repo.list_participants(conn, unit_id)
    deliverables = repo.list_deliverables(conn, pid, unit_id=unit_id)
    inbox_pending = inbox_pipeline.list_inbox_items(conn, unit_id, status="pending")

    raw_assets = _db.fetchall_dict(
        conn, "SELECT * FROM v7_assets WHERE unit_id = %s ORDER BY orig_filename, created_at, id", (unit_id,)
    )
    assets: list[dict[str, Any]] = []
    for r in raw_assets:
        r["extracted_meta"] = _db.json_loads(r.get("extracted_meta"), {})
        assets.append(r)

    audit_report = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
    review_comments = repo.list_review_comments(conn, unit_id)
    return {
        "project": proj,
        "unit": unit,
        "profile": profile,
        "facts": facts,
        "notes": notes,
        "expenses": expenses,
        "photo_slots": photo_slots,
        "participants": participants,
        "deliverables": deliverables,
        "assets": assets,
        "inbox_pending": inbox_pending,
        "review_comments": review_comments,
        "audit": audit_report,
    }


@router.patch("/units/{unit_id}")
def api_v7_update_unit(
    unit_id: str,
    body: UpdateUnitBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    updated = repo.update_unit(conn, unit_id, body.model_dump(exclude_unset=True))
    invalidate_v7_dashboard_cache()
    return {"unit": updated}


def _do_update_unit_facts(
    unit_id: str,
    body: UpdateFactsBody,
    user: dict[str, Any],
    conn: Any,
):
    """局部更新事实卡（仅实质变化递增 `facts_rev`），可选同步更新费用明细与配图槽位（单事务原子提交）。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    username = str(user.get("username") or "")
    patch = body.model_dump(exclude_unset=True)

    # 预先校验所有 photo_slots[*].asset_id 与 expenses[*].invoice_asset_id 归属本项目，杜绝跨项目 IDOR
    slot_items = [s.model_dump() for s in (body.photo_slots or [])]
    for slt in slot_items:
        if not slt.get("asset_id"):
            continue
        asset = blob_store.get_asset(conn, str(slt["asset_id"]))
        if asset is None or str(asset.get("project_id") or "") != str(proj["id"]):
            raise HTTPException(403, f"配图资产 {slt['asset_id']} 不属于当前项目")
    for exp in (body.expenses or []):
        inv_aid = str(exp.invoice_asset_id or "").strip()
        if not inv_aid:
            continue
        inv_asset = blob_store.get_asset(conn, inv_aid)
        if inv_asset is None or str(inv_asset.get("project_id") or "") != str(proj["id"]):
            raise HTTPException(403, f"发票资产 {inv_aid} 不属于当前项目")

    try:
        res = repo.update_unit_facts(conn, unit_id, patch, updated_by=username, commit=False)
        if body.expenses is not None:
            repo.replace_unit_expenses(conn, unit_id, [e.model_dump() for e in body.expenses], commit=False)
        for slt in slot_items:
            if not slt.get("asset_id"):
                continue
            repo.set_photo_slot(
                conn,
                unit_id=unit_id,
                asset_id=str(slt["asset_id"]),
                slot_seq=int(slt.get("slot_seq") or 1),
                doc_key=str(slt.get("doc_key") or "brief"),
                slot_role=str(slt.get("slot_role") or "activity"),
                caption=str(slt.get("caption") or ""),
                matched_items=slt.get("matched_items") if isinstance(slt.get("matched_items"), list) else [],
                commit=False,
            )
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise

    _safe_audit(
        conn,
        user,
        "v7_update_unit_facts",
        project=proj["slug"],
        target=unit_id,
        detail={"changed_fields": res.get("changed_fields") or []},
    )
    aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
    return {
        **res,
        "expenses": repo.list_unit_expenses(conn, unit_id),
        "photo_slots": repo.list_photo_slots(conn, unit_id),
        "audit": aud,
    }


@router.patch("/units/{unit_id}/facts", operation_id="api_v7_patch_unit_facts")
def api_v7_patch_unit_facts(
    unit_id: str,
    body: UpdateFactsBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    return _do_update_unit_facts(unit_id, body, user, conn)


@router.put("/units/{unit_id}/facts", operation_id="api_v7_put_unit_facts")
def api_v7_put_unit_facts(
    unit_id: str,
    body: UpdateFactsBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    return _do_update_unit_facts(unit_id, body, user, conn)


@router.delete("/units/{unit_id}/assets/{asset_id}")
def api_v7_unbind_unit_asset(
    unit_id: str,
    asset_id: str,
    user=Depends(current_user),
    conn=Depends(db),
):
    """解绑活动下的错误/重复资产（不删底层共享 Blob，解除红灯死锁并清理图位引用）。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    asset = blob_store.get_asset(conn, asset_id)
    if asset is None or str(asset.get("unit_id") or "") != str(unit_id):
        raise HTTPException(404, "该服务单元下未找到指定资产")
    _db.execute_write(conn, "UPDATE v7_assets SET unit_id = NULL WHERE id = %s", (asset_id,))
    _db.execute_write(conn, "DELETE FROM v7_unit_photo_slots WHERE unit_id = %s AND asset_id = %s", (unit_id, asset_id))
    _db.execute_write(conn, "UPDATE v7_deliverables SET current_asset_id = NULL WHERE unit_id = %s AND current_asset_id = %s", (unit_id, asset_id))
    _db.execute_write(conn, "UPDATE v7_deliverables SET signed_asset_id = NULL WHERE unit_id = %s AND signed_asset_id = %s", (unit_id, asset_id))
    conn.commit()
    _safe_audit(conn, user, "v7_unbind_unit_asset", project=proj["slug"], target=unit_id, detail={"asset_id": asset_id})
    aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
    return {"ok": True, "asset_id": asset_id, "audit": aud}


@router.post("/units/{unit_id}/notes")
def api_v7_add_unit_note(
    unit_id: str,
    body: AddNoteBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    content = body.content.strip()
    if not content:
        raise HTTPException(400, "速记内容不能为空")
    content = inbox_pipeline.mask_high_risk_pii(content)
    note = repo.add_unit_note(
        conn,
        unit_id,
        content,
        source=body.source or "web",
        author=str(user.get("username") or ""),
    )
    _safe_audit(conn, user, "v7_add_unit_note", project=proj["slug"], target=unit_id)
    return note


@router.put("/units/{unit_id}/participants")
def api_v7_put_participants(
    unit_id: str,
    body: PutParticipantsBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    items = (
        [it.model_dump() for it in body.items]
        if body.items is not None
        else [{"person_id": body.person_id, "role": body.role, "attended": body.attended, "note": body.note}]
    )
    for it in items:
        _validate_person_in_project(conn, proj, int(it["person_id"]))
    for it in items:
        repo.upsert_participant(
            conn,
            unit_id,
            int(it["person_id"]),
            role=str(it.get("role") or "participant"),
            attended=bool(it.get("attended", True)),
            note=str(it.get("note") or ""),
        )
    synced = 0
    if unit.get("unit_kind") == "group":
        synced = series_and_case.sync_group_roster_to_sessions(conn, unit_id)
    invalidate_v7_dashboard_cache()
    return {"participants": repo.list_participants(conn, unit_id), "synced_to_sessions": synced}


@router.post("/units/{unit_id}/workflow")
def api_v7_workflow_transition(
    unit_id: str,
    body: WorkflowBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """督导审阅流转：submit（有红灯返 422 阻断，仅黄灯放行）/ approve / reject / reopen。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=False)
    action = body.action
    comment = body.comment.strip()
    username = str(user.get("username") or "")
    is_conf_case = unit.get("unit_kind") == "case" and unit.get("case_owner_id") is not None
    notify_title = "保密个案" if is_conf_case else str(unit["title"])

    if action == "submit":
        require_v7_project(conn, user, proj["id"], write=True)
        aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
        if not aud["can_submit_review"]:
            raise HTTPException(
                422,
                {
                    "code": "AUDIT_RED_LIGHTS",
                    "message": f"存在 {len(aud['red_lights'])} 项红灯硬错误，处理完成后方可提交审阅",
                    "red_lights": aud["red_lights"],
                },
            )
        updated = repo.update_unit(
            conn,
            unit_id,
            {"workflow_stage": "submitted", "workflow_note": comment, "workflow_by": username, "workflow_at": _now_iso()},
        )
        if comment:
            repo.add_review_comment(
                conn, unit_id, comment, author_id=user.get("id"), author_name=username, action="submit"
            )
        _safe_push_event(
            _client_ops.push_desktop_event_to_reviewers,
            conn,
            proj["slug"],
            kind="review_submitted",
            title=f"待督导审阅：{notify_title}",
            body=f"项目：{proj.get('short_name') or proj['slug']}（{username} 已提交）",
            route=f"#/units/{unit_id}",
        )
        _safe_audit(conn, user, "v7_workflow_submit", project=proj["slug"], target=unit_id, detail={"comment": comment})
        return {"unit": updated, "audit": aud}

    if action in ("approve", "reject"):
        if not can_review_project(conn, user, proj):
            raise HTTPException(403, "仅管理员或授权督导可执行通过或驳回")
        new_stage = "approved" if action == "approve" else "changes_requested"
        updated = repo.update_unit(
            conn,
            unit_id,
            {"workflow_stage": new_stage, "workflow_note": comment, "workflow_by": username, "workflow_at": _now_iso()},
        )
        repo.add_review_comment(
            conn,
            unit_id,
            comment or ("审阅通过" if action == "approve" else "退回修改"),
            author_id=user.get("id"),
            author_name=username,
            action=action,
        )
        if is_conf_case:
            _safe_push_event(
                _client_ops.push_desktop_event,
                int(unit["case_owner_id"]),
                kind="review_approved" if action == "approve" else "review_rejected",
                title=f"督导{'已通过' if action == 'approve' else '已驳回'}：保密个案",
                body=f"审阅人：{username}",
                route=f"#/units/{unit_id}",
                conn=conn,
            )
        else:
            _safe_push_event(
                _client_ops.push_desktop_event_to_project_writers,
                conn,
                proj["slug"],
                kind="review_approved" if action == "approve" else "review_rejected",
                title=f"督导{'已通过' if action == 'approve' else '已驳回'}：{notify_title}",
                body=comment or f"审阅人：{username}",
                route=f"#/units/{unit_id}",
            )
        _safe_audit(conn, user, f"v7_workflow_{action}", project=proj["slug"], target=unit_id, detail={"comment": comment})
        return {"unit": updated}

    if action == "reopen":
        if unit.get("workflow_stage") == "approved":
            if not can_review_project(conn, user, proj):
                raise HTTPException(403, "已通过单元仅管理员或授权督导可重开")
        else:
            require_v7_project(conn, user, proj["id"], write=True)
        updated = repo.update_unit(
            conn,
            unit_id,
            {"workflow_stage": "draft", "workflow_note": comment, "workflow_by": username, "workflow_at": _now_iso()},
        )
        _safe_audit(conn, user, "v7_workflow_reopen", project=proj["slug"], target=unit_id, detail={"comment": comment})
        return {"unit": updated}

    raise HTTPException(400, f"不支持的流转动作：{action}")


@router.delete("/units/{unit_id}")
def api_v7_soft_delete_unit(unit_id: str, user=Depends(current_user), conn=Depends(db)):
    """软删除服务单元（移入回收站，可随时恢复）。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    deleted = repo.soft_delete_unit(conn, unit_id)
    _safe_audit(conn, user, "v7_delete_unit", project=proj["slug"], target=unit_id, detail={"title": unit.get("title")})
    return {"ok": True, "unit": deleted}


@router.post("/units/{unit_id}/restore")
def api_v7_restore_unit(unit_id: str, user=Depends(current_user), conn=Depends(db)):
    """从回收站恢复软删除的服务单元。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=True, allow_deleted=True)
    restored = repo.restore_unit(conn, unit_id)
    _safe_audit(conn, user, "v7_restore_unit", project=proj["slug"], target=unit_id, detail={"title": unit.get("title")})
    return {"ok": True, "unit": restored}


@router.delete("/units/{unit_id}/notes/{note_id}")
def api_v7_delete_unit_note(unit_id: str, note_id: str, user=Depends(current_user), conn=Depends(db)):
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    ok = repo.delete_unit_note(conn, unit_id, note_id)
    if not ok:
        raise HTTPException(404, "速记不存在")
    invalidate_v7_dashboard_cache()
    _safe_audit(conn, user, "v7_delete_unit_note", project=proj["slug"], target=f"{unit_id}:{note_id}")
    return {"ok": True}


@router.delete("/units/{unit_id}/participants/{person_id}")
def api_v7_delete_unit_participant(unit_id: str, person_id: int, user=Depends(current_user), conn=Depends(db)):
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    ok = repo.delete_unit_participant(conn, unit_id, person_id)
    if not ok:
        raise HTTPException(404, "参与人员记录不存在")
    invalidate_v7_dashboard_cache()
    _safe_audit(conn, user, "v7_delete_participant", project=proj["slug"], target=f"{unit_id}:{person_id}")
    return {"ok": True}


@router.post("/units/{unit_id}/review-comments")
def api_v7_add_review_comment(
    unit_id: str,
    body: ReviewCommentBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    rec = repo.add_review_comment(
        conn,
        unit_id,
        body.content.strip(),
        author_id=user.get("id"),
        author_name=str(user.get("real_name") or user.get("username") or ""),
        action="comment",
        deliverable_key=body.deliverable_key,
    )
    _safe_audit(conn, user, "v7_add_review_comment", project=proj["slug"], target=unit_id)
    return {"comment": rec, "review_comments": repo.list_review_comments(conn, unit_id)}


@router.post("/units/{unit_id}/deliverables/{deliverable_key}/upload")
async def api_v7_upload_unit_deliverable(
    unit_id: str,
    deliverable_key: str,
    file: UploadFile = File(...),
    slot: str = Form("primary"),
    user=Depends(current_user),
    conn=Depends(db),
):
    """显式上传服务单元交付物原件或签字扫描件（slot=primary|signed）。"""
    from pathlib import Path as _Path
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    deliverable_key = validate_unit_deliverable_key(
        str(proj.get("suite_id") or ""),
        str(unit.get("unit_kind") or "activity"),
        deliverable_key,
    )
    slot_clean = str(slot or "primary").strip().lower()
    if slot_clean not in ("primary", "signed"):
        raise HTTPException(400, "slot 仅支持 primary 或 signed")
    raw = await read_upload_bounded(file)
    if not raw:
        raise HTTPException(400, "上传文件为空")
    fname = validate_upload_extension(
        str(file.filename or ""),
        allowed=ALLOWED_DELIVERABLE_EXTS,
        label="交付物文件",
    )
    meta = {"deliverable_key": deliverable_key}
    if slot_clean == "signed":
        meta["signed_for"] = deliverable_key
    asset = blob_store.put_blob(
        conn,
        raw,
        orig_filename=fname,
        project_id=proj["id"],
        unit_id=unit_id,
        mime_type=str(file.content_type or ""),
        uploaded_by=str(user.get("username") or ""),
        extracted_meta=meta,
        blobs_root=v7_blobs_root(),
    )
    if slot_clean == "signed":
        dlv = repo.upsert_deliverable(
            conn,
            project_id=proj["id"],
            unit_id=unit_id,
            deliverable_key=deliverable_key,
            signed_asset_id=asset["id"],
        )
    else:
        dlv = repo.upsert_deliverable(
            conn,
            project_id=proj["id"],
            unit_id=unit_id,
            deliverable_key=deliverable_key,
            current_asset_id=asset["id"],
            source="manual_upload",
        )
    # 签到表 / 满意度问卷扫描件上传后自动触发识别与统计（异常防御捕获，绝不阻塞主上传）
    scan_result: dict[str, Any] | None = None
    scan_error: str | None = None
    ext = _Path(fname).suffix.lower()
    if deliverable_key in (satisfaction.SIGNIN_KEY, satisfaction.SATISFACTION_RAW_KEY) and ext in (
        ".pdf", ".jpg", ".jpeg", ".png", ".bmp", ".webp",
    ):
        username = str(user.get("username") or "")
        broot = v7_blobs_root()
        try:
            if deliverable_key == satisfaction.SIGNIN_KEY:
                scan_result = await run_in_threadpool(
                    satisfaction.scan_unit_signin,
                    conn,
                    unit_id,
                    asset_id=asset["id"],
                    apply_to_facts=True,
                    blobs_root=broot,
                    uploaded_by=username,
                )
            else:
                try:
                    llm_ov = _user_creds.resolve_agency_llm(conn=conn)
                except Exception:
                    llm_ov = None
                scan_result = await run_in_threadpool(
                    satisfaction.scan_unit_satisfaction,
                    conn,
                    unit_id,
                    asset_id=asset["id"],
                    auto_fill=True,
                    blobs_root=broot,
                    uploaded_by=username,
                    llm_cfg=llm_ov,
                )
            asset = blob_store.get_asset(conn, asset["id"]) or asset
        except Exception as exc:
            scan_error = str(exc)
            log.warning("上传后自动扫描失败 (%s/%s): %s", unit_id, deliverable_key, exc)

    invalidate_v7_dashboard_cache()
    aud = audit_engine.run_unit_audit(conn, unit_id, blobs_root=v7_blobs_root())
    _safe_audit(conn, user, "v7_upload_deliverable", project=proj["slug"], target=f"{unit_id}:{deliverable_key}", detail={"slot": slot_clean, "filename": fname})
    resp: dict[str, Any] = {
        "ok": True,
        "asset": asset,
        "deliverable": dlv,
        "facts": repo.get_unit_facts(conn, unit_id),
        "audit": aud,
    }
    if scan_result is not None:
        resp["scan_result"] = scan_result
    if scan_error:
        resp["scan_error"] = scan_error
    return resp


@router.patch("/units/{unit_id}/deliverables/{deliverable_key}/status")
def api_v7_set_unit_deliverable_status(
    unit_id: str,
    deliverable_key: str,
    body: DeliverableStatusBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """统一管理交付物是否适用（active | na），同步维护 unit.na_deliverables。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    deliverable_key = validate_unit_deliverable_key(
        str(proj.get("suite_id") or ""),
        str(unit.get("unit_kind") or "activity"),
        deliverable_key,
    )
    na_set = {str(x) for x in (unit.get("na_deliverables") or []) if str(x)}
    if body.status == "na":
        na_set.add(deliverable_key)
        dlv = repo.upsert_deliverable(
            conn,
            project_id=proj["id"],
            unit_id=unit_id,
            deliverable_key=deliverable_key,
            review_status="na",
        )
    else:
        na_set.discard(deliverable_key)
        dlv = repo.upsert_deliverable(
            conn,
            project_id=proj["id"],
            unit_id=unit_id,
            deliverable_key=deliverable_key,
            review_status="pending",
        )
    updated_unit = repo.update_unit(conn, unit_id, {"na_deliverables": sorted(na_set)})
    invalidate_v7_dashboard_cache()
    return {"ok": True, "unit": updated_unit, "deliverable": dlv}


@router.post("/units/{unit_id}/catalog")
def api_v7_generate_unit_catalog(
    unit_id: str,
    body: GenerateCatalogBody | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    """按单元标题、项目编号、社工/负责人、归档日期生成 15 项归档清单《活动目录.docx》。"""
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    b = body or GenerateCatalogBody()
    fallback_archiver = str(user.get("real_name") or user.get("username") or "")
    try:
        res = catalog.generate_unit_catalog(
            conn,
            unit_id,
            title=b.title,
            project_code=b.project_code,
            worker_names=b.worker_names,
            leader_name=b.leader_name,
            archiver=b.archiver,
            archive_date=b.archive_date,
            force=b.force,
            save_as_deliverable=b.save_as_deliverable,
            blobs_root=v7_blobs_root(),
            uploaded_by=str(user.get("username") or ""),
            fallback_archiver=fallback_archiver,
        )
    except catalog.CatalogWpsLockError as exc:
        raise HTTPException(
            409,
            {
                "code": "WPS_LOCK_CONFLICT",
                "message": str(exc),
                "current_asset_id": exc.current_asset_id,
                "current_sha256": exc.current_sha256,
            },
        ) from None
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from None

    _safe_audit(
        conn,
        user,
        "v7_generate_catalog",
        project=proj["slug"],
        target=unit_id,
        detail={
            "save_as_deliverable": bool(b.save_as_deliverable),
            "force": bool(b.force),
            "item_count": res["meta"]["item_count"],
            "archived_count": res["meta"]["archived_count"],
        },
    )
    asset = res.get("asset")
    aid = asset["id"] if isinstance(asset, dict) else None
    return {
        "ok": True,
        "unit_id": unit_id,
        "filename": res["filename"],
        "asset": asset,
        "deliverable": res.get("deliverable"),
        "meta": res["meta"],
        "download_url": f"/api/v7/units/{unit_id}/catalog",
        "asset_download_url": f"/api/v7/assets/{aid}/download" if aid else None,
        "preview_url": f"/api/v7/assets/{aid}/preview" if aid else None,
    }


@router.get(
    "/units/{unit_id}/catalog",
    response_class=Response,
    responses={
        200: {
            "description": "单元 15 项归档清单《活动目录.docx》文件流",
            "content": {
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {
                    "schema": {"type": "string", "format": "binary"}
                }
            },
        }
    },
)
def api_v7_download_unit_catalog(
    unit_id: str,
    refresh: bool = False,
    archive_date: str | None = None,
    archiver: str | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    """单独下载单元《活动目录.docx》（只读；优先返回最新未过期或人工精修定稿，否则实时生成）。"""
    _unit, proj = require_v7_unit(conn, user, unit_id, write=False)
    broot = v7_blobs_root()
    docx_mime = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

    if not refresh and not (archive_date and archive_date.strip()) and not (archiver and archiver.strip()):
        existing = repo.get_deliverable(conn, proj["id"], catalog.CATALOG_DELIVERABLE_KEY, unit_id=unit_id)
        if existing and existing.get("current_asset_id"):
            asset = blob_store.get_asset(conn, existing["current_asset_id"])
            if asset:
                facts = repo.get_unit_facts(conn, unit_id) or {}
                src = str(existing.get("source") or "")
                is_manual = src in ("wps_edited", "manual_upload")
                is_fresh = existing.get("based_on_facts_rev") == int(facts.get("facts_rev") or 1)
                if is_manual or is_fresh:
                    try:
                        path = blob_store.blob_abs_path(asset["blob_rel_path"], blobs_root=broot)
                    except ValueError:
                        path = None
                    if path is not None and path.is_file():
                        return Response(
                            content=path.read_bytes(),
                            media_type=docx_mime,
                            headers={
                                "Content-Disposition": content_disposition(catalog.CATALOG_FILENAME),
                                "ETag": f"\"{asset['sha256']}\"",
                                "X-Content-Type-Options": "nosniff",
                            },
                        )

    raw_bytes, _ctx = catalog.render_unit_catalog_docx(
        conn,
        unit_id,
        archiver=archiver,
        archive_date=archive_date,
        fallback_archiver=str(user.get("real_name") or user.get("username") or ""),
    )
    return Response(
        content=raw_bytes,
        media_type=docx_mime,
        headers={
            "Content-Disposition": content_disposition(catalog.CATALOG_FILENAME),
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get(
    "/units/{unit_id}/export-zip",
    response_class=Response,
    responses={
        200: {
            "description": "单个服务单元归档包 ZIP 文件流",
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
def api_v7_export_unit_zip(unit_id: str, user=Depends(current_user), conn=Depends(db)):
    unit, _proj = require_v7_unit(conn, user, unit_id)
    buf = BytesIO()
    meta = exporter.export_unit_zip(conn, unit_id, buf, blobs_root=v7_blobs_root())
    buf.seek(0)
    fname = f"{meta['root_name']}.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition(fname)},
    )


@router.post("/units/{unit_id}/sessions")
def api_v7_add_group_session(
    unit_id: str,
    body: AddGroupSessionBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """为连续小组动态新增一节 group_session 并同步固定组员。"""
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    try:
        res = series_and_case.add_group_session(
            conn, unit_id, title=body.title, occurred_date=body.occurred_date
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    invalidate_v7_dashboard_cache()
    _safe_audit(conn, user, "v7_add_group_session", project=proj["slug"], target=unit_id)
    return res


@router.get(
    "/units/{unit_id}/attendance-matrix",
    responses={
        200: {
            "description": "format=json 返回考勤矩阵 JSON；format=xlsx 返回 Excel 文件流",
            "content": {
                "application/json": {},
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {
                    "schema": {"type": "string", "format": "binary"}
                },
            },
        }
    },
)
def api_v7_group_attendance_matrix(
    unit_id: str,
    format: str = "json",
    user=Depends(current_user),
    conn=Depends(db),
):
    """查询或导出连续小组固定组员考勤矩阵（format=json|xlsx）。"""
    _unit, _proj = require_v7_unit(conn, user, unit_id)
    try:
        data = series_and_case.build_group_attendance_matrix(conn, unit_id)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    if str(format or "json").lower() == "xlsx":
        xlsx_bytes = series_and_case.render_group_attendance_xlsx(data)
        fname = f"{data.get('group_title') or '连续小组'}-考勤矩阵.xlsx"
        return Response(
            content=xlsx_bytes,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": content_disposition(fname)},
        )
    return data
