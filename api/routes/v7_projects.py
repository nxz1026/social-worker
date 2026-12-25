"""v7 项目空间、驾驶舱活账本与整项目验收包导出路由（/api/v7/*）。"""
from __future__ import annotations

import logging
import os
import tempfile
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import Response

from api.deps import current_user, db
from api.shared import audit as _audit_mod
from engine import markdown as _markdown
from engine import project_docx as _proj_docx
from engine import project_fields as _proj_fields
from engine import suites
from engine.v7 import audit_engine, blob_store, db as _db, exporter, ledger, repo
from .v7_common import (
    allowed_project_keys,
    can_global_write,
    content_disposition,
    require_v7_project,
    v7_blobs_root,
)

log = logging.getLogger("social-work.v7.projects")
router = APIRouter(prefix="/api/v7", tags=["v7-projects"])


def _safe_audit(conn, user, action: str, project: str = "", target: str = "", detail: dict | None = None) -> None:
    try:
        _audit_mod.audit(conn, user.get("id"), action, project=project, target=target, detail=detail or {})
    except Exception:
        pass


@router.get("/dashboard")
def api_v7_dashboard(user=Depends(current_user), conn=Depends(db)):
    """全局驾驶舱：预算活账本、指标进度、红黄灯预警与待确认收件箱事项。"""
    allowed = allowed_project_keys(user)
    projects = repo.list_projects(conn, allowed_projects=allowed, status="active")
    broot = v7_blobs_root()

    proj_cards: list[dict[str, Any]] = []
    todos: list[dict[str, Any]] = []
    recent_units: list[dict[str, Any]] = []

    for proj in projects:
        pid = proj["id"]
        led = ledger.project_ledger(conn, pid)
        units = repo.list_units(conn, pid)
        red_total = 0
        amber_total = 0
        approved_cnt = 0

        for u in units:
            if u.get("workflow_stage") == "approved":
                approved_cnt += 1
            if u.get("workflow_stage") == "changes_requested":
                todos.append({
                    "priority": "high",
                    "kind": "rejected",
                    "project_id": pid,
                    "project_name": proj.get("short_name") or proj["name"],
                    "unit_id": u["id"],
                    "title": f"督导驳回待改：{u['title']}",
                    "detail": u.get("workflow_note") or "",
                })
            elif u.get("workflow_stage") == "submitted" and user.get("role") == "admin":
                todos.append({
                    "priority": "medium",
                    "kind": "pending_review",
                    "project_id": pid,
                    "project_name": proj.get("short_name") or proj["name"],
                    "unit_id": u["id"],
                    "title": f"待督导审阅：{u['title']}",
                    "detail": u.get("code") or "",
                })

            try:
                aud = audit_engine.run_unit_audit(conn, u["id"], blobs_root=broot)
                rc = aud["summary"]["red_count"]
                ac = aud["summary"]["amber_count"]
                red_total += rc
                amber_total += ac
                if rc > 0:
                    todos.append({
                        "priority": "high",
                        "kind": "red_light",
                        "project_id": pid,
                        "project_name": proj.get("short_name") or proj["name"],
                        "unit_id": u["id"],
                        "title": f"体检红灯（{rc}项）：{u['title']}",
                        "detail": aud["red_lights"][0]["title"],
                    })
            except Exception as exc:
                log.debug("驾驶舱体检跳过 (%s): %s", u["id"], exc)

            recent_units.append({
                "id": u["id"],
                "project_id": pid,
                "project_name": proj.get("short_name") or proj["name"],
                "unit_kind": u["unit_kind"],
                "seq_no": u["seq_no"],
                "title": u["title"],
                "code": u.get("code") or "",
                "workflow_stage": u["workflow_stage"],
                "updated_at": str(u.get("updated_at") or ""),
            })

        pending_inbox = _db.fetchone_dict(
            conn,
            "SELECT COUNT(*) AS cnt FROM v7_inbox_items WHERE project_id = %s AND status = 'pending'",
            (pid,),
        )
        pending_cnt = int((pending_inbox or {}).get("cnt") or 0)
        if pending_cnt > 0:
            todos.append({
                "priority": "medium",
                "kind": "inbox_pending",
                "project_id": pid,
                "project_name": proj.get("short_name") or proj["name"],
                "unit_id": "",
                "title": f"收件箱待确认 {pending_cnt} 项",
                "detail": proj.get("name") or "",
            })

        proj_cards.append({
            **proj,
            "unit_count": len(units),
            "approved_count": approved_cnt,
            "red_count": red_total,
            "amber_count": amber_total,
            "pending_inbox_count": pending_cnt,
            "ledger": led,
        })

    prio_order = {"high": 0, "medium": 1, "low": 2}
    todos.sort(key=lambda t: prio_order.get(t["priority"], 9))
    recent_units.sort(key=lambda u: u["updated_at"], reverse=True)

    total_budget = round(sum(p["ledger"]["total_budget"] for p in proj_cards), 2)
    total_spent = round(sum(p["ledger"]["total_spent"] for p in proj_cards), 2)
    return {
        "summary": {
            "project_count": len(proj_cards),
            "unit_count": sum(p["unit_count"] for p in proj_cards),
            "approved_count": sum(p["approved_count"] for p in proj_cards),
            "todo_count": len(todos),
            "total_budget": total_budget,
            "total_spent": total_spent,
        },
        "projects": proj_cards,
        "todos": todos[:30],
        "recent_units": recent_units[:15],
    }


