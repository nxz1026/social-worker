"""活动级端点（按指标建目录、改名、详情）。"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml


from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from api.deps import current_user, db, require_project_write, require_write
from api.shared import audit as _audit_mod
from api.shared.domain import (activity_meta_or_404, activity_yaml_data,
                               allocate_activity_code, project_meta_or_404)
from engine import activities as _activities
from engine import activity as _activity
from engine import checks as _checks
from engine import coding as _coding
from engine import projects as _projects

log = logging.getLogger("social-work.activities")
router = APIRouter()

# _count_files / _file_item 随 files/upload/download/delete 一起搬到 assets.py；
# api.app 在 import 本模块时还没执行完，模块级 `from api.app import ...`
# 会循环 import，所以这里做函数内延迟 import。

def _activity_month_day(raw) -> tuple[int, int]:
    """从活动时间文本取 (月, 日)；取不到时退回今天（编号按创建当天排序）。"""
    from datetime import datetime

    from api.state import TZ

    got = _coding.activity_date(raw)
    if got:
        return got
    now = datetime.now(TZ)
    return now.month, now.day


@router.post("/api/projects/{name}/activities")
def api_create_activity(name: str, body: dict,
                        user=Depends(current_user), conn=Depends(db)):
    """新建单个活动目录。body:

        {"dirname": "12-安全隐患专项排查-某小区B1",
         "code": "CDXXA2026005-C-16010017",     # 可选，不给就自动分配
         "fields": {"活动时间": "2026-12-01 下午"}  # 可选，写进 activity.yaml
        }

    命名由服务端强校验（见 engine.activities.validate_activity_dirname）：
    必须是「两位序号-活动名-期次或小区」。不合规直接 400，不建目录。
    """
    meta = project_meta_or_404(name)
    require_project_write(user, meta)
    project_dir = Path(_projects.PROJECTS_ROOT) / name
    act_root = project_dir / "活动"
    act_root.mkdir(parents=True, exist_ok=True)

    dirname = str((body or {}).get("dirname") or "").strip()
    existing = _activities.list_existing_activities(project_dir)
    try:
        warnings = _activities.validate_activity_dirname(dirname, existing=existing)
    except _activities.DuplicateActivityError as exc:
        # 同名活动（忽略序号）已存在 → 409，不是命名不合规
        raise HTTPException(409, str(exc))
    except ValueError as exc:
        raise HTTPException(400, f"目录名不合规：{exc}")

    target = act_root / dirname
    if target.exists():
        raise HTTPException(409, f"活动目录已存在：{dirname}")

    # 编号：显式给了就用，否则按项目规则自动分配
    code = str((body or {}).get("code") or "").strip()
    auto_allocated = False
    if not code:
        act_month, act_day = _activity_month_day(
            str((body or {}).get("fields", {}).get("活动时间") or ""))
        try:
            code = allocate_activity_code(conn, name, act_month=act_month,
                                          act_day=act_day, activity=dirname)
            auto_allocated = True
        except ValueError as exc:
            raise HTTPException(400, f"自动分配编号失败：{exc}")
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(400, f"自动分配编号失败，请显式传 code：{exc}")

    from engine import ylock as _ylock
    payload: dict = {"code": code, "status": "created"}
    fields = (body or {}).get("fields")
    if isinstance(fields, dict):
        for k, v in fields.items():
            key = str(k).strip()
            if key and key not in ("code", "status"):
                payload[key] = v
    dir_created = False
    try:
        target.mkdir()
        dir_created = True
        _ylock.atomic_write_text(
            target / "activity.yaml",
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        )
    except Exception:
        if auto_allocated and code:
            try:
                from api import code_pool as _code_pool
                _code_pool.release(conn, code)
            except Exception as rel_exc:
                log.warning("创建活动失败后释放编号 %s 失败: %s", code, rel_exc)
        if dir_created and target.exists():
            import shutil as _shutil
            _shutil.rmtree(target, ignore_errors=True)
        raise

    from api.shared.dashboard_svc import invalidate_dashboard_cache
    invalidate_dashboard_cache()
    return {"ok": True, "dirname": dirname, "code": code, "warnings": warnings,
            "activity_yaml": payload}


@router.post("/api/projects/{name}/activities/split")
def api_split_activities(name: str, body: dict,
                         user=Depends(current_user), conn=Depends(db)):
    """按 indicators 建活动目录。body: {"dry_run": true/false}，默认只预演。"""
    meta = project_meta_or_404(name)
    require_project_write(user, meta)
    try:
        data = _projects.load_project(name)
    except FileNotFoundError:
        raise HTTPException(404, f"项目不存在：{name}")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    planned = _activities.plan_activities(data)
    planned_names = [a["dirname"] for a in planned]
    project_dir = Path(_projects.PROJECTS_ROOT) / name

    if bool(body.get("dry_run", True)):
        existing = _activities.list_existing_activities(project_dir)
        # 按活动名（忽略序号前缀）比对：已有目录的序号是历史遗留，
        # 与按指标顺序算出的序号未必一致，直接比全名会把已有活动当成新的。
        to_create, to_skip = _activities.match_existing(planned_names, existing)
        return {
            "dry_run": True,
            "would_create": to_create,
            "would_skip": to_skip,
            # 磁盘上有、指标里没有登记的目录（人工加的活动）
            "extra_on_disk": [n for n in existing
                              if _activities.activity_key(n)
                              not in {_activities.activity_key(x) for x in planned_names}],
        }

    # 建目录时顺手写最小 activity.yaml（含 code），避免产出「无编号活动」——
    # 那种活动所有生成接口都会报 CODE_MISSING，且修复只能直接改磁盘。
    code_errors: list[dict] = []

    def _code_maker(item: dict, used: set[str]) -> str | None:
        dirname = str(item.get("dirname") or "")
        act_month, act_day = _activity_month_day(
            data.get("_default_date") or "")
        try:
            return allocate_activity_code(conn, name, act_month=act_month,
                                          act_day=act_day, activity=dirname)
        except Exception as exc:
            log.warning("批量拆活动分配编号失败 (%s/%s): %s", name, dirname, exc)
            code_errors.append({"dirname": dirname, "error": str(exc)})
            return None

    existing = _activities.list_existing_activities(project_dir)
    to_create, to_skip = _activities.match_existing(planned_names, existing)
    # 只建真正缺的（按活动名判断），不按全名
    planned_to_build = [a for a in planned if a["dirname"] in set(to_create)]
    created = _activities.create_activity_dirs(project_dir, planned_to_build,
                                               code_maker=_code_maker)
    res = {
        "dry_run": False,
        "created": created,
        "skipped": to_skip,
    }
    if code_errors:
        res["code_errors"] = code_errors
    from api.shared.dashboard_svc import invalidate_dashboard_cache
    invalidate_dashboard_cache()
    return res


@router.patch("/api/projects/{name}/activities/{dirname}")
def api_rename_activity(name: str, dirname: str, body: dict,
                        user=Depends(current_user)):
    """重命名活动目录和/或更新 activity.yaml 字段。body: {"new_name": "...", "fields": {...}}。"""
    meta = project_meta_or_404(name)
    require_project_write(user, meta)
    if not isinstance(body, dict):
        raise HTTPException(400, "请求体必须为 JSON 对象")
    unknown = set(body.keys()) - {"new_name", "fields"}
    if unknown:
        raise HTTPException(400, f"未知字段：{', '.join(sorted(unknown))}")

    has_new_name = "new_name" in body and body["new_name"] is not None
    has_fields = "fields" in body and body["fields"] is not None
    if not has_new_name and not has_fields:
        raise HTTPException(400, "至少提供 new_name 或 fields")

    project_dir = Path(_projects.PROJECTS_ROOT) / name
    target_dirname = dirname
    if has_new_name:
        new_name = str(body.get("new_name") or "").strip()
        if not new_name:
            raise HTTPException(400, "new_name 不能为空")
        # 改名同样受命名规范约束（跳过自己，避免把自己判成重名）
        others = [n for n in _activities.list_existing_activities(project_dir)
                  if n != dirname]
        try:
            _activities.validate_activity_dirname(new_name, existing=others)
        except _activities.DuplicateActivityError as exc:
            raise HTTPException(409, str(exc))
        except ValueError as exc:
            raise HTTPException(400, f"目录名不合规：{exc}")
        try:
            _activities.rename_activity_dir(project_dir, dirname, new_name)
        except FileNotFoundError:
            raise HTTPException(404, f"活动目录不存在：{dirname}")
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        target_dirname = new_name

    updated_fields: list[str] = []
    if has_fields:
        fields = body.get("fields")
        if not isinstance(fields, dict):
            raise HTTPException(400, "fields 必须为对象")
        act_dir = (project_dir / "活动") / target_dirname
        if not act_dir.is_dir():
            raise HTTPException(404, f"活动目录不存在：{target_dirname}")
        act = activity_yaml_data(act_dir)
        for k, v in fields.items():
            key = str(k).strip()
            if key and key not in ("code", "status"):
                act[key] = v
                updated_fields.append(key)
        from engine import ylock as _ylock
        _ylock.atomic_write_text(
            act_dir / "activity.yaml",
            yaml.safe_dump(act, allow_unicode=True, sort_keys=False),
        )

    res: dict = {"ok": True, "old": dirname, "new": target_dirname}
    if has_fields:
        res["fields"] = updated_fields
    from api.shared.dashboard_svc import invalidate_dashboard_cache
    invalidate_dashboard_cache()
    return res


@router.get("/api/projects/{name}/activities/{dirname}")
def api_activity_detail(name: str, dirname: str, user=Depends(current_user)):
    """活动详情：编号 / 状态 / 顶层文件 / 子目录文件数 / 15 项核对。"""
    from api.routes.assets import _count_files, _file_item
    from api.services.activity_files import is_user_visible_entry

    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    act = activity_yaml_data(act_dir)

    files: list[dict] = []
    dirs: list[dict] = []
    for p in sorted(act_dir.iterdir(), key=lambda x: x.name):
        if not is_user_visible_entry(p):
            continue
        if p.is_dir():
            dirs.append({"name": p.name, "count": _count_files(p)})
        elif p.is_file():
            files.append(_file_item(p))

    return {
        "dirname": dirname,
        "code": str(act.get("code") or ""),
        "status": str(act.get("status") or ""),
        "执行社工": str(act.get("执行社工") or ""),
        # 生成材料弹窗要拿它预填「年月日」：满意度类表单的日期栏是活动日期
        "活动时间": str(act.get("活动时间") or ""),
        "活动时间_cn": (_activity._cn_date_only(act.get("活动时间"))
                        or _activity._code_date_cn(act.get("code"))
                        or _activity.cn_date(act.get("活动时间")) or ""),
        "files": files,
        "dirs": dirs,
        "workflow": _workflow_state(act),
        "check": _checks.merge_review_status(_checks.check(act_dir),
                                            _checks.read_reviews(act_dir)),
    }


def _workflow_state(act: dict) -> dict:
    wf = act.get("workflow") if isinstance(act.get("workflow"), dict) else {}
    stage = str(wf.get("stage") or "draft")
    if stage not in ("draft", "submitted", "changes_requested", "approved"):
        stage = "draft"
    history = wf.get("history") if isinstance(wf.get("history"), list) else []
    return {
        "stage": stage,
        "updated_at": str(wf.get("updated_at") or ""),
        "updated_by": str(wf.get("updated_by") or ""),
        "comment": str(wf.get("comment") or ""),
        "history": history[-20:],
    }


@router.get("/api/projects/{name}/activities/{dirname}/workflow")
def api_get_activity_workflow(name: str, dirname: str, user=Depends(current_user)):
    """查询活动督导审阅流转状态与批注历史。"""
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=False)
    return _workflow_state(activity_yaml_data(act_dir))


class WorkflowTransitionBody(BaseModel):
    """督导审阅状态流转请求体。"""

    action: str = Field(
        ...,
        description="流转动作：submit（提交审阅）/ approve（督导通过）/ request_changes（驳回批注）/ reopen（退回草稿）",
    )
    comment: str = Field(default="", description="审阅批注（action=request_changes 时必填）")
    ai_precheck: bool = Field(default=False, description="仅 action=submit 时有效，是否开启 AI 质检预审")


@router.post("/api/projects/{name}/activities/{dirname}/workflow")
def api_transition_activity_workflow(
    name: str, dirname: str, body: WorkflowTransitionBody, request: Request,
    user=Depends(require_write), conn=Depends(db),
):
    """督导审阅流转：submit（提交审阅）/ approve（督导通过）/ request_changes（驳回批注）/ reopen（退回草稿）。"""
    from datetime import datetime
    from api.state import TZ
    from engine import ylock as _ylock

    act_dir, meta = activity_meta_or_404(name, dirname, user, write=True)
    data = body.model_dump() if isinstance(body, WorkflowTransitionBody) else (body or {})
    action = str(data.get("action") or "").strip().lower()
    comment = str(data.get("comment") or "").strip()

    if action not in ("submit", "approve", "request_changes", "reopen"):
        raise HTTPException(400, f"未知审阅动作：{action}（可选 submit / approve / request_changes / reopen）")
    if action in ("approve", "request_changes") and user.get("role") != "admin":
        raise HTTPException(403, "督导通过或驳回需要 admin 权限")
    if action == "request_changes" and not comment:
        raise HTTPException(400, "驳回时必须填写修改批注 comment")

    stage_map = {
        "submit": "submitted",
        "approve": "approved",
        "request_changes": "changes_requested",
        "reopen": "draft",
    }
    next_stage = stage_map[action]
    actor = str(user.get("real_name") or user.get("username") or "")
    now_iso = datetime.now(TZ).isoformat(timespec="seconds")
    result_box: dict = {}

    def _mutate(data: dict) -> dict:
        wf = _workflow_state(data)
        hist = list(wf["history"])
        hist.append({"ts": now_iso, "by": actor, "action": action, "comment": comment})
        new_wf = {
            "stage": next_stage,
            "updated_at": now_iso,
            "updated_by": actor,
            "comment": comment,
            "history": hist[-20:],
        }
        data["workflow"] = new_wf
        result_box["workflow"] = new_wf
        return data

    _ylock.update_yaml(act_dir / "activity.yaml", _mutate, lock_dir=act_dir)
    from api.shared.dashboard_svc import invalidate_dashboard_cache
    invalidate_dashboard_cache()
    if conn is not None:
        _audit_mod.audit(
            conn, user["id"], f"workflow_{action}",
            project=meta["name"], target=act_dir.name,
            detail={"stage": next_stage, "comment": comment[:200]},
            ip=_audit_mod.client_ip(request),
        )
    import os
    import threading
    import urllib.parse

    pub = (os.environ.get("SOCIALWORK_PUBLIC_URL") or "https://shegong.me").rstrip("/")
    route_hash = (
        f"#/project/{urllib.parse.quote(meta['name'], safe='')}"
        f"/activity/{urllib.parse.quote(act_dir.name, safe='')}"
    )
    link = f"{pub}/app/{route_hash}"

    if action == "submit":
        from api.routes.client_ops import push_desktop_event_to_admins
        if conn is not None:
            push_desktop_event_to_admins(
                conn,
                kind="workflow_submitted",
                title=f"新活动待督导审阅：{act_dir.name}",
                body=f"{actor} 提交了「{meta['name']} / {act_dir.name}」",
                route=route_hash,
                payload={"project": meta["name"], "activity": act_dir.name},
                exclude_user_id=int(user["id"]),
            )

        def _notify_submit_card() -> None:
            try:
                from api import db as _db
                from api.shared import feishu_field as _ff
                from api.state import PG_DSN
                from engine import feishu_client as _fc

                if not _db.is_postgres_dsn(str(PG_DSN or "")):
                    return
                chk = _checks.merge_review_status(_checks.check(act_dir), _checks.read_reviews(act_dir))
                summary = (
                    f"已齐 {chk.get('effective_ok_count', chk.get('ok_count', 0))}"
                    f"/{chk.get('required_count', 14)} 项"
                    + (f"（待补 {chk.get('effective_missing_count', 0)} 项）" if not chk.get("complete") else "（齐全）")
                )
                card = _fc.build_review_card(
                    project=meta["name"],
                    activity=act_dir.name,
                    submitter=actor,
                    summary=summary,
                    link=link,
                )
                with _db.get_conn(PG_DSN) as bg_conn:
                    with bg_conn.cursor() as cur:
                        cur.execute("SELECT id FROM users WHERE role = 'admin' AND enabled = TRUE")
                        admin_ids = [int(r[0]) for r in cur.fetchall()]
                    for aid in admin_ids:
                        for b in _ff.get_user_bindings(bg_conn, aid):
                            oid = str(b.get("open_id") or "").strip()
                            if oid:
                                _fc.send_card(oid, card)
            except Exception as exc:
                log.warning("提交审阅飞书卡片发送失败：%s", exc)

        threading.Thread(target=_notify_submit_card, daemon=True).start()

    elif action == "request_changes":
        from api.routes.client_ops import push_desktop_event_to_project_writers
        if conn is not None:
            push_desktop_event_to_project_writers(
                conn,
                meta["name"],
                kind="workflow_rejected",
                title=f"督导驳回待修改：{act_dir.name}",
                body=f"{actor}：{comment[:120]}",
                route=route_hash,
                payload={"project": meta["name"], "activity": act_dir.name},
                exclude_user_id=int(user["id"]),
            )

        def _notify_reject() -> None:
            try:
                from api.state import ROOT
                from engine import notify as _notify

                msg = (
                    f"📌 督导审阅驳回提醒\n"
                    f"项目：{meta['name']}\n"
                    f"活动：{act_dir.name}\n"
                    f"审阅人：{actor}\n"
                    f"修改意见：{comment}\n"
                    f"直达修改：{link}"
                )
                _notify.send(msg, ROOT)
            except Exception as exc:
                log.warning("督导驳回飞书通知发送失败：%s", exc)

        threading.Thread(target=_notify_reject, daemon=True).start()

    elif action == "approve":
        from api.routes.client_ops import push_desktop_event_to_project_writers
        if conn is not None:
            push_desktop_event_to_project_writers(
                conn,
                meta["name"],
                kind="workflow_approved",
                title=f"督导审阅已通过：{act_dir.name}",
                body=f"「{meta['name']} / {act_dir.name}」已通过审阅，可导出验收包",
                route=route_hash,
                payload={"project": meta["name"], "activity": act_dir.name},
                exclude_user_id=int(user["id"]),
            )

        def _auto_sync_approved() -> None:
            try:
                from api import db as _db
                from api.state import PG_DSN
                if not _db.is_postgres_dsn(str(PG_DSN or "")):
                    return
                from api.routes import misc as _misc
                _misc._run_feishu_sync(meta["name"], user_id=int(user["id"]))
            except Exception as exc:
                log.warning("审阅通过后自动飞书同步失败（不阻断审阅）：%s", exc)

        threading.Thread(target=_auto_sync_approved, daemon=True).start()

    out: dict = {"ok": True, "workflow": result_box["workflow"]}
    if action == "submit" and bool(data.get("ai_precheck", False)):
        try:
            chk = _checks.merge_review_status(_checks.check(act_dir), _checks.read_reviews(act_dir))
            out["precheck"] = _checks.precheck_for_review(act_dir, chk)
        except Exception as exc:
            log.warning("提交审阅 AI 预审失败（不阻断提交）：%s", exc)
    return out


@router.get("/api/projects/{name}/activities/{dirname}/export")
def api_export_activity(name: str, dirname: str, user=Depends(current_user)):
    """整活动目录打包 ZIP 流式下载（跳过回收站与临时文件）。"""
    import io
    import os
    import urllib.parse
    import zipfile
    from datetime import datetime
    from fastapi.responses import StreamingResponse

    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    buf = io.BytesIO()
    skip_dirs = {".trash", "__pycache__", ".git"}
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for root_p, dirs, files in os.walk(act_dir):
            dirs[:] = sorted(d for d in dirs if d not in skip_dirs and not d.startswith("."))
            for fname in sorted(files):
                if fname.startswith((".", "~")) or fname.endswith((".tmp", ".swp")):
                    continue
                fpath = Path(root_p) / fname
                if not fpath.is_file():
                    continue
                arcname = fpath.relative_to(act_dir).as_posix()
                zf.write(fpath, arcname=arcname)
    buf.seek(0)
    date_str = datetime.now().strftime("%Y%m%d")
    dl_name = f"{name}-{dirname}-{date_str}.zip"
    quoted = urllib.parse.quote(dl_name)
    headers = {
        "Content-Disposition": f"attachment; filename*=UTF-8''{quoted}"
    }
    return StreamingResponse(buf, media_type="application/zip", headers=headers)
