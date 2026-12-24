"""人员通讯录端点。

权限三层（详见 engine/people.py 顶部说明）：
  1. 角色：admin / editor 可写，viewer 只读；API Key 若标记 readonly 一律不能写。
  2. 数据范围：人归属于项目（person_projects），用户只能看到自己有权限的项目下的人；
     没有项目归属的 = 公共库。
  3. 字段分级：电话永远只回脱敏值，看完整电话必须走 POST /{id}/reveal（仅 Web 会话，留审计）。

审计明细里不放电话、住址、互动内容。导出与彻底删除仅 admin 的 Web 会话。
"""
from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, Field

from api.deps import (current_user, db, project_access, require_admin,
                      require_web_session)
from api.shared import audit as _audit_mod
from engine import people as _people
from engine import projects as _projects
from engine.people import Actor, PeopleError

log = logging.getLogger("socialwork.people")
router = APIRouter()

MAX_UPLOAD = 2 * 1024 * 1024


# ---------------------------------------------------------------- 工具
def _canon_project(name: str) -> str:
    raw = str(name or "").strip()
    try:
        return str(_projects.project_meta(raw).get("name") or raw)
    except (FileNotFoundError, ValueError):
        raise PeopleError(400, "VALIDATION", f"项目不存在：{raw}") from None


def _canon_list(values: Any) -> list[str]:
    if values is None:
        return []
    if isinstance(values, str):
        values = [values]
    out: list[str] = []
    for v in values:
        if str(v or "").strip():
            c = _canon_project(v)
            if c not in out:
                out.append(c)
    return out


def _actor(conn, user: dict, extra_projects: list[str] | None = None) -> Actor:
    """把工作台用户翻译成引擎的 Actor：算出他能读/写的项目名集合。"""
    names = set(_people.distinct_projects(conn)) | set(extra_projects or [])
    read: set[str] = set()
    write: set[str] = set()
    for p in names:
        acc = project_access(user, p)
        if acc:
            read.add(p)
        if acc == "write":
            write.add(p)
    role = str(user.get("role") or "viewer")
    # 只读 API Key 继承 owner 的角色，这里降成 viewer，写入口自然被挡
    from api.apikey import is_readonly_key
    if is_readonly_key(user):
        role = "viewer"
    return Actor(user_id=int(user["id"]), role=role, read_projects=read, write_projects=write)


def _respond(fn):
    try:
        return fn()
    except PeopleError as e:
        return JSONResponse(status_code=e.status,
                            content={"detail": e.message, "code": e.code, **e.extra})


def _ip(request: Request | None) -> str:
    return _audit_mod.client_ip(request)


def _audit(conn, user, action, request, target=None, detail=None):
    _audit_mod.audit(conn, user["id"], action, target=str(target) if target is not None else None,
                     detail=detail, ip=_ip(request))
    if action in ("people_create", "people_update", "people_status", "people_delete",
                  "people_merge", "people_note_add", "people_import"):
        from api.shared.dashboard_svc import invalidate_dashboard_cache
        invalidate_dashboard_cache()


# ---------------------------------------------------------------- 请求体
class PersonBody(BaseModel):
    name: str = Field(..., min_length=1, max_length=50)
    category: str = "resident"
    phone: str = ""
    phone2: str = ""
    address_building: str = ""
    address_detail: str = ""
    org: str = ""
    position: str = ""
    traits: str = ""
    tags: list[str] | str = Field(default_factory=list)
    projects: list[str] = Field(default_factory=list)
    next_follow_at: str | None = None
    last_contact_at: str | None = None
    follow_owner_id: int | None = None
    force: bool = Field(False, description="确认忽略重复提示，强制新增")


class StatusBody(BaseModel):
    status: str
    reason: str = ""


class NoteBody(BaseModel):
    content: str = Field(..., min_length=1)
    noted_at: str | None = None
    next_follow_at: str | None = None
    activity_project: str = ""
    activity_dir: str = ""
    source: str = "web"


class NoteEditBody(BaseModel):
    content: str = Field(..., min_length=1)


class ActivityLinkBody(BaseModel):
    project: str
    activity_dir: str
    role: str = "participant"


class MergeBody(BaseModel):
    target_id: int
    source_ids: list[int]


