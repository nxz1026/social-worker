"""v7 多态服务单元工作台路由（单请求首屏聚合 / 事实卡 / 速记 / 参与人员 / 督导流转 / 单包导出）。"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from io import BytesIO
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response

from api.deps import current_user, db
from api.routes import client_ops as _client_ops
from api.shared import audit as _audit_mod
from engine import suites
from engine.v7 import audit_engine, blob_store, db as _db, exporter, inbox_pipeline, repo, series_and_case
from .v7_common import content_disposition, is_admin, require_v7_project, require_v7_unit, v7_blobs_root

log = logging.getLogger("social-work.v7.units")
router = APIRouter(prefix="/api/v7", tags=["v7-units"])


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _safe_push_event(fn, *args, **kwargs) -> None:
    try:
        fn(*args, **kwargs)
    except Exception as exc:
        log.warning("推送桌面通知失败 (%s): %s", getattr(fn, "__name__", fn), exc, exc_info=True)


def _safe_audit(conn, user, action: str, project: str = "", target: str = "", detail: dict | None = None) -> None:
    try:
        _audit_mod.audit(conn, user.get("id"), action, project=project, target=target, detail=detail or {})
    except Exception:
        pass


@router.get("/projects/{project_id}/units")
def api_v7_list_units(
    project_id: str,
    unit_kind: str | None = None,
    parent_unit_id: str | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id)
    units = repo.list_units(conn, proj["id"], unit_kind=unit_kind, parent_unit_id=parent_unit_id)
    out: list[dict[str, Any]] = []
    for u in units:
        facts = repo.get_unit_facts(conn, u["id"]) or {}
        out.append({
            **u,
            "occurred_date": facts.get("occurred_date") or "",
            "actual_count": facts.get("actual_count"),
            "settled_amount": facts.get("settled_amount"),
            "facts_rev": facts.get("facts_rev") or 1,
        })
    return {"total": len(out), "items": out}


@router.post("/projects/{project_id}/units")
def api_v7_create_unit(
    project_id: str,
    body: dict[str, Any],
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    pid = proj["id"]
    title = str(body.get("title") or "").strip()
    if not title:
        raise HTTPException(400, "服务单元 title 不能为空")
    unit_kind = str(body.get("unit_kind") or "activity").strip()
    if unit_kind not in repo.VALID_UNIT_KINDS:
        raise HTTPException(400, f"非法 unit_kind：{unit_kind}")

    existing = repo.list_units(conn, pid)
    default_seq = max((int(u.get("seq_no") or 0) for u in existing), default=0) + 1
    seq_no = int(body.get("seq_no") or default_seq)
    initial_facts = body.get("initial_facts") if isinstance(body.get("initial_facts"), dict) else None

    if unit_kind == "group" and int(body.get("session_count") or 0) >= 1:
        res = series_and_case.create_group_with_sessions(
            conn,
            project_id=pid,
            title=title,
            session_count=int(body.get("session_count") or 5),
            member_person_ids=body.get("member_person_ids") if isinstance(body.get("member_person_ids"), list) else None,
            seq_start=seq_no,
            indicator_id=body.get("indicator_id"),
            code_prefix=str(body.get("code") or proj.get("code_prefix") or "").strip(),
            initial_facts=initial_facts,
        )
        return res

    unit = repo.create_unit(
        conn,
        project_id=pid,
        title=title,
        unit_kind=unit_kind,
        indicator_id=body.get("indicator_id"),
        parent_unit_id=body.get("parent_unit_id"),
        seq_no=seq_no,
        session_no=body.get("session_no"),
        code=str(body.get("code") or "").strip(),
        case_person_id=body.get("case_person_id"),
        case_pseudonym=str(body.get("case_pseudonym") or "").strip(),
        initial_facts=initial_facts,
    )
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
        "audit": audit_report,
    }


@router.patch("/units/{unit_id}")
def api_v7_update_unit(
    unit_id: str,
    body: dict[str, Any],
    user=Depends(current_user),
    conn=Depends(db),
):
    require_v7_unit(conn, user, unit_id, write=True)
    updated = repo.update_unit(conn, unit_id, body)
    return {"unit": updated}


@router.patch("/units/{unit_id}/facts")
def api_v7_update_unit_facts(
    unit_id: str,
    body: dict[str, Any],
    user=Depends(current_user),
    conn=Depends(db),
):
    """局部更新事实卡（仅实质变化递增 `facts_rev`），可选同步更新费用明细与配图槽位（单事务原子提交）。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    username = str(user.get("username") or "")

    # 预先校验所有 photo_slots[*].asset_id 归属本项目，杜绝跨项目 IDOR
    slot_items = body.get("photo_slots") if isinstance(body.get("photo_slots"), list) else []
    for slt in slot_items:
        if not isinstance(slt, dict) or not slt.get("asset_id"):
            continue
        asset = blob_store.get_asset(conn, str(slt["asset_id"]))
        if asset is None or str(asset.get("project_id") or "") != str(proj["id"]):
            raise HTTPException(403, f"配图资产 {slt['asset_id']} 不属于当前项目")

    try:
        res = repo.update_unit_facts(conn, unit_id, body, updated_by=username, commit=False)
        if isinstance(body.get("expenses"), list):
            repo.replace_unit_expenses(conn, unit_id, body["expenses"], commit=False)
        for slt in slot_items:
            if not isinstance(slt, dict) or not slt.get("asset_id"):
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
    body: dict[str, Any],
    user=Depends(current_user),
    conn=Depends(db),
):
    _unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    content = str(body.get("content") or body.get("text") or "").strip()
    if not content:
        raise HTTPException(400, "速记内容不能为空")
    content = inbox_pipeline.mask_high_risk_pii(content)
    note = repo.add_unit_note(
        conn,
        unit_id,
        content,
        source=str(body.get("source") or "web"),
        author=str(user.get("username") or ""),
    )
    _safe_audit(conn, user, "v7_add_unit_note", project=proj["slug"], target=unit_id)
    return note