@router.get("/projects")
def api_v7_list_projects(
    status: str | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    allowed = allowed_project_keys(user)
    items = repo.list_projects(conn, allowed_projects=allowed, status=status)
    out: list[dict[str, Any]] = []
    for p in items:
        units = repo.list_units(conn, p["id"])
        led = ledger.project_ledger(conn, p["id"])
        out.append({
            **p,
            "unit_count": len(units),
            "approved_count": sum(1 for u in units if u.get("workflow_stage") == "approved"),
            "budget_execution_rate": led["budget_execution_rate"],
            "total_spent": led["total_spent"],
            "days_until_end": led["days_until_end"],
        })
    return {"total": len(out), "items": out}


@router.post("/projects")
def api_v7_create_project(
    body: dict[str, Any],
    user=Depends(current_user),
    conn=Depends(db),
):
    if not can_global_write(user):
        raise HTTPException(403, "无写权限（需 editor/admin 且非只读 Key）")
    name = str(body.get("name") or "").strip()
    slug = str(body.get("slug") or name).strip()
    if not slug:
        raise HTTPException(400, "项目 name/slug 不能为空")
    if repo.get_project(conn, slug) is not None:
        raise HTTPException(409, f"项目已存在：{slug}")

    proj = repo.create_project(
        conn,
        slug=slug,
        name=name or slug,
        short_name=str(body.get("short_name") or "").strip(),
        suite_id=str(body.get("suite_id") or suites.DEFAULT_SUITE_NAME).strip(),
        community=str(body.get("community") or "").strip(),
        funder=str(body.get("funder") or "").strip(),
        leader_name=str(body.get("leader_name") or "").strip(),
        worker_names=str(body.get("worker_names") or "").strip(),
        code_prefix=str(body.get("code_prefix") or "").strip(),
        period_start=str(body.get("period_start") or "").strip(),
        period_end=str(body.get("period_end") or "").strip(),
        total_budget=float(body.get("total_budget") or 0.0),
        extra_meta=body.get("extra_meta") if isinstance(body.get("extra_meta"), dict) else {},
    )
    if isinstance(body.get("budget_lines"), list):
        repo.replace_budget_lines(conn, proj["id"], body["budget_lines"])
    if isinstance(body.get("indicators"), list):
        repo.replace_indicators(conn, proj["id"], body["indicators"])

    # 非管理员建项目时自动赋予本人 write 权限（仅在 user_projects 表存在时）
    if str(user.get("role") or "") != "admin" and user.get("id") is not None:
        try:
            if _db.is_sqlite(conn):
                _db.execute(
                    conn,
                    "INSERT OR REPLACE INTO user_projects (user_id, project, access) VALUES (%s, %s, 'write')",
                    (int(user["id"]), proj["slug"]),
                )
            else:
                _db.execute(
                    conn,
                    "INSERT INTO user_projects (user_id, project, access) VALUES (%s, %s, 'write') "
                    "ON CONFLICT (user_id, project) DO UPDATE SET access = 'write'",
                    (int(user["id"]), proj["slug"]),
                )
            conn.commit()
        except Exception:
            pass

    _safe_audit(conn, user, "v7_create_project", project=proj["slug"], target=proj["id"])
    return {
        **proj,
        "budget_lines": repo.list_budget_lines(conn, proj["id"]),
        "indicators": repo.list_indicators(conn, proj["id"]),
    }


@router.post("/projects/from-docx")
async def api_v7_create_project_from_docx(
    file: UploadFile = File(...),
    suite_id: str = "",
    user=Depends(current_user),
    conn=Depends(db),
):
    """上传项目书 (.docx/.pdf/.md) 自动解析并初始化项目、指标与项目方案书交付物。"""
    if not can_global_write(user):
        raise HTTPException(403, "无写权限（需 editor/admin 且非只读 Key）")
    raw = await file.read()
    filename = Path(str(file.filename or "project.docx")).name
    suffix = Path(filename).suffix.lower() or ".docx"
    if suffix not in (".docx", ".doc", ".pdf", ".md"):
        raise HTTPException(400, f"不支持的项目书格式：{suffix}")

    fd, tmp_name = tempfile.mkstemp(prefix="sw-v7-proj-", suffix=suffix)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        tmp_path.write_bytes(raw)
        if suffix == ".md":
            md_text = raw.decode("utf-8", "ignore")
        elif suffix == ".docx":
            md_text = _markdown.docx_to_md(tmp_path)
        elif suffix == ".doc":
            md_text = _markdown.doc_to_md(tmp_path)
        else:
            md_text = _proj_docx.convert(tmp_path, lambda p: "")
        parsed = _proj_fields.markdown_to_project(md_text)
    except Exception as exc:
        raise HTTPException(400, f"解析项目书失败：{exc}") from None
    finally:
        tmp_path.unlink(missing_ok=True)

    proj_sec = parsed.get("project") if isinstance(parsed.get("project"), dict) else {}
    name = str(proj_sec.get("name") or Path(filename).stem).strip()
    slug = str(proj_sec.get("short") or name).strip()
    if repo.get_project(conn, slug) is not None:
        slug = f"{slug}-{_db.new_id('p')[-4:]}"

    proj = repo.create_project(
        conn,
        slug=slug,
        name=name,
        short_name=str(proj_sec.get("short") or name[:12]).strip(),
        suite_id=str(suite_id or suites.DEFAULT_SUITE_NAME).strip(),
        leader_name=str(((parsed.get("staff") or {}).get("leader") or {}).get("name") or ""),
        total_budget=float((parsed.get("budget") or {}).get("total") or 0.0) if isinstance(parsed.get("budget"), dict) else 0.0,
        extra_meta={"parsed_warnings": parsed.get("warnings") or []},
    )
    inds_raw = parsed.get("indicators") if isinstance(parsed.get("indicators"), list) else []
    if inds_raw:
        repo.replace_indicators(
            conn,
            proj["id"],
            [
                {
                    "name": str(it.get("name") or "").strip(),
                    "unit_kind": "activity",
                    "target_units": int(it.get("count") or 1),
                    "target_people": int(it.get("people") or 0),
                    "planned_budget": float(it.get("budget") or 0.0),
                    "sort_order": idx,
                }
                for idx, it in enumerate(inds_raw)
                if isinstance(it, dict) and str(it.get("name") or "").strip()
            ],
        )

    asset = blob_store.put_blob(
        conn,
        raw,
        orig_filename=filename,
        project_id=proj["id"],
        unit_id=None,
        uploaded_by=str(user.get("username") or ""),
        extracted_meta={"export_dir": "方案"},
        blobs_root=v7_blobs_root(),
    )
    repo.upsert_deliverable(
        conn,
        project_id=proj["id"],
        unit_id=None,
        deliverable_key="proj_plan",
        current_asset_id=asset["id"],
        source="uploaded",
    )
    _safe_audit(conn, user, "v7_create_project_from_docx", project=proj["slug"], target=proj["id"])
    return {
        "project": proj,
        "indicators": repo.list_indicators(conn, proj["id"]),
        "plan_asset_id": asset["id"],
        "warnings": parsed.get("warnings") or [],
    }


@router.get("/projects/{project_id}")
def api_v7_get_project(project_id: str, user=Depends(current_user), conn=Depends(db)):
    proj = require_v7_project(conn, user, project_id)
    pid = proj["id"]
    specs = suites.suite_project_deliverables(str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME))
    dlvs = repo.list_deliverables(conn, pid, project_level_only=True)
    dlv_map = {str(d["deliverable_key"]): d for d in dlvs}

    checklist: list[dict[str, Any]] = []
    for sp in specs:
        k = str(sp.get("key") or "")
        d = dlv_map.get(k)
        asset = blob_store.get_asset(conn, d["current_asset_id"]) if (d and d.get("current_asset_id")) else None
        checklist.append({
            **sp,
            "deliverable": d,
            "asset": asset,
            "status": "ok" if asset else ("na" if (d and d.get("review_status") == "na") else "missing"),
        })

    return {
        "project": proj,
        "budget_lines": repo.list_budget_lines(conn, pid),
        "indicators": repo.list_indicators(conn, pid),
        "project_deliverables": checklist,
        "ledger": ledger.project_ledger(conn, pid),
        "units": repo.list_units(conn, pid),
    }