# ---------------------------------------------------------------- 查询
@router.get("/api/people")
def api_people_list(
    q: str = "", category: str = "", tag: str = "", status: str = "active",
    project: str = "", building: str = "", overdue: int = Query(0, ge=0, le=3650),
    follow_due: bool = False, mine: bool = False, sort: str = "name",
    limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
    user=Depends(current_user), conn=Depends(db),
):
    actor = _actor(conn, user)
    return _respond(lambda: _people.list_people(
        conn, actor, q=q, category=category, tag=tag, status=status, project=project,
        building=building, overdue_days=overdue, follow_due=follow_due, mine=mine,
        sort=sort, limit=limit, offset=offset))


@router.get("/api/people/stats")
def api_people_stats(overdue: int = Query(30, ge=1, le=3650),
                     user=Depends(current_user), conn=Depends(db)):
    return _people.stats(conn, _actor(conn, user), overdue_days=overdue)


@router.get("/api/people/by-activity")
def api_people_by_activity(project: str, activity: str,
                           user=Depends(current_user), conn=Depends(db)):
    def run():
        proj = _canon_project(project)
        return {"items": _people.people_of_activity(conn, _actor(conn, user), proj, activity)}
    return _respond(run)


@router.get("/api/people/export")
def api_people_export(request: Request, status: str = "active",
                      user=Depends(require_admin), conn=Depends(db)):
    def run():
        text = _people.export_csv(conn, _actor(conn, user), status=status)
        _audit(conn, user, "people_export", request, detail={"status": status,
                                                              "rows": max(text.count("\n") - 1, 0)})
        return Response(
            content="\ufeff" + text, media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="people-export.csv"',
                     "Cache-Control": "no-store"})
    return _respond(run)


@router.post("/api/people/import")
async def api_people_import(
    request: Request, file: UploadFile = File(...), projects: str = Form(""),
    dry_run: bool = Form(True), on_duplicate: str = Form("skip"),
    user=Depends(require_web_session), conn=Depends(db),
):
    content = await file.read(MAX_UPLOAD + 1)
    if len(content) > MAX_UPLOAD:
        return JSONResponse(status_code=413, content={"detail": "文件太大（上限 2MB）"})

    def run():
        proj = _canon_list([p for p in projects.replace("，", ",").split(",") if p.strip()])
        actor = _actor(conn, user, proj)
        rows = _people.parse_table(file.filename or "", content)
        report = _people.import_people(conn, actor, rows, default_projects=proj,
                                       dry_run=dry_run, on_duplicate=on_duplicate)
        if not dry_run:
            _audit(conn, user, "people_import", request,
                   detail={"created": report["created"], "skipped": report["skipped"],
                           "errors": len(report["errors"])})
        return report
    return _respond(run)


@router.post("/api/people/merge")
def api_people_merge(body: MergeBody, request: Request, user=Depends(current_user),
                     conn=Depends(db)):
    def run():
        _write_gate(user)
        out = _people.merge_people(conn, _actor(conn, user), body.target_id, body.source_ids)
        _audit(conn, user, "people_merge", request, target=body.target_id,
               detail={"merged": body.source_ids})
        return out
    return _respond(run)


@router.post("/api/people")
def api_people_create(body: PersonBody, request: Request, user=Depends(current_user),
                      conn=Depends(db)):
    def run():
        _write_gate(user)
        data = body.model_dump()
        force = bool(data.pop("force", False))
        data["projects"] = _canon_list(data.get("projects"))
        out = _people.create_person(conn, _actor(conn, user, data["projects"]), data, force=force)
        _audit(conn, user, "people_create", request, target=out["id"],
               detail={"category": out["category"], "projects": out.get("projects")})
        return out
    return _respond(run)


@router.get("/api/people/{person_id}")
def api_people_detail(person_id: int, user=Depends(current_user), conn=Depends(db)):
    return _respond(lambda: _people.person_detail(conn, _actor(conn, user), person_id))


@router.patch("/api/people/{person_id}")
def api_people_update(person_id: int, body: dict, request: Request,
                      user=Depends(current_user), conn=Depends(db)):
    def run():
        _write_gate(user)
        data = dict(body or {})
        if "projects" in data:
            data["projects"] = _canon_list(data["projects"])
        actor = _actor(conn, user, data.get("projects"))
        out = _people.update_person(conn, actor, person_id, data)
        _audit(conn, user, "people_update", request, target=person_id,
               detail={"fields": sorted(k for k in data if k in _people.EDIT_FIELDS
                                        or k == "projects")})
        return out
    return _respond(run)


@router.post("/api/people/{person_id}/status")
def api_people_status(person_id: int, body: StatusBody, request: Request,
                      user=Depends(current_user), conn=Depends(db)):
    def run():
        _write_gate(user)
        out = _people.set_status(conn, _actor(conn, user), person_id, body.status, body.reason)
        _audit(conn, user, "people_status", request, target=person_id,
               detail={"status": body.status})
        return out
    return _respond(run)