@router.put("/units/{unit_id}/participants")
def api_v7_put_participants(
    unit_id: str,
    body: dict[str, Any],
    user=Depends(current_user),
    conn=Depends(db),
):
    unit, _proj = require_v7_unit(conn, user, unit_id, write=True)
    items = body.get("items")
    if not isinstance(items, list):
        if body.get("person_id") is not None:
            items = [body]
        else:
            raise HTTPException(400, "需提供 person_id 或 items 数组")
    for it in items:
        if not isinstance(it, dict) or it.get("person_id") is None:
            continue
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
    return {"participants": repo.list_participants(conn, unit_id), "synced_to_sessions": synced}


@router.post("/units/{unit_id}/workflow")
def api_v7_workflow_transition(
    unit_id: str,
    body: dict[str, Any],
    user=Depends(current_user),
    conn=Depends(db),
):
    """督导审阅流转：submit（有红灯返 422 阻断，仅黄灯放行）/ approve / reject / reopen。"""
    unit, proj = require_v7_unit(conn, user, unit_id, write=True)
    action = str(body.get("action") or "").strip().lower()
    comment = str(body.get("comment") or "").strip()
    username = str(user.get("username") or "")

    if action == "submit":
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
        _safe_push_event(
            _client_ops.push_desktop_event_to_admins,
            conn,
            kind="review_submitted",
            title=f"待督导审阅：{unit['title']}",
            body=f"项目：{proj.get('short_name') or proj['slug']}（{username} 已提交）",
            route=f"#/units/{unit_id}",
        )
        _safe_audit(conn, user, "v7_workflow_submit", project=proj["slug"], target=unit_id, detail={"comment": comment})
        return {"unit": updated, "audit": aud}

    if action in ("approve", "reject"):
        if not is_admin(user):
            raise HTTPException(403, "仅管理员（督导）可执行通过或驳回")
        new_stage = "approved" if action == "approve" else "changes_requested"
        updated = repo.update_unit(
            conn,
            unit_id,
            {"workflow_stage": new_stage, "workflow_note": comment, "workflow_by": username, "workflow_at": _now_iso()},
        )
        _safe_push_event(
            _client_ops.push_desktop_event_to_project_writers,
            conn,
            proj["slug"],
            kind="review_approved" if action == "approve" else "review_rejected",
            title=f"督导{'已通过' if action == 'approve' else '已驳回'}：{unit['title']}",
            body=comment or f"审阅人：{username}",
            route=f"#/units/{unit_id}",
        )
        _safe_audit(conn, user, f"v7_workflow_{action}", project=proj["slug"], target=unit_id, detail={"comment": comment})
        return {"unit": updated}

    if action == "reopen":
        updated = repo.update_unit(
            conn,
            unit_id,
            {"workflow_stage": "draft", "workflow_note": comment, "workflow_by": username, "workflow_at": _now_iso()},
        )
        return {"unit": updated}

    raise HTTPException(400, f"不支持的流转动作：{action}")


@router.get("/units/{unit_id}/export-zip")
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