@router.patch("/projects/{project_id}")
def api_v7_update_project(
    project_id: str,
    body: dict[str, Any],
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    pid = proj["id"]
    updated = repo.update_project(conn, pid, body) or proj
    if isinstance(body.get("budget_lines"), list):
        repo.replace_budget_lines(conn, pid, body["budget_lines"])
    if isinstance(body.get("indicators"), list):
        repo.replace_indicators(conn, pid, body["indicators"])
    _safe_audit(conn, user, "v7_update_project", project=updated["slug"], target=pid)
    return {
        "project": updated,
        "budget_lines": repo.list_budget_lines(conn, pid),
        "indicators": repo.list_indicators(conn, pid),
    }


@router.get("/projects/{project_id}/ledger")
def api_v7_project_ledger(project_id: str, user=Depends(current_user), conn=Depends(db)):
    proj = require_v7_project(conn, user, project_id)
    return ledger.project_ledger(conn, proj["id"])


@router.get("/projects/{project_id}/export-pack")
def api_v7_export_project_pack(project_id: str, user=Depends(current_user), conn=Depends(db)):
    proj = require_v7_project(conn, user, project_id)
    buf = BytesIO()
    exporter.export_project_zip(conn, proj["id"], buf, blobs_root=v7_blobs_root())
    buf.seek(0)
    fname = f"{proj.get('short_name') or proj['slug']}-验收包.zip"
    return Response(
        content=buf.getvalue(),
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition(fname)},
    )