@router.post("/api/people/{person_id}/reveal")
def api_people_reveal(person_id: int, request: Request, user=Depends(require_web_session),
                      conn=Depends(db)):
    def run():
        out = _people.reveal_phone(conn, _actor(conn, user), person_id)
        _audit(conn, user, "people_reveal", request, target=person_id)
        return JSONResponse(content=out, headers={"Cache-Control": "no-store"})
    return _respond(run)


@router.delete("/api/people/{person_id}")
def api_people_delete(person_id: int, request: Request, confirm: str = "",
                      user=Depends(require_admin), conn=Depends(db)):
    def run():
        if confirm != "yes":
            raise PeopleError(400, "CONFIRM_REQUIRED", "彻底删除不可恢复，请带 confirm=yes 确认")
        out = _people.delete_person(conn, _actor(conn, user), person_id)
        _audit(conn, user, "people_delete", request, target=person_id)
        return {"ok": True, "deleted": out["id"]}
    return _respond(run)


# ---------------------------------------------------------------- 互动记录 / 活动
@router.get("/api/people/{person_id}/notes")
def api_people_notes(person_id: int, user=Depends(current_user), conn=Depends(db)):
    return _respond(lambda: {"items": _people.list_notes(conn, _actor(conn, user), person_id)})


@router.post("/api/people/{person_id}/notes")
def api_people_note_add(person_id: int, body: NoteBody, request: Request,
                        user=Depends(current_user), conn=Depends(db)):
    def run():
        _write_gate(user)
        act_proj = _canon_project(body.activity_project) if body.activity_project else ""
        out = _people.add_note(
            conn, _actor(conn, user), person_id, body.content, noted_at=body.noted_at,
            next_follow_at=body.next_follow_at, activity_project=act_proj,
            activity_dir=body.activity_dir, source=body.source)
        _audit(conn, user, "people_note_add", request, target=person_id)
        return out
    return _respond(run)


@router.patch("/api/people/{person_id}/notes/{note_id}")
def api_people_note_edit(person_id: int, note_id: int, body: NoteEditBody, request: Request,
                         user=Depends(current_user), conn=Depends(db)):
    def run():
        _write_gate(user)
        out = _people.update_note(conn, _actor(conn, user), person_id, note_id, body.content)
        _audit(conn, user, "people_note_edit", request, target=person_id,
               detail={"note_id": note_id})
        return out
    return _respond(run)


@router.post("/api/people/{person_id}/activities")
def api_people_activity_link(person_id: int, body: ActivityLinkBody, request: Request,
                             user=Depends(current_user), conn=Depends(db)):
    def run():
        _write_gate(user)
        proj = _canon_project(body.project)
        actor = _actor(conn, user, [proj])
        if not actor.is_admin and proj not in actor.write_projects:
            raise PeopleError(403, "READONLY", f"项目 {proj} 你没有写权限")
        out = _people.link_activity(conn, actor, person_id, proj, body.activity_dir, body.role)
        _audit(conn, user, "people_activity_link", request, target=person_id,
               detail={"project": proj, "activity": body.activity_dir})
        return out
    return _respond(run)


@router.delete("/api/people/{person_id}/activities")
def api_people_activity_unlink(person_id: int, project: str, activity_dir: str, request: Request,
                               user=Depends(current_user), conn=Depends(db)):
    def run():
        _write_gate(user)
        proj = _canon_project(project)
        _people.unlink_activity(conn, _actor(conn, user, [proj]), person_id, proj, activity_dir)
        _audit(conn, user, "people_activity_unlink", request, target=person_id,
               detail={"project": proj, "activity": activity_dir})
        return {"ok": True}
    return _respond(run)


def _write_gate(user: dict) -> None:
    from api.apikey import is_readonly_key
    if is_readonly_key(user):
        raise PeopleError(403, "READONLY", "该 API Key 为只读权限，不能执行写操作")
    if user.get("role") not in ("admin", "editor"):
        raise PeopleError(403, "FORBIDDEN", "无写权限（需 editor/admin）")


_CAT_REV = {"居民": "resident", "工作人员": "staff", "志愿者": "volunteer", "合作单位": "partner"}
_CAT_CN = {"resident": "居民", "staff": "工作人员", "volunteer": "志愿者", "partner": "合作单位"}


