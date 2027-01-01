"""v7 项目空间、驾驶舱活账本与整项目验收包导出路由（/api/v7/*）。"""
from __future__ import annotations

import logging
import os
import tempfile
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, Response

from api import db as _api_db, state as api_state
from api.deps import current_user, db
from engine import activities as _activities
from engine import markdown as _markdown
from engine import project_docx as _proj_docx
from engine import project_fields as _proj_fields
from engine import suites
from engine.v7 import audit_engine, blob_store, db as _db, exporter, ledger, repo
from .v7_common import (
    ALLOWED_DELIVERABLE_EXTS,
    allowed_project_keys,
    can_access_unit,
    can_global_write,
    can_review_project,
    content_disposition,
    finish_v7_write,
    get_v7_dashboard_cache,
    get_v7_dashboard_cache_epoch,
    invalidate_v7_dashboard_cache,
    is_admin,
    read_upload_bounded,
    require_v7_project,
    set_v7_dashboard_cache,
    v7_blobs_root,
    validate_project_deliverable_key,
    validate_upload_extension,
)
from .v7_schemas import (
    BatchWorkflowBody,
    CreateProjectBody,
    CreateProjectExpenseBody,
    DeliverableStatusBody,
    ExportPackJobBody,
    StageReportBody,
    UpdateProjectBody,
    UpdateProjectExpenseBody,
)

log = logging.getLogger("social-work.v7.projects")
router = APIRouter(prefix="/api/v7", tags=["v7-projects"])

from engine.v7.async_jobs import DiskJobStore


_EXPORT_JOBS_DIR: Path | None = None


def _export_jobs_dir() -> Path:
    d = Path(_EXPORT_JOBS_DIR) if _EXPORT_JOBS_DIR is not None else (Path(api_state.ROOT) / "var" / "export_jobs")
    d.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _safe_float(val: Any, default: float = 0.0) -> float:
    if val in (None, ""):
        return default
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _require_project_invoice_asset(conn: Any, user: dict[str, Any], proj: dict[str, Any], asset_id: str | None) -> None:
    aid = str(asset_id or "").strip()
    if not aid:
        return
    asset = blob_store.get_asset(conn, aid)
    if asset is None or str(asset.get("project_id") or "") != str(proj["id"]):
        raise HTTPException(403, f"发票资产 {aid} 不属于当前项目")
    uid = asset.get("unit_id")
    if uid:
        u = repo.get_unit(conn, str(uid))
        if u and not can_access_unit(conn, user, u, proj):
            raise HTTPException(403, "无权引用保密个案的发票资产")