@router.get("/api/projects/{name}/activities/{dirname}/people/export-xlsx")
def api_activity_people_export_xlsx(
    name: str,
    dirname: str,
    user=Depends(current_user),
    conn=Depends(db),
):
    """导出活动参与人员名单 .xlsx（供 WPS 表格编辑后自动回传导入）。"""
    import io
    import urllib.parse
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from fastapi.responses import StreamingResponse

    def run():
        proj = _canon_project(name)
        items = _people.activity_people(conn, _actor(conn, user, [proj]), proj, dirname)
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "参与人员名单"
        headers = ["姓名", "类别(居民/工作人员/志愿者/合作单位)", "楼栋或单位", "角色(参与者/组织者)"]
        ws.append(headers)
        fill = PatternFill(start_color="E6F4F1", end_color="E6F4F1", fill_type="solid")
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = Font(bold=True, color="0F766E")
            cell.fill = fill
            cell.alignment = Alignment(horizontal="center", vertical="center")
        ws.freeze_panes = "A2"

        for p in items:
            cat_cn = _CAT_CN.get(str(p.get("category") or "resident"), "居民")
            loc = str(p.get("address_building") or p.get("org") or "")
            role_cn = "组织者" if p.get("activity_role") == "organizer" else "参与者"
            ws.append([str(p.get("name") or ""), cat_cn, loc, role_cn])

        ws.column_dimensions["A"].width = 18
        ws.column_dimensions["B"].width = 28
        ws.column_dimensions["C"].width = 24
        ws.column_dimensions["D"].width = 20

        buf = io.BytesIO()
        wb.save(buf)
        buf.seek(0)
        quoted = urllib.parse.quote(f"{dirname}-参与人员名单.xlsx")
        return StreamingResponse(
            buf,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"},
        )

    return _respond(run)


@router.post("/api/projects/{name}/activities/{dirname}/people/import-xlsx")
async def api_activity_people_import_xlsx(
    name: str,
    dirname: str,
    request: Request,
    file: UploadFile = File(...),
    user=Depends(current_user),
    conn=Depends(db),
):
    """导入 WPS 编辑后的活动参与人员名单 .xlsx，自动匹配/新建并关联活动。"""
    import io
    import openpyxl

    raw = await file.read()
    if not raw:
        raise HTTPException(400, "上传的表格文件为空")

    def run():
        _write_gate(user)
        proj = _canon_project(name)
        actor = _actor(conn, user, [proj])
        try:
            wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=True)
        except Exception as exc:
            raise PeopleError(400, "INVALID_FILE", f"无法解析 Excel 文件：{exc}") from None

        ws = wb.active
        linked: list[str] = []
        created: list[str] = []
        ambiguous: list[str] = []
        seen: set[str] = set()

        for idx, row in enumerate(ws.iter_rows(values_only=True), start=1):
            if idx == 1 or not row:
                continue
            pname = str(row[0] or "").strip()
            if not pname or pname in seen:
                continue
            seen.add(pname)
            raw_cat = str(row[1] or "").strip() if len(row) > 1 else ""
            cat = _CAT_REV.get(raw_cat, raw_cat if raw_cat in _CAT_CN else "resident")
            loc = str(row[2] or "").strip() if len(row) > 2 else ""
            raw_role = str(row[3] or "").strip() if len(row) > 3 else ""
            act_role = "organizer" if raw_role in ("组织者", "organizer") else "participant"

            found = _people.list_people(conn, actor, q=pname, status="active", limit=50)
            exact = [x for x in (found.get("items") or []) if x.get("name") == pname]
            if len(exact) > 1:
                ambiguous.append(pname)
                continue
            if len(exact) == 1:
                pid = int(exact[0]["id"])
                linked.append(pname)
            else:
                create_body: dict = {"name": pname, "category": cat, "projects": [proj]}
                if loc:
                    if cat in ("staff", "partner"):
                        create_body["org"] = loc
                    else:
                        create_body["address_building"] = loc
                new_p = _people.create_person(conn, actor, create_body, force=True)
                pid = int(new_p["id"])
                created.append(pname)
            _people.link_activity(conn, actor, pid, proj, dirname, act_role)

        _audit(conn, user, "people_activity_import_xlsx", request, target=dirname,
               detail={"project": proj, "linked": len(linked), "created": len(created), "ambiguous": len(ambiguous)})
        return {
            "ok": True,
            "total": len(seen),
            "linked": len(linked),
            "created": len(created),
            "ambiguous": ambiguous,
        }

    return _respond(run)