_EXPORT_STORE = DiskJobStore(
    dir_resolver=_export_jobs_dir,
    artifact_ext=".zip",
    ttl_sec=3600.0,
    max_workers=2,
    thread_prefix="export-job",
    running_timeout_sec=900.0,
    timeout_status="failed",
    timeout_patch={"error": "导出任务执行超时或服务已重启，请重新导出"},
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _cleanup_expired_export_jobs() -> None:
    _EXPORT_STORE.cleanup_expired()


def _open_export_conn():
    """后台导出线程独立连接工厂（避免跨线程复用请求级 conn）。"""
    dsn = api_state.PG_DSN
    conn = _api_db.checkout_conn(dsn)
    return conn, lambda: _api_db.return_conn(dsn, conn)


def _run_export_job(
    job_id: str,
    project_id: str,
    initial_meta: dict[str, Any],
    blobs_root: Path,
    *,
    date_start: str | None = None,
    date_end: str | None = None,
    unit_ids: list[str] | None = None,
) -> None:
    out_path = _EXPORT_STORE.artifact_path(job_id)
    meta = dict(initial_meta)
    meta["status"] = "running"
    _EXPORT_STORE.write_meta(job_id, meta)

    tmp_path = out_path.with_suffix(".zip.part")
    conn = None
    release = None
    try:
        conn, release = _open_export_conn()
        with tmp_path.open("wb") as fh:
            exporter.export_project_zip(
                conn,
                project_id,
                fh,
                blobs_root=blobs_root,
                date_start=date_start,
                date_end=date_end,
                unit_ids=unit_ids,
            )
        size = _EXPORT_STORE.replace_artifact(tmp_path, job_id)
        meta.update({"status": "ready", "size_bytes": size, "finished_at": _now_iso()})
        _EXPORT_STORE.write_meta(job_id, meta)
    except Exception as exc:
        log.warning("异步导出项目包失败 (%s): %s", job_id, exc)
        tmp_path.unlink(missing_ok=True)
        meta.update({"status": "failed", "error": str(exc), "finished_at": _now_iso()})
        _EXPORT_STORE.write_meta(job_id, meta)
    finally:
        if release is not None:
            try:
                release()
            except Exception:
                pass


def _public_export_job(info: dict[str, Any]) -> dict[str, Any]:
    pid = str(info.get("project_id") or "")
    jid = str(info.get("job_id") or "")
    return {
        "job_id": jid,
        "project_id": pid,
        "status": str(info.get("status") or ""),
        "filename": str(info.get("filename") or ""),
        "size_bytes": int(info.get("size_bytes") or 0),
        "error": str(info.get("error") or ""),
        "created_at": str(info.get("created_at") or ""),
        "finished_at": str(info.get("finished_at") or ""),
        "download_url": f"/api/v7/projects/{pid}/export-pack/jobs/{jid}/download",
    }


def _safe_audit(
    conn,
    user,
    action: str,
    project: str = "",
    target: str = "",
    detail: dict | None = None,
    *,
    request: Request | None = None,
) -> None:
    finish_v7_write(conn, user, action, project=project, target=target, detail=detail, request=request)


def _project_has_proposal(conn: Any, project_id: str) -> bool:
    row = _db.fetchone_dict(
        conn,
        """
        SELECT current_asset_id FROM v7_deliverables
        WHERE project_id = %s AND unit_id IS NULL AND deliverable_key = 'proj_plan'
        LIMIT 1
        """,
        (project_id,),
    )
    return bool(row and row.get("current_asset_id"))


def _grant_creator_write(conn: Any, user: dict[str, Any], slug: str) -> None:
    """非管理员创建项目时赋予 write 权限；PG 下先探表防 InFailedSqlTransaction。"""
    if str(user.get("role") or "") == "admin" or user.get("id") is None:
        return
    if _db.is_sqlite(conn):
        chk = _db.fetchone_dict(conn, "SELECT name FROM sqlite_master WHERE type='table' AND name='user_projects'")
        if not chk:
            return
        _db.execute_write(
            conn,
            "INSERT OR REPLACE INTO user_projects (user_id, project, access) VALUES (%s, %s, 'write')",
            (int(user["id"]), slug),
        )
    else:
        chk = _db.fetchone_dict(conn, "SELECT to_regclass('public.user_projects') AS tbl")
        if not chk or not chk.get("tbl"):
            return
        _db.execute_write(
            conn,
            "INSERT INTO user_projects (user_id, project, access) VALUES (%s, %s, 'write') "
            "ON CONFLICT (user_id, project) DO UPDATE SET access = 'write'",
            (int(user["id"]), slug),
        )
    conn.commit()


def _parse_proposal_bytes(raw: bytes, filename: str) -> tuple[dict[str, Any], list[str]]:
    suffix = Path(filename).suffix.lower() or ".docx"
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
        elif suffix == ".pdf":
            try:
                import pymupdf

                pdf_doc = pymupdf.open(str(tmp_path))
                try:
                    page_count = int(pdf_doc.page_count)
                finally:
                    pdf_doc.close()
                if page_count <= 0:
                    raise ValueError("PDF 文件不包含有效页面")
            except ValueError:
                raise
            except Exception as exc:
                raise ValueError(f"PDF 文件损坏或无法解析，请重新导出后上传（{exc}）") from exc
            md_text = _proj_docx.convert(tmp_path, lambda p: "")
        else:
            md_text = _proj_docx.convert(tmp_path, lambda p: "")
        if not str(md_text or "").strip():
            raise ValueError("申报书内容为空或无法解析，请检查文件是否损坏")
        res = _proj_fields.markdown_to_project(md_text)
        if isinstance(res, tuple) and len(res) == 2:
            return res[0] if isinstance(res[0], dict) else {}, list(res[1] or [])
        if isinstance(res, dict):
            return res, list(res.get("warnings") or [])
        return {}, []
    finally:
        tmp_path.unlink(missing_ok=True)


def _apply_proposal_to_project(
    conn: Any,
    proj: dict[str, Any],
    raw: bytes,
    filename: str,
    *,
    parsed: dict[str, Any],
    warnings: list[str],
    uploaded_by: str,
    overwrite_meta: bool = False,
) -> dict[str, Any]:
    """将解析后的项目书写入交付物 `proj_plan`、同步量化指标并自动拆分为活动单元（幂等不重拆）。"""
    pid = proj["id"]
    proj_sec = parsed.get("project") if isinstance(parsed.get("project"), dict) else {}
    period = proj_sec.get("period") if isinstance(proj_sec.get("period"), dict) else {}
    parties = parsed.get("parties") if isinstance(parsed.get("parties"), dict) else {}
    funder_sec = parties.get("funder") if isinstance(parties.get("funder"), dict) else {}
    staff = parsed.get("staff") if isinstance(parsed.get("staff"), dict) else {}
    leader_sec = staff.get("leader") if isinstance(staff.get("leader"), dict) else {}
    budget_sec = parsed.get("budget") if isinstance(parsed.get("budget"), dict) else {}

    meta_patch: dict[str, Any] = {}
    if (overwrite_meta or not proj.get("name")) and proj_sec.get("name"):
        meta_patch["name"] = str(proj_sec["name"]).strip()
    if (overwrite_meta or not proj.get("period_start")) and period.get("start"):
        meta_patch["period_start"] = str(period["start"]).strip()
    if (overwrite_meta or not proj.get("period_end")) and period.get("end"):
        meta_patch["period_end"] = str(period["end"]).strip()
    if (overwrite_meta or not proj.get("funder")) and funder_sec.get("name"):
        meta_patch["funder"] = str(funder_sec["name"]).strip()
    if (overwrite_meta or not proj.get("leader_name")) and leader_sec.get("name"):
        meta_patch["leader_name"] = str(leader_sec["name"]).strip()
    if (overwrite_meta or not float(proj.get("total_budget") or 0)) and budget_sec.get("total"):
        try:
            meta_patch["total_budget"] = float(budget_sec["total"])
        except (TypeError, ValueError):
            pass
    if warnings:
        extra = dict(proj.get("extra_meta") or {})
        extra["parsed_warnings"] = warnings
        meta_patch["extra_meta"] = extra
    if meta_patch:
        proj = repo.update_project(conn, pid, meta_patch) or proj

    # 同步解析预算科目明细写入 v7_project_budget_lines
    blines_raw = budget_sec.get("items") or budget_sec.get("lines") or parsed.get("budget_lines") or []
    if isinstance(blines_raw, list) and blines_raw:
        clean_blines: list[dict[str, Any]] = []
        for idx, b in enumerate(blines_raw):
            if not isinstance(b, dict):
                continue
            cat = str(b.get("category") or b.get("name") or "").strip()
            if not cat:
                continue
            try:
                amt = float(b.get("planned_amount") if b.get("planned_amount") is not None else (b.get("amount") or 0.0))
            except (TypeError, ValueError):
                amt = 0.0
            clean_blines.append({"category": cat, "planned_amount": amt, "sort_order": idx})
        if clean_blines:
            repo.replace_budget_lines(conn, pid, clean_blines)

    # 替换量化指标并按指标自动拆分活动单元
    inds_raw = parsed.get("indicators") if isinstance(parsed.get("indicators"), list) else []
    saved_inds: list[dict[str, Any]] = []
    if inds_raw:
        saved_inds = repo.replace_indicators(
            conn,
            pid,
            [
                {
                    "name": str(it.get("name") or "").strip(),
                    "unit_kind": "activity",
                    "target_units": int(it.get("count") or 1) if str(it.get("count") or "").isdigit() else 1,
                    "target_people": int(it.get("people") or 0) if str(it.get("people") or "").isdigit() else 0,
                    "planned_budget": float(it.get("budget") or 0.0) if it.get("budget") not in (None, "") else 0.0,
                    "sort_order": idx,
                }
                for idx, it in enumerate(inds_raw)
                if isinstance(it, dict) and str(it.get("name") or "").strip()
            ],
        )
    ind_id_by_name = {str(i["name"]).strip(): i["id"] for i in saved_inds if i.get("name")}

    existing_units = repo.list_units(conn, pid)
    existing_keys = {
        str(u.get("legacy_dirname") or "").strip() for u in existing_units if u.get("legacy_dirname")
    } | {
        str(u.get("title") or "").strip() for u in existing_units if u.get("title")
    }
    next_seq = max((int(u.get("seq_no") or 0) for u in existing_units), default=0) + 1
    planned_acts = _activities.plan_activities({"indicators": inds_raw}) if inds_raw else []
    created_units: list[dict[str, Any]] = []
    for act in planned_acts:
        ind_name = str(act.get("indicator_name") or "").strip()
        dirname = str(act.get("dirname") or "").strip()
        title = ind_name or dirname
        if not title:
            continue
        if dirname in existing_keys or title in existing_keys:
            continue
        act_budget = float(act.get("activity_budget") or 0.0)
        unit = repo.create_unit(
            conn,
            project_id=pid,
            title=title,
            unit_kind="activity",
            indicator_id=ind_id_by_name.get(ind_name),
            seq_no=int(act.get("seq") or next_seq),
            legacy_dirname=dirname,
            initial_facts={"planned_budget": act_budget} if act_budget > 0 else None,
        )
        created_units.append(unit)
        existing_keys.add(dirname)
        existing_keys.add(title)
        next_seq = max(next_seq, int(unit.get("seq_no") or 0) + 1)

    asset = blob_store.put_blob(
        conn,
        raw,
        orig_filename=filename,
        project_id=pid,
        unit_id=None,
        uploaded_by=uploaded_by,
        extracted_meta={"export_dir": "方案", "deliverable_key": "proj_plan"},
        blobs_root=v7_blobs_root(),
    )
    repo.upsert_deliverable(
        conn,
        project_id=pid,
        unit_id=None,
        deliverable_key="proj_plan",
        current_asset_id=asset["id"],
        source="uploaded",
    )
    return {
        "project": proj,
        "indicators": saved_inds,
        "created_units": created_units,
        "plan_asset_id": asset["id"],
        "warnings": warnings,
        "has_proposal_doc": True,
    }


@router.get("/dashboard")
def api_v7_dashboard(user=Depends(current_user), conn=Depends(db)):
    """全局驾驶舱：预算活账本、指标进度、红黄灯预警与待确认收件箱事项（30s TTL 短缓存，写操作即刻失效）。"""
    allowed = allowed_project_keys(user)
    cache_key = (
        user.get("id"),
        str(user.get("role") or ""),
        None if allowed is None else tuple(sorted(allowed)),
    )
    cached = get_v7_dashboard_cache(cache_key)
    if cached is not None:
        return cached
    cache_epoch = get_v7_dashboard_cache_epoch()
    projects = repo.list_projects(conn, allowed_projects=allowed, status="active")
    broot = v7_blobs_root()
    # 预加载全库轻量照片查重索引 + 驾驶舱关闭 docx 解压解析（消除 O(N^2) 与重 IO 风暴）
    photo_index = blob_store.load_photo_index(conn)

    proj_cards: list[dict[str, Any]] = []
    todos: list[dict[str, Any]] = []
    recent_units: list[dict[str, Any]] = []

    for proj in projects:
        pid = proj["id"]
        led = ledger.project_ledger(conn, pid)
        units = [u for u in repo.list_units(conn, pid) if can_access_unit(conn, user, u, proj)]
        has_proposal = _project_has_proposal(conn, pid)
        if not has_proposal:
            todos.append({
                "priority": "high",
                "kind": "missing_proposal",
                "project_id": pid,
                "project_name": proj.get("short_name") or proj["name"],
                "unit_id": "",
                "title": f"缺少项目书：{proj.get('short_name') or proj['name']}",
                "detail": "请上传项目申报书（.docx/.pdf/.md），系统将自动解析指标并拆分活动清单。",
            })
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
            elif u.get("workflow_stage") == "submitted" and (user.get("role") in ("admin", "supervisor")):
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
                cached_aud = repo.parse_unit_audit_summary(u)
                if cached_aud and "red_count" in cached_aud:
                    rc = int(cached_aud.get("red_count") or 0)
                    ac = int(cached_aud.get("amber_count") or 0)
                    top_red = str(cached_aud.get("top_red") or "存在红灯待核对")
                else:
                    aud = audit_engine.run_unit_audit(
                        conn,
                        u["id"],
                        blobs_root=broot,
                        include_docx_scan=False,
                        preloaded_photos=photo_index,
                    )
                    rc = aud["summary"]["red_count"]
                    ac = aud["summary"]["amber_count"]
                    top_red = aud["red_lights"][0]["title"] if aud["red_lights"] else ""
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
                        "detail": top_red,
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
            "has_proposal_doc": has_proposal,
            "proposal_warning": "" if has_proposal else "尚未上传项目书，请尽快上传以自动解析指标并拆分活动",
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
    payload = {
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
    set_v7_dashboard_cache(cache_key, payload, expected_epoch=cache_epoch)
    return payload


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
        units = [u for u in repo.list_units(conn, p["id"]) if can_access_unit(conn, user, u, p)]
        led = ledger.project_ledger(conn, p["id"])
        has_proposal = _project_has_proposal(conn, p["id"])
        out.append({
            **p,
            "has_proposal_doc": has_proposal,
            "proposal_warning": "" if has_proposal else "尚未上传项目书，请尽快上传以自动解析指标并拆分活动",
            "unit_count": len(units),
            "approved_count": sum(1 for u in units if u.get("workflow_stage") == "approved"),
            "budget_execution_rate": led["budget_execution_rate"],
            "total_spent": led["total_spent"],
            "days_until_end": led["days_until_end"],
        })
    return {"total": len(out), "items": out}


@router.post("/projects")
def api_v7_create_project(
    body: CreateProjectBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    if not can_global_write(user):
        raise HTTPException(403, "无写权限（需 editor/admin 且非只读 Key）")
    name = body.name.strip()
    slug = str(body.slug or name).strip()
    if not slug:
        raise HTTPException(400, "项目 name/slug 不能为空")
    if repo.get_project(conn, slug) is not None:
        raise HTTPException(409, f"项目已存在：{slug}")

    proj = repo.create_project(
        conn,
        slug=slug,
        name=name or slug,
        short_name=body.short_name.strip(),
        suite_id=str(body.suite_id or suites.DEFAULT_SUITE_NAME).strip(),
        community=body.community.strip(),
        funder=body.funder.strip(),
        leader_name=body.leader_name.strip(),
        worker_names=body.worker_names.strip(),
        code_prefix=body.code_prefix.strip(),
        period_start=body.period_start.strip(),
        period_end=body.period_end.strip(),
        total_budget=float(body.total_budget or 0.0),
        extra_meta=body.extra_meta,
    )
    if body.budget_lines:
        repo.replace_budget_lines(conn, proj["id"], body.budget_lines)
    if body.indicators:
        repo.replace_indicators(conn, proj["id"], body.indicators)

    _grant_creator_write(conn, user, proj["slug"])
    invalidate_v7_dashboard_cache()
    _safe_audit(conn, user, "v7_create_project", project=proj["slug"], target=proj["id"])
    return {
        **proj,
        "has_proposal_doc": False,
        "proposal_warning": "尚未上传项目书，请尽快上传以自动解析指标并拆分活动",
        "budget_lines": repo.list_budget_lines(conn, proj["id"]),
        "indicators": repo.list_indicators(conn, proj["id"]),
    }


@router.post("/projects/parse-proposal")
async def api_v7_parse_proposal_preview(
    file: UploadFile = File(...),
    user=Depends(current_user),
):
    """无状态预览解析项目申报书（0 写库），供建项前人工核对。"""
    if not can_global_write(user):
        raise HTTPException(403, "无写权限（需 editor/supervisor/admin 且非只读 Key）")
    raw = await read_upload_bounded(file)
    if not raw:
        raise HTTPException(400, "项目书文件为空")
    filename = Path(str(file.filename or "project.docx")).name
    suffix = Path(filename).suffix.lower() or ".docx"
    if suffix not in (".docx", ".doc", ".pdf", ".md"):
        raise HTTPException(400, f"不支持的项目书格式：{suffix}")
    try:
        parsed, warnings = await run_in_threadpool(_parse_proposal_bytes, raw, filename)
    except Exception as exc:
        raise HTTPException(400, f"解析项目书失败：{exc}") from None
    proj_sec = parsed.get("project") if isinstance(parsed.get("project"), dict) else {}
    period = proj_sec.get("period") if isinstance(proj_sec.get("period"), dict) else {}
    parties = parsed.get("parties") if isinstance(parsed.get("parties"), dict) else {}
    funder_sec = parties.get("funder") if isinstance(parties.get("funder"), dict) else {}
    staff = parsed.get("staff") if isinstance(parsed.get("staff"), dict) else {}
    leader_sec = staff.get("leader") if isinstance(staff.get("leader"), dict) else {}
    budget_sec = parsed.get("budget") if isinstance(parsed.get("budget"), dict) else {}
    inds_raw = parsed.get("indicators") if isinstance(parsed.get("indicators"), list) else []
    blines_raw = budget_sec.get("items") or budget_sec.get("lines") or parsed.get("budget_lines") or []
    planned_acts = _activities.plan_activities({"indicators": inds_raw}) if inds_raw else []
    return {
        "filename": filename,
        "meta": {
            "name": str(proj_sec.get("name") or Path(filename).stem).strip(),
            "short_name": str(proj_sec.get("short") or "").strip(),
            "funder": str(funder_sec.get("name") or "").strip(),
            "leader_name": str(leader_sec.get("name") or "").strip(),
            "period_start": str(period.get("start") or "").strip(),
            "period_end": str(period.get("end") or "").strip(),
            "total_budget": _safe_float(budget_sec.get("total")),
        },
        "budget_lines": blines_raw if isinstance(blines_raw, list) else [],
        "indicators": inds_raw,
        "suggested_units": [
            {
                "title": str(a.get("indicator_name") or a.get("dirname") or "").strip(),
                "seq_no": a.get("seq"),
                "planned_budget": _safe_float(a.get("activity_budget")),
                "unit_kind": "activity",
            }
            for a in planned_acts
            if str(a.get("indicator_name") or a.get("dirname") or "").strip()
        ],
        "warnings": warnings,
    }


@router.post("/projects/from-docx")
async def api_v7_create_project_from_docx(
    request: Request,
    file: UploadFile = File(...),
    suite_id: str = "",
    user=Depends(current_user),
    conn=Depends(db),
):
    """上传项目书 (.docx/.doc/.pdf/.md) 自动解析并初始化项目、指标、项目书交付物与拆分后的活动单元。"""
    if not can_global_write(user):
        raise HTTPException(403, "无写权限（需 editor/admin 且非只读 Key）")
    raw = await read_upload_bounded(file)
    if not raw:
        raise HTTPException(400, "项目书文件为空")
    filename = Path(str(file.filename or "project.docx")).name
    suffix = Path(filename).suffix.lower() or ".docx"
    if suffix not in (".docx", ".doc", ".pdf", ".md"):
        raise HTTPException(400, f"不支持的项目书格式：{suffix}")

    try:
        parsed, parse_warnings = await run_in_threadpool(_parse_proposal_bytes, raw, filename)
    except Exception as exc:
        raise HTTPException(400, f"解析项目书失败：{exc}") from None

    proj_sec = parsed.get("project") if isinstance(parsed.get("project"), dict) else {}
    period = proj_sec.get("period") if isinstance(proj_sec.get("period"), dict) else {}
    parties = parsed.get("parties") if isinstance(parsed.get("parties"), dict) else {}
    funder_sec = parties.get("funder") if isinstance(parties.get("funder"), dict) else {}
    staff = parsed.get("staff") if isinstance(parsed.get("staff"), dict) else {}
    leader_sec = staff.get("leader") if isinstance(staff.get("leader"), dict) else {}
    budget_sec = parsed.get("budget") if isinstance(parsed.get("budget"), dict) else {}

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
        funder=str(funder_sec.get("name") or "").strip(),
        leader_name=str(leader_sec.get("name") or "").strip(),
        period_start=str(period.get("start") or "").strip(),
        period_end=str(period.get("end") or "").strip(),
        total_budget=_safe_float(budget_sec.get("total")),
        extra_meta={"parsed_warnings": parse_warnings},
    )
    _grant_creator_write(conn, user, proj["slug"])
    applied = await run_in_threadpool(
        _apply_proposal_to_project,
        conn,
        proj,
        raw,
        filename,
        parsed=parsed,
        warnings=parse_warnings,
        uploaded_by=str(user.get("username") or ""),
        overwrite_meta=False,
    )
    invalidate_v7_dashboard_cache()
    _safe_audit(
        conn,
        user,
        "v7_create_project_from_docx",
        project=proj["slug"],
        target=proj["id"],
        detail={"units_created": len(applied["created_units"]), "indicators": len(applied["indicators"])},
        request=request,
    )
    return {
        "project": {**applied["project"], "has_proposal_doc": True, "proposal_warning": ""},
        "indicators": applied["indicators"],
        "created_units": applied["created_units"],
        "plan_asset_id": applied["plan_asset_id"],
        "warnings": applied["warnings"],
    }


@router.post("/projects/{project_id}/proposal")
async def api_v7_upload_project_proposal(
    project_id: str,
    request: Request,
    file: UploadFile = File(...),
    user=Depends(current_user),
    conn=Depends(db),
):
    """为已有项目补传项目书（.docx/.doc/.pdf/.md），自动解析指标并拆分活动单元。"""
    proj = require_v7_project(conn, user, project_id, write=True)
    raw = await read_upload_bounded(file)
    if not raw:
        raise HTTPException(400, "项目书文件为空")
    filename = Path(str(file.filename or "project.docx")).name
    suffix = Path(filename).suffix.lower() or ".docx"
    if suffix not in (".docx", ".doc", ".pdf", ".md"):
        raise HTTPException(400, f"不支持的项目书格式：{suffix}")

    try:
        parsed, parse_warnings = await run_in_threadpool(_parse_proposal_bytes, raw, filename)
    except Exception as exc:
        raise HTTPException(400, f"解析项目书失败：{exc}") from None

    applied = await run_in_threadpool(
        _apply_proposal_to_project,
        conn,
        proj,
        raw,
        filename,
        parsed=parsed,
        warnings=parse_warnings,
        uploaded_by=str(user.get("username") or ""),
        overwrite_meta=False,
    )
    invalidate_v7_dashboard_cache()
    _safe_audit(
        conn,
        user,
        "v7_upload_project_proposal",
        project=proj["slug"],
        target=proj["id"],
        detail={"units_created": len(applied["created_units"]), "indicators": len(applied["indicators"])},
        request=request,
    )
    return {
        "project": {**applied["project"], "has_proposal_doc": True, "proposal_warning": ""},
        "indicators": applied["indicators"],
        "created_units": applied["created_units"],
        "plan_asset_id": applied["plan_asset_id"],
        "warnings": applied["warnings"],
    }


@router.delete("/projects/{project_id}")
def api_v7_delete_project(
    project_id: str,
    request: Request,
    user=Depends(current_user),
    conn=Depends(db),
):
    """管理员删除项目及其级联 v7 数据（含资产元数据行）。"""
    proj = require_v7_project(conn, user, project_id, write=True)
    if not is_admin(user):
        raise HTTPException(403, "仅管理员可删除项目")
    pid = proj["id"]
    slug = proj["slug"]
    repo.delete_project(conn, pid, blobs_root=v7_blobs_root())
    _EXPORT_STORE.purge_by_project(pid)
    try:
        from engine.v7 import ppt_jobs
        ppt_jobs.purge_project_ppt_jobs(pid)
    except Exception as exc:
        log.debug("清理项目 PPT 任务跳过 (%s): %s", pid, exc)
    invalidate_v7_dashboard_cache()
    _safe_audit(conn, user, "v7_delete_project", project=slug, target=pid, request=request)
    return {"ok": True, "deleted_id": pid, "slug": slug}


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

    has_proposal = _project_has_proposal(conn, pid)
    return {
        "project": {
            **proj,
            "has_proposal_doc": has_proposal,
            "proposal_warning": "" if has_proposal else "尚未上传项目书，请尽快上传以自动解析指标并拆分活动",
        },
        "budget_lines": repo.list_budget_lines(conn, pid),
        "indicators": repo.list_indicators(conn, pid),
        "project_deliverables": checklist,
        "ledger": ledger.project_ledger(conn, pid),
        "units": [u for u in repo.list_units(conn, pid) if can_access_unit(conn, user, u, proj)],
    }


@router.patch("/projects/{project_id}")
def api_v7_update_project(
    project_id: str,
    body: UpdateProjectBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    pid = proj["id"]
    patch = body.model_dump(exclude_unset=True)
    updated = repo.update_project(conn, pid, patch) or proj
    if body.budget_lines is not None:
        repo.replace_budget_lines(conn, pid, body.budget_lines)
    if body.indicators is not None:
        repo.replace_indicators(conn, pid, body.indicators)
    invalidate_v7_dashboard_cache()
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


@router.post("/projects/{project_id}/export-pack/jobs", status_code=202)
def api_v7_create_export_pack_job(
    project_id: str,
    body: ExportPackJobBody | None = None,
    user=Depends(current_user),
    conn=Depends(db),
):
    """创建整项目/阶段验收包异步导出任务（支持 date_start/date_end/unit_ids 过滤，自动隔离保密个案）。"""
    proj = require_v7_project(conn, user, project_id)
    b = body or ExportPackJobBody()
    all_units = repo.list_units(conn, proj["id"])
    has_restricted = any(not can_access_unit(conn, user, u, proj) for u in all_units)
    eff_unit_ids: list[str] | None = b.unit_ids
    if b.unit_ids is not None:
        unit_map = {str(u["id"]): u for u in all_units}
        eff_unit_ids = []
        missing_ids: list[str] = []
        for uid in b.unit_ids:
            u = unit_map.get(str(uid))
            if u is None:
                missing_ids.append(str(uid))
                continue
            if not can_access_unit(conn, user, u, proj):
                raise HTTPException(403, f"无权导出保密个案：{uid}")
            eff_unit_ids.append(str(uid))
        if missing_ids:
            raise HTTPException(400, f"包含不存在或不属于当前项目的服务单元：{', '.join(missing_ids[:5])}")
    elif has_restricted:
        eff_unit_ids = [str(u["id"]) for u in all_units if can_access_unit(conn, user, u, proj)]
    job_id = _db.new_id("exp")
    tag = f"-{b.date_start or ''}_{b.date_end or ''}" if (b.date_start or b.date_end) else ""
    fname = f"{proj.get('short_name') or proj['slug']}{tag}-验收包.zip"
    info: dict[str, Any] = {
        "job_id": job_id,
        "project_id": proj["id"],
        "status": "queued",
        "filename": fname,
        "size_bytes": 0,
        "error": "",
        "created_at": _now_iso(),
        "finished_at": "",
    }
    broot = v7_blobs_root()
    snapshot = _EXPORT_STORE.submit(
        job_id,
        info,
        lambda: _run_export_job(
            job_id, proj["id"], info, broot,
            date_start=b.date_start, date_end=b.date_end, unit_ids=eff_unit_ids,
        ),
    )
    return _public_export_job(snapshot)


@router.post("/projects/{project_id}/units/batch-workflow")
def api_v7_batch_workflow(
    project_id: str,
    body: BatchWorkflowBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """批量提交 / 批量审阅通过或驳回服务单元。"""
    action = body.action
    if action in ("approve", "reject"):
        proj = require_v7_project(conn, user, project_id, write=False)
        if not can_review_project(conn, user, proj):
            raise HTTPException(403, "仅管理员或授权督导可执行批量通过或驳回")
    else:
        proj = require_v7_project(conn, user, project_id, write=True)
    comment = body.comment.strip()
    username = str(user.get("username") or "")
    succeeded: list[str] = []
    failed: list[dict[str, str]] = []
    for uid in body.unit_ids:
        u = repo.get_unit(conn, uid)
        if not u or u.get("project_id") != proj["id"] or u.get("deleted_at"):
            failed.append({"unit_id": uid, "error": "单元不存在或不属于该项目"})
            continue
        if not can_access_unit(conn, user, u, proj):
            failed.append({"unit_id": uid, "error": "无权操作保密个案"})
            continue
        if action == "submit":
            aud = audit_engine.run_unit_audit(conn, uid, blobs_root=v7_blobs_root())
            if not aud["can_submit_review"]:
                failed.append({"unit_id": uid, "error": f"存在 {len(aud['red_lights'])} 项红灯"})
                continue
            repo.update_unit(conn, uid, {"workflow_stage": "submitted", "workflow_note": comment, "workflow_by": username, "workflow_at": _now_iso()})
        elif action in ("approve", "reject"):
            st = "approved" if action == "approve" else "changes_requested"
            repo.update_unit(conn, uid, {"workflow_stage": st, "workflow_note": comment, "workflow_by": username, "workflow_at": _now_iso()})
            repo.add_review_comment(
                conn, uid, comment or ("批量审阅通过" if action == "approve" else "批量退回修改"),
                author_id=user.get("id"), author_name=username, action=action,
            )
        else:
            if u.get("workflow_stage") == "approved" and not can_review_project(conn, user, proj):
                failed.append({"unit_id": uid, "error": "已通过单元仅管理员或授权督导可重开"})
                continue
            repo.update_unit(conn, uid, {"workflow_stage": "draft", "workflow_note": comment, "workflow_by": username, "workflow_at": _now_iso()})
        succeeded.append(uid)
    _safe_audit(conn, user, f"v7_batch_workflow_{action}", project=proj["slug"], target=proj["id"], detail={"count": len(succeeded)})
    return {"succeeded": succeeded, "failed": failed}


# ---------- 项目级 19 项迎检档案读写 ----------
@router.post("/projects/{project_id}/deliverables/{deliverable_key}/upload")
async def api_v7_upload_project_deliverable(
    project_id: str,
    deliverable_key: str,
    file: UploadFile = File(...),
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    deliverable_key = validate_project_deliverable_key(str(proj.get("suite_id") or ""), deliverable_key)
    pid = proj["id"]
    raw = await read_upload_bounded(file)
    if not raw:
        raise HTTPException(400, "上传文件为空")
    fname = validate_upload_extension(
        str(file.filename or ""),
        allowed=ALLOWED_DELIVERABLE_EXTS,
        label="交付物文件",
    )
    specs = suites.suite_project_deliverables(str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME))
    spec = next((s for s in specs if str(s.get("key") or "") == deliverable_key), {})
    export_dir = str(spec.get("export_dir") or "其他")
    asset = blob_store.put_blob(
        conn,
        raw,
        orig_filename=fname,
        project_id=pid,
        unit_id=None,
        mime_type=str(file.content_type or ""),
        uploaded_by=str(user.get("username") or ""),
        extracted_meta={"export_dir": export_dir, "deliverable_key": deliverable_key},
        blobs_root=v7_blobs_root(),
    )
    dlv = repo.upsert_deliverable(
        conn,
        project_id=pid,
        unit_id=None,
        deliverable_key=deliverable_key,
        current_asset_id=asset["id"],
        source="manual_upload",
        review_status="pending",
    )
    invalidate_v7_dashboard_cache()
    _safe_audit(conn, user, "v7_upload_project_deliverable", project=proj["slug"], target=f"{pid}:{deliverable_key}", detail={"filename": fname})
    return {"ok": True, "asset": asset, "deliverable": dlv}


@router.delete("/projects/{project_id}/deliverables/{deliverable_key}")
def api_v7_delete_project_deliverable(
    project_id: str,
    deliverable_key: str,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    deliverable_key = validate_project_deliverable_key(str(proj.get("suite_id") or ""), deliverable_key)
    pid = proj["id"]
    _db.execute_write(
        conn,
        "UPDATE v7_deliverables SET current_asset_id = NULL, review_status = 'pending' WHERE project_id = %s AND unit_id IS NULL AND deliverable_key = %s",
        (pid, deliverable_key),
    )
    conn.commit()
    invalidate_v7_dashboard_cache()
    _safe_audit(conn, user, "v7_delete_project_deliverable", project=proj["slug"], target=f"{pid}:{deliverable_key}")
    return {"ok": True}


@router.patch("/projects/{project_id}/deliverables/{deliverable_key}/status")
def api_v7_set_project_deliverable_status(
    project_id: str,
    deliverable_key: str,
    body: DeliverableStatusBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    deliverable_key = validate_project_deliverable_key(str(proj.get("suite_id") or ""), deliverable_key)
    pid = proj["id"]
    dlv = repo.upsert_deliverable(
        conn,
        project_id=pid,
        unit_id=None,
        deliverable_key=deliverable_key,
        review_status="na" if body.status == "na" else "pending",
    )
    invalidate_v7_dashboard_cache()
    return {"ok": True, "deliverable": dlv}


# ---------- 项目财务总台账（活动支出 + 非活动支出） ----------
@router.get("/projects/{project_id}/expenses")
def api_v7_list_project_expenses(
    project_id: str,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id)
    pid = proj["id"]
    items: list[dict[str, Any]] = []
    for pexp in repo.list_project_expenses(conn, pid):
        items.append({
            **pexp,
            "scope": "project",
            "unit_id": None,
            "unit_title": "项目公共/非活动支出",
        })
    unit_rows = _db.fetchall_dict(
        conn,
        """
        SELECT e.*, u.title AS unit_title, u.seq_no AS unit_seq_no, u.unit_kind, u.case_owner_id
        FROM v7_unit_expenses e
        JOIN v7_service_units u ON u.id = e.unit_id
        WHERE u.project_id = %s AND u.deleted_at IS NULL
        ORDER BY e.invoice_date DESC, u.seq_no DESC
        """,
        (pid,),
    )
    for r in unit_rows:
        if not can_access_unit(conn, user, {"unit_kind": r.get("unit_kind"), "case_owner_id": r.get("case_owner_id")}, proj):
            continue
        items.append({
            "id": r["id"],
            "project_id": pid,
            "scope": "unit",
            "unit_id": r["unit_id"],
            "unit_title": r.get("unit_title") or "",
            "item_name": r.get("item_name") or "",
            "budget_category": r.get("budget_category") or "活动物资费",
            "amount": round(float(r.get("amount") or 0.0), 2),
            "incurred_date": r.get("invoice_date") or "",
            "reimbursement_status": r.get("reimbursement_status") or "unclaimed",
            "note": r.get("invoice_no") or "",
            "invoice_asset_id": r.get("invoice_asset_id"),
        })
    total = round(sum(float(i["amount"]) for i in items), 2)
    by_status = {"unclaimed": 0.0, "submitted": 0.0, "paid": 0.0}
    for i in items:
        st = str(i.get("reimbursement_status") or "unclaimed")
        by_status[st] = round(by_status.get(st, 0.0) + float(i["amount"]), 2)
    return {
        "total_amount": total,
        "by_status": by_status,
        "count": len(items),
        "items": items,
    }


@router.post("/projects/{project_id}/expenses")
def api_v7_create_project_expense(
    project_id: str,
    body: CreateProjectExpenseBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    _require_project_invoice_asset(conn, user, proj, body.invoice_asset_id)
    rec = repo.create_project_expense(
        conn,
        proj["id"],
        body.item_name,
        budget_category=body.budget_category,
        amount=body.amount,
        incurred_date=body.incurred_date,
        reimbursement_status=body.reimbursement_status,
        note=body.note,
        invoice_asset_id=body.invoice_asset_id,
    )
    _safe_audit(conn, user, "v7_create_project_expense", project=proj["slug"], target=rec["id"], detail={"amount": body.amount})
    return {"expense": rec}


@router.patch("/projects/{project_id}/expenses/{expense_id}")
def api_v7_update_project_expense(
    project_id: str,
    expense_id: str,
    body: UpdateProjectExpenseBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    patch = body.model_dump(exclude_unset=True)
    if "invoice_asset_id" in patch:
        _require_project_invoice_asset(conn, user, proj, patch.get("invoice_asset_id"))
    updated = repo.update_project_expense(conn, proj["id"], expense_id, patch)
    if updated is not None:
        invalidate_v7_dashboard_cache()
        return {"expense": updated, "scope": "project"}
    if "reimbursement_status" in patch and patch["reimbursement_status"] is not None:
        uexp = repo.update_unit_expense_status(conn, proj["id"], expense_id, patch["reimbursement_status"])
        if uexp is not None:
            invalidate_v7_dashboard_cache()
            return {"expense": uexp, "scope": "unit"}
    raise HTTPException(404, "支出记录不存在")


@router.delete("/projects/{project_id}/expenses/{expense_id}")
def api_v7_delete_project_expense(
    project_id: str,
    expense_id: str,
    user=Depends(current_user),
    conn=Depends(db),
):
    proj = require_v7_project(conn, user, project_id, write=True)
    ok = repo.delete_project_expense(conn, proj["id"], expense_id)
    if not ok:
        raise HTTPException(404, "项目非活动支出记录不存在")
    invalidate_v7_dashboard_cache()
    _safe_audit(conn, user, "v7_delete_project_expense", project=proj["slug"], target=expense_id)
    return {"ok": True}


@router.post(
    "/projects/{project_id}/reports/generate",
    response_class=Response,
    responses={
        200: {
            "description": "按 report_kind 单次返回对应的 Word (.docx) 或 Excel (.xlsx) 二进制文件流；响应头附 X-Report-Asset-Id 与 X-Report-Deliverable-Key。",
            "content": {
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document": {
                    "schema": {"type": "string", "format": "binary"}
                },
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": {
                    "schema": {"type": "string", "format": "binary"}
                },
            },
        }
    },
)
def api_v7_generate_stage_report(
    project_id: str,
    body: StageReportBody,
    user=Depends(current_user),
    conn=Depends(db),
):
    """按 report_kind 单次起草并直接返回 1 份阶段汇报文件流（quarterly/midterm/final → .docx；progress_table/media_list → .xlsx），可选同步归档至项目档案。"""
    from engine.v7 import stage_reports
    proj = require_v7_project(conn, user, project_id, write=bool(body.save_as_deliverable))
    try:
        res = stage_reports.generate_stage_report(
            conn,
            proj["id"],
            body.report_kind,
            date_start=body.date_start,
            date_end=body.date_end,
            title=body.title,
            blobs_root=v7_blobs_root(),
            uploaded_by=str(user.get("username") or ""),
            save_as_deliverable=bool(body.save_as_deliverable),
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    invalidate_v7_dashboard_cache()
    _safe_audit(conn, user, "v7_generate_stage_report", project=proj["slug"], target=body.report_kind, detail={"asset_id": res["asset_id"]})
    return Response(
        content=res["data"],
        media_type=res["media_type"],
        headers={
            "Content-Disposition": content_disposition(res["filename"]),
            "X-Report-Asset-Id": str(res.get("asset_id") or ""),
            "X-Report-Deliverable-Key": str(res.get("deliverable_key") or ""),
        },
    )


@router.get("/projects/{project_id}/export-pack/jobs/{job_id}")
def api_v7_get_export_pack_job(project_id: str, job_id: str, user=Depends(current_user), conn=Depends(db)):
    proj = require_v7_project(conn, user, project_id)
    _cleanup_expired_export_jobs()
    info = _EXPORT_STORE.read_meta(job_id)
    if not info or info.get("project_id") != proj["id"]:
        raise HTTPException(404, f"导出任务不存在或已过期：{job_id}")
    return _public_export_job(info)


@router.get(
    "/projects/{project_id}/export-pack/jobs/{job_id}/download",
    response_class=FileResponse,
    responses={
        200: {
            "description": "已就绪的项目验收包 ZIP 文件流",
            "content": {"application/zip": {"schema": {"type": "string", "format": "binary"}}},
        }
    },
)
def api_v7_download_export_pack_job(project_id: str, job_id: str, user=Depends(current_user), conn=Depends(db)):
    proj = require_v7_project(conn, user, project_id)
    _cleanup_expired_export_jobs()
    info = _EXPORT_STORE.read_meta(job_id)
    if not info or info.get("project_id") != proj["id"]:
        raise HTTPException(404, f"导出任务不存在或已过期：{job_id}")
    status = str(info.get("status") or "")
    if status != "ready":
        raise HTTPException(409, f"导出任务尚未完成：{status}")
    path = _EXPORT_STORE.get_artifact(job_id)
    if path is None:
        raise HTTPException(404, "导出文件已过期或不存在")
    fname = str(info.get("filename") or f"{proj['slug']}-验收包.zip")
    return FileResponse(
        str(path),
        media_type="application/zip",
        headers={"Content-Disposition": content_disposition(fname)},
    )
