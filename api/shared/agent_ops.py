"""Agent 接口业务逻辑：一步生成、批量执行、统一检索编排、项目资料与文件删除。"""
from __future__ import annotations

import base64
import binascii
import logging
import os
import shutil
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, Request, UploadFile

from engine.cognee_consts import PHOTO_LEDGER_BASE_SCORE, PHOTO_LEDGER_EXACT_SCORE
from api.deps import check_project, ensure_write, ledger_scopes, project_access, scopes_of
from api.errors import ApiError
from api.shared import audit as _audit_mod
from api.shared.audit import audit as _audit
from api.shared.delivery import sw_delivery
from api.shared.domain import (activity_meta_or_404, activity_require_code,
                               activity_sub_dir, activity_upload_filename,
                               find_template, project_allowed,
                               project_meta_or_404)
from api.shared.paths import fill_output, safe_rel_path
from api.state import ROOT, SETTINGS, TZ, _ARCHIVE_MAX_BYTES
from engine import activities as _activities
from engine import activity as _activity
from engine import checks as _checks
from engine import fill as _fill
from engine import llm as _llm
from engine import project_checks as _project_checks
from engine import projects as _projects

log = logging.getLogger(__name__)

SW_VERSION = "1.0"
# task 走 LLM 时默认落到哪个模板（与模板库文件名一致）
_SW_TASK_TEMPLATE = {
    "brief": "简报",
    "plan": "计划书",
    "summary": "总结报告",
    "supervision": "监督记录",
    # 活动通知只生成「活动简介」一句正文（engine/llm.py 的 notice task）
    "notice": "活动通知",
}


def _sw_project_meta(project: str) -> dict:
    """取项目元数据；项目不存在统一成机器可读错误。"""
    try:
        return project_meta_or_404(project)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise ApiError(404, "PROJECT_NOT_FOUND", f"项目不存在：{project}",
                           "先调 GET /api/sw/projects 确认项目名")
        raise ApiError(400, "VALIDATION", str(exc.detail))


def _sw_activity_dir(project: str, activity: str, user, *, write: bool) -> tuple[Path, dict]:
    """定位活动目录并做项目级授权；错误转成 ApiError。"""
    meta = _sw_project_meta(project)
    if write:
        # 三道门（Key readonly → 角色 → 项目写权限）统一在 ensure_write 里做。
        ensure_write(user, meta["name"])
    else:
        check_project(user, meta["name"])
    try:
        act_dir = _projects.activity_dir(project, activity)
    except (ValueError, FileNotFoundError) as exc:
        raise ApiError(400, "VALIDATION", str(exc))
    if not act_dir.is_dir():
        raise ApiError(404, "ACTIVITY_NOT_FOUND", f"活动目录不存在：{activity}")
    return act_dir, meta


def _sw_template(name: str, suite: str | None = None) -> Path:
    from api.shared.domain import canonical_template_name
    from api.shared.paths import NO_GENERATE

    try:
        tpl = find_template(name, suite=suite)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise ApiError(404, "TEMPLATE_NOT_FOUND", str(exc.detail),
                           "调 GET /api/templates 查看可用模板")
        raise ApiError(400, "VALIDATION", str(exc.detail))
    # 决算表/报销单必须人工按实际票据填，生成出来是空壳
    canon = canonical_template_name(tpl.stem)
    reason = NO_GENERATE.get(tpl.stem) or NO_GENERATE.get(canon)
    if reason:
        raise ApiError(400, "TEMPLATE_NOT_GENERATABLE",
                       f"该模板不支持生成：{tpl.stem}", reason)
    return tpl


def _sw_preview(path: Path, limit: int = 500) -> str:
    """从生成好的 docx/xlsx 里抽前 limit 个字符，供 Agent 确认内容。"""
    try:
        suffix = path.suffix.lower()
        if suffix == ".docx":
            from docx import Document
            doc = Document(str(path))
            parts = [p.text for p in doc.paragraphs if p.text.strip()]
            for table in doc.tables:
                for row in table.rows:
                    cells = [cell.text.strip() for cell in row.cells]
                    line = " | ".join(c for c in cells if c)
                    if line:
                        parts.append(line)
            text = "\n".join(parts)
        elif suffix == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(str(path), data_only=True)
            parts = []
            for sheet in wb.worksheets:
                for row in sheet.iter_rows(values_only=True):
                    line = " | ".join(str(v) for v in row if v not in (None, ""))
                    if line:
                        parts.append(line)
            wb.close()
            text = "\n".join(parts)
        else:
            return ""
        return text[:limit]
    except Exception as exc:
        log.debug("读取文件文本预览失败: %s", exc)
        return ""


_TPL_TO_TASK = {
    "简报": "brief",
    "计划书": "plan",
    "总结": "summary",
}


def save_fill_cache(act_dir: Path, dst: Path, data: dict) -> None:
    """缓存本次渲染落盘的正文字段到 _llm/<dst.stem>.merged.json，供 captions/fill 增量合并。"""
    import json
    try:
        cache_dir = act_dir / "_llm"
        cache_dir.mkdir(parents=True, exist_ok=True)
        clean = {
            str(k): v for k, v in (data or {}).items()
            if not str(k).startswith("_") and isinstance(v, (str, int, float, bool, list))
        }
        p = cache_dir / f"{dst.stem}.merged.json"
        p.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass


def load_fill_cache(act_dir: Path, dst: Path, tpl_stem: str = "") -> dict:
    """读取已缓存的正文字段：优先 _llm/<dst.stem>.merged.json，其次 _llm/<task>.json。"""
    import json
    from api.shared.domain import canonical_template_name
    candidates = [act_dir / "_llm" / f"{dst.stem}.merged.json"]
    canon = canonical_template_name(tpl_stem)
    task = _TPL_TO_TASK.get(tpl_stem) or _TPL_TO_TASK.get(canon, "")
    if task:
        candidates.append(act_dir / "_llm" / f"{task}.json")
    for p in candidates:
        if p.is_file():
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    if isinstance(raw.get("generated"), dict):
                        return {k: v for k, v in raw["generated"].items() if not str(k).startswith("_")}
                    return {k: v for k, v in raw.items() if not str(k).startswith("_")}
            except Exception:
                continue
    return {}


def _sw_run_impl(body: dict, request: Request | None, conn, user,
                 *, client_ip: str = "") -> dict:
    """一步生成的核心实现，/run 与 /batch generate 共用。"""
    project = str(body.get("project") or "").strip()
    activity = str(body.get("activity") or "").strip()
    if not project or not activity:
        raise ApiError(400, "VALIDATION", "project 与 activity 必填")

    act_dir, meta = _sw_activity_dir(project, activity, user, write=True)
    actual_activity = act_dir.name

    template = str(body.get("template") or "").strip()
    suite = body.get("suite")
    task = str(body.get("task") or "").strip()
    if not template and not task:
        raise ApiError(400, "VALIDATION", "template 与 task 至少给一个")

    extra = body.get("data") or {}
    if not isinstance(extra, dict):
        raise ApiError(400, "VALIDATION", "data 必须是对象")
    style = str(body.get("style") or "")
    extra_instructions = str(body.get("extra_instructions") or "").strip()
    auto_backup = bool(body.get("auto_backup", False))

    # 生成材料的前置条件：活动必须有编号
    try:
        activity_require_code(act_dir)
    except HTTPException as exc:
        raise ApiError(400, "CODE_MISSING", str(exc.detail),
                       "调 PATCH /api/projects/{p}/activities/{a}/code 补编号"
                       "（传 code 显式指定，或传 auto=true 按项目规则自动生成）")

    if task:
        # task 走 LLM 时仍要落到某个模板；不传 template 就按任务给默认模板
        tpl_name = template or _SW_TASK_TEMPLATE.get(task, "")
        if not tpl_name:
            raise ApiError(400, "VALIDATION", f"未知 task：{task}",
                           "可选：" + "、".join(_SW_TASK_TEMPLATE))
        tpl = _sw_template(tpl_name, suite=suite)
    else:
        tpl = _sw_template(template, suite=suite)
    # dry_run 写到临时目录、不碰原文件，因此不参与覆盖检查；
    # auto_backup 开启时允许覆盖，并在落盘前将旧版备份至 .trash/
    dry_run = bool(body.get("dry_run", False))
    dst_rel = fill_output(act_dir, body, tpl, check_overwrite=(not dry_run and not auto_backup))
    backup_rel = ""
    generated: dict = {}
    self_check = None

    try:
        if task:
            import time as _time
            from engine import llm_metrics as _llm_metrics

            _t0 = _time.monotonic()
            facts = _activity.build_data(project, actual_activity, user=user,
                                         template=tpl.stem, for_llm=True)
            from engine import grounding as _grounding
            from engine import projects as _projects_mod
            ctx = _grounding.build_context(
                Path(_projects_mod.PROJECTS_ROOT) / meta["name"],
                meta["name"],
                str(facts.get("活动名称") or task),
            )
            context_block = _grounding.render_prompt_block(ctx)
            try:
                write_kwargs: dict = {"style": style, "context_block": context_block}
                if extra_instructions:
                    write_kwargs["extra_instructions"] = extra_instructions
                generated = _llm.write(task, facts, **write_kwargs)
                self_check = (generated or {}).get("_check")
                _llm_metrics.record_llm_metric(
                    task=task,
                    project=meta["name"],
                    activity=actual_activity,
                    duration_ms=int((_time.monotonic() - _t0) * 1000),
                    self_check_score=(self_check or {}).get("score") if isinstance(self_check, dict) else None,
                    status="ok",
                )
            except _llm.LLMError as _le:
                _llm_metrics.record_llm_metric(
                    task=task,
                    project=meta["name"],
                    activity=actual_activity,
                    duration_ms=int((_time.monotonic() - _t0) * 1000),
                    status="failed",
                    error=str(_le),
                )
                raise
            merged = _activity.build_data(
                project, actual_activity, extra={**generated, **extra}, user=user,
                template=tpl.stem)
        else:
            merged = _activity.build_data(project, actual_activity, extra=extra, user=user,
                                          template=tpl.stem)
    except HTTPException:
        raise
    except ValueError as exc:
        raise ApiError(400, "VALIDATION", str(exc))
    except _llm.LLMError as exc:
        raise ApiError(502, "LLM_FAILED", f"LLM 生成失败：{exc}")
    except FileNotFoundError as exc:
        raise ApiError(404, "PROJECT_NOT_FOUND", str(exc))

    images: dict = {}
    with_images = bool(body.get("with_images", False))
    if with_images and tpl.suffix.lower() == ".docx":
        from api.routes.materials import PHOTO_TEMPLATES, _images_for_fill
        from api.shared.domain import canonical_template_name
        if tpl.stem in PHOTO_TEMPLATES or canonical_template_name(tpl.stem) in PHOTO_TEMPLATES:
            from api.shared.paths import safe_rel_path
            from api.shared.photos import parse_captions
            from engine import caption as _caption

            photo_body = dict(body)
            if body.get("photo_sub") and not body.get("picked"):
                try:
                    sub_dir = safe_rel_path(act_dir, str(body.get("photo_sub")).strip())
                except HTTPException as exc:
                    raise ApiError(400, "VALIDATION", str(exc.detail))
                if sub_dir.is_dir():
                    photo_body["picked"] = [
                        p.relative_to(act_dir).as_posix()
                        for p in sorted(sub_dir.iterdir())
                        if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}
                    ]
            images = _images_for_fill(act_dir, tpl, photo_body)

            captions = parse_captions(body.get("captions") or [])
            if not captions and images:
                act_img_paths = [
                    p for k, p in images.items()
                    if not k.startswith("物资") and isinstance(p, Path) and p.is_file()
                ]
                mat_img_paths = [
                    p for k, p in images.items()
                    if k.startswith("物资") and isinstance(p, Path) and p.is_file()
                ]
                facts = _activity.build_data(project, actual_activity, user=user,
                                             template=tpl.stem, for_llm=True)
                if act_img_paths:
                    captions = _caption.write_captions(act_img_paths, facts, style=style)
                if mat_img_paths:
                    mat_caps = _caption.write_captions(mat_img_paths, facts, style=style)
                    merged["物资图注"] = [item.get("caption", "") for item in mat_caps]
            if captions:
                merged.update(_caption.as_fill_data(captions))

    # 叙事类模板核心正文字段校验：避免纯模板填充（未传 task 且未给正文）静默产出空壳文档
    _REQUIRED_NARRATIVE: dict[str, tuple[str, tuple[str, ...]]] = {
        "计划书": ("plan", ("活动背景内容", "活动目的内容", "活动目标内容")),
        "简报": ("brief", ("导语", "过程正文")),
        "总结报告": ("summary", ("活动背景与目标", "活动实施过程")),
        "监督记录": ("supervision", ("监督内容",)),
    }
    from api.shared.domain import canonical_template_name as _canon_tpl
    canon_name = _canon_tpl(tpl.stem)
    req_spec = _REQUIRED_NARRATIVE.get(canon_name) or _REQUIRED_NARRATIVE.get(tpl.stem)
    strict_content = bool(body.get("strict_content", False))

    tmpdir: Path | None = None
    target = dst_rel
    if dry_run or strict_content or (auto_backup and dst_rel.is_file()):
        # 预演、严格内容校验或自动备份：先渲染到临时文件，检查通过且旧版备份完成后再落盘
        tmpdir = Path(tempfile.mkdtemp())
        target = tmpdir / dst_rel.name
    try:
        try:
            result = _fill.render(tpl, target, merged, images=images)
        except ValueError as exc:
            raise ApiError(400, "VALIDATION", str(exc))

        missing_narrative: list[str] = []
        if req_spec:
            suggested_task, req_fields = req_spec
            missing_set = set(result.get("missing") or [])
            missing_narrative = [f for f in req_fields if f in missing_set]
            if missing_narrative and strict_content:
                raise ApiError(
                    400,
                    "INCOMPLETE_CONTENT",
                    f"模板「{tpl.stem}」缺少核心正文字段：{'、'.join(missing_narrative)}",
                    f"请传 task=\"{suggested_task}\" 走 LLM 生成，或在 data 中补齐上述字段",
                )

        preview = _sw_preview(target)
        if not dry_run:
            if target != dst_rel:
                if auto_backup and dst_rel.is_file():
                    stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
                    trash_dir = act_dir / ".trash"
                    trash_dir.mkdir(parents=True, exist_ok=True)
                    backup_dst = trash_dir / f"{stamp}_{dst_rel.name}"
                    n = 1
                    while backup_dst.exists():
                        backup_dst = trash_dir / f"{stamp}-{n}_{dst_rel.name}"
                        n += 1
                    shutil.copy2(dst_rel, backup_dst)
                    backup_rel = backup_dst.relative_to(act_dir).as_posix()
                dst_rel.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, dst_rel)
            save_fill_cache(act_dir, dst_rel, merged)
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)

    rel = (Path("活动") / actual_activity / dst_rel.name).as_posix()
    detail = {"activity": actual_activity, "filled": result["filled"], "dry_run": dry_run}
    if template:
        detail["template"] = tpl.stem
    if task:
        detail["task"] = task
    if backup_rel:
        detail["backup_path"] = backup_rel
    ip = client_ip or _audit_mod.client_ip(request)
    if conn is not None:
        _audit_mod.audit(conn, user["id"], "sw_run", project=meta["name"], target=rel,
                         detail=detail, ip=ip)

    out = {
        "ok": True,
        "activity": actual_activity,
        "path": rel,
        "filled": result["filled"],
        "missing": result["missing"],
        "images": len(images),
        "preview": preview,
        "dry_run": dry_run,
    }
    if backup_rel:
        out["backup_path"] = backup_rel
    from . import calendar_sync as _calendar_sync
    if not dry_run and _calendar_sync.is_plan_template(tpl.stem):
        raw_time = (extra.get("活动时间")
                    or _activity.build_data(project, actual_activity, user=user,
                                            template=tpl.stem, for_llm=True).get("活动时间"))
        out["calendar_sync"] = _calendar_sync.sync_activity_calendar(
            project, act_dir, merged, raw_time=raw_time
        )
    warnings: list[str] = []
    unused = _fill.unused_data_keys(tpl, extra)
    if unused:
        warnings.extend(f"模板 {tpl.stem} 不存在占位符：{k}" for k in unused)
    if req_spec and missing_narrative:
        suggested_task, _ = req_spec
        out["incomplete_content"] = True
        warnings.append(
            f"模板「{tpl.stem}」缺少核心正文字段（{'、'.join(missing_narrative)}），"
            f"纯模板填充会产出空壳文档；建议传 task=\"{suggested_task}\" 走 LLM 生成，或在 data 中补齐正文字段"
        )
    # 核对活动编号前缀与立项月是否与项目规则一致，避免历史串号静默带入新文档
    try:
        from engine import coding as _coding
        act_code = str(merged.get("活动编号") or "").strip()
        if act_code:
            parsed = _coding.parse_code(act_code)
            pmeta = _projects.project_meta(meta["name"]) or {}
            proj_data = _projects.load_project(meta["name"]) or {}
            expected_org = _coding.prefix_for_project(proj_data, suite=suite)
            expected_month = pmeta.get("establish_month")
            if expected_org and parsed["prefix"] != expected_org:
                warnings.append(
                    f"活动编号机构前缀异常：当前 {act_code}（前缀 {parsed['prefix']}），"
                    f"与项目预期前缀 {expected_org} 不一致，请核对是否串号"
                )
            elif expected_month and int(parsed["establish_month"]) != int(expected_month):
                warnings.append(
                    f"活动编号立项月异常：当前 {act_code}（立项月 {parsed['establish_month']:03d}），"
                    f"与项目立项月 {int(expected_month):03d} 不一致，请核对是否串号"
                )
    except Exception:
        pass
    if warnings:
        out["warnings"] = warnings
    if task:
        out["self_check"] = self_check
        out["generated"] = {k: v for k, v in generated.items()
                            if not str(k).startswith("_")}
        # 交付完整性：本 task 该填的字段有没有真的落进模板。
        # self_check 只查文风用词与字数，查不出「生成了但没填进模板」这种丢内容问题。
        out["delivery"] = sw_delivery(result["missing"], task)
        # 轻量去 AI 味自动检测提示（纯本地正则，毫秒级，不阻断主流程）
        if task in ("plan", "brief", "summary") and preview:
            try:
                from engine import ai_tone as _ai_tone
                tone_rep = _ai_tone.detect_ai_tone(preview, doc_type=task)
                out["ai_tone"] = {
                    "issue_count": tone_rep["issue_count"],
                    "top_rules": sorted({f["rule"] for f in (tone_rep.get("findings") or [])})[:5],
                }
            except Exception:
                pass
    return out


def _sw_decode_upload(item):
    """把批量上传的一项（name + content_base64）解成 (文件名, 字节)。

    审计 P2 修复点：
      1) base64.b64decode 默认 validate=False，会把 `%%%%` 之类静默解成 0 字节；
         这里先做严格解码，失败再试一次去掉空白的宽松解码，仍失败就 400。
      2) 正常解码但内容为空 → 一律 400，绝不落 0 字节文件。
      3) 单文件超过 _ARCHIVE_MAX_BYTES → 413，避免一个请求占满磁盘。
    """
    if not isinstance(item, dict):
        raise ApiError(400, "VALIDATION", "files 的每一项必须是对象")
    filename = activity_upload_filename(item.get("name"))
    raw = str(item.get("content_base64") or "")
    try:
        content = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        try:
            content = base64.b64decode("".join(raw.split()), validate=True)
        except (binascii.Error, ValueError):
            raise ApiError(400, "INVALID_BASE64",
                           f"{filename} 的 content_base64 不是合法 Base64")
    if not content:
        raise ApiError(400, "EMPTY_CONTENT", f"{filename} 解码后为空（0 字节）")
    max_bytes = getattr(sys.modules.get("api.routes.agent"), "_ARCHIVE_MAX_BYTES", _ARCHIVE_MAX_BYTES)
    if len(content) > max_bytes:
        raise ApiError(413, "FILE_TOO_LARGE",
                       f"{filename} 超过单文件上限 {max_bytes // (1024 * 1024)} MB")
    return filename, content


def _atomic_write(dest: Path, content: bytes) -> None:
    """同目录临时文件 + fsync + os.replace，崩溃不会留下截断文件（审计 P2）。"""
    tmp = dest.with_name(f".{dest.name}.part")
    try:
        with open(tmp, "wb") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def _sw_batch_projects(body: dict, user) -> list[dict]:
    """批量操作的项目范围：指定项目或全部授权项目。"""
    project = str(body.get("project") or "").strip()
    items = _projects.list_projects()
    if project:
        meta = _sw_project_meta(project)
        check_project(user, meta["name"])
        return [meta]
    return [it for it in items if project_allowed(user, it)]


def execute_batch(action: str, params: dict, picked: list, body: dict,
                  request: Request, conn, user) -> dict:
    """批量核对 / 生成 / 上传。每项独立执行，单项失败不影响其余项。"""
    results: list[dict] = []
    for meta in _sw_batch_projects(body, user):
        name = str(meta["name"])
        try:
            act_dirs = _activities.list_existing_activities(
                Path(_projects.PROJECTS_ROOT) / name)
        except Exception as exc:
            log.warning("列出项目 %s 活动失败: %s", name, exc)
            act_dirs = []
        targets = [str(x) for x in picked] if picked else act_dirs
        for activity in targets:
            row = {"activity": activity, "project": name}
            try:
                if action == "check":
                    act_dir, _meta = _sw_activity_dir(name, activity, user, write=False)
                    check = _checks.check(act_dir)
                    # 补生成前置条件（审计 P1-7）：核对清单不含「有没有编号」，
                    # 但缺编号时 generate 必然失败，调用方据 check 无法预判。
                    issues = list(check.get("issues") or [])
                    try:
                        activity_require_code(act_dir)
                    except HTTPException:
                        issues.append({
                            "code": "CODE_MISSING",
                            "message": "activity.yaml 缺 code，无法生成材料",
                        })
                    row.update(status="ok", detail={
                        "complete": check.get("complete") and not issues,
                        "issues": issues,
                        "generatable": not any(
                            i.get("code") == "CODE_MISSING" for i in issues),
                    })
                elif action == "generate":
                    payload = {**params, "project": name, "activity": activity}
                    out = _sw_run_impl(payload, request, conn, user)
                    row.update(status="ok", detail={
                        "path": out["path"], "filled": out["filled"],
                        "missing": out["missing"]})
                elif action == "readme":
                    from engine import readme as _readme
                    _sw_activity_dir(name, activity, user, write=True)
                    written = _readme.write_activity_readme(name, activity)
                    row.update(status="ok", detail={
                        "written": bool(written),
                        "path": _readme.readme_filename(dirname=activity)})
                elif action == "backfill_code":
                    from datetime import datetime
                    from api.shared.domain import (
                        activity_yaml_data, allocate_activity_code,
                        update_activity_yaml,
                    )
                    from api.state import TZ
                    from engine import coding as _coding
                    act_dir, _meta = _sw_activity_dir(name, activity, user, write=True)
                    act_data = activity_yaml_data(act_dir)
                    cur_code = str(act_data.get("code") or "").strip()
                    if cur_code:
                        row.update(status="ok", detail={"code": cur_code, "skipped": True})
                    elif bool(params.get("dry_run", False)):
                        row.update(status="ok", detail={"would_fill": True, "dry_run": True})
                    else:
                        md = _coding.activity_date(act_data.get("活动时间")) or (
                            datetime.now(TZ).month, datetime.now(TZ).day)
                        new_code = allocate_activity_code(
                            conn, name, act_month=md[0], act_day=md[1], activity=activity)
                        if not new_code:
                            raise ApiError(400, "CODE_ALLOC_FAILED", "项目未配置编号规则或分配失败")
                        def _mut(d: dict, _c: str = new_code) -> dict:
                            d["code"] = _c
                            if not str(d.get("status") or "").strip():
                                d["status"] = "imported"
                            return d
                        update_activity_yaml(act_dir, _mut)
                        row.update(status="ok", detail={"code": new_code, "filled": True})
                elif action == "tidy":
                    from engine import tidy as _tidy
                    dry_run = bool(params.get("dry_run", True))
                    act_dir, _meta = _sw_activity_dir(name, activity, user, write=not dry_run)
                    plan_res = _tidy.plan(act_dir)
                    actions_list = plan_res.get("actions") or []
                    if dry_run or not actions_list:
                        row.update(status="ok", detail={
                            "dry_run": dry_run,
                            "planned": len(actions_list),
                            "unmatched": len(plan_res.get("unmatched") or [])})
                    else:
                        applied = _tidy.apply(act_dir, actions_list)
                        row.update(status="ok", detail={
                            "dry_run": False,
                            "moved": len(applied.get("applied") or applied.get("moved") or actions_list),
                            "errors": applied.get("errors") or []})
                else:  # upload
                    act_dir, _meta = _sw_activity_dir(name, activity, user, write=True)
                    files = params.get("files") or []
                    if not isinstance(files, list) or not files:
                        raise ApiError(400, "VALIDATION", "upload 需要 params.files")
                    sub = activity_sub_dir(act_dir, str(params.get("sub") or ""))
                    # 先全部解码校验，再落盘：避免前几个文件写成功、后面一个
                    # Base64 不合法时留下半批文件（审计 P2）。
                    decoded = [_sw_decode_upload(it) for it in files]
                    for filename, _content in decoded:
                        if (sub / filename).exists():
                            raise ApiError(409, "FILE_EXISTS",
                                           f"同名文件已存在：{filename}")
                    written = []
                    for filename, content in decoded:
                        _atomic_write(sub / filename, content)
                        written.append(filename)
                    try:
                        _audit(conn, user.get("id"), "sw_batch_upload",
                               target=f"活动/{activity}",
                               detail={"project": name, "uploaded": written})
                    except Exception as exc:  # noqa: BLE001 - 审计失败不影响上传
                        log.warning("记录 sw_batch_upload 审计日志失败 (%s/%s): %s", name, activity, exc)
                    row.update(status="ok", detail={"uploaded": written})
            except ApiError as exc:
                row.update(status="failed", detail={
                    "code": exc.code, "message": exc.message})
            except HTTPException as exc:
                row.update(status="failed", detail={
                    "code": "VALIDATION", "message": str(exc.detail)})
            except Exception as exc:
                row.update(status="failed", detail={
                    "code": "INTERNAL", "message": str(exc)})
            results.append(row)

    ok = sum(1 for r in results if r["status"] == "ok")
    return {"action": action, "total": len(results), "ok": ok,
            "failed": len(results) - ok, "results": results}


def unified_search(query: str, project: str, limit: int, user: dict) -> dict:
    """统一检索：文档台账 + Cognee 图谱。"""
    # _load_manifest / search_datasets / _legacy_project_name 留在 app.py（有外部引用），
    # 这里函数内延迟 import：api.app 在 import 本模块时还没执行完，模块级会循环。
    from api.shared.domain import _legacy_project_name
    from api.shared.domain import _load_manifest
    from api.routes.misc import search_datasets

    scopes = scopes_of(user, project)
    if not scopes:
        raise ApiError(403, "FORBIDDEN", "当前账号没有可检索的项目")

    results: list[dict] = []
    # 1) 文档台账：按文件名 / 分类 / 项目名做包含匹配，取 md 前 500 字做摘要
    manifest = _load_manifest()
    needle = query.lower()
    for token, entry in (manifest.get("files") or {}).items():
        if not isinstance(entry, dict) or entry.get("status") == "deleted":
            continue
        entry_project = _legacy_project_name(str(entry.get("project") or ""))
        if user.get("role") != "admin" and project_access(user, entry_project) is None:
            continue
        haystack = " ".join(str(entry.get(k) or "") for k in
                            ("name", "category", "project", "original_name"))
        if needle not in haystack.lower():
            continue
        snippet = ""
        md = entry.get("md")
        if md:
            try:
                md_path = (ROOT / md).resolve()
                if md_path.is_file():
                    snippet = md_path.read_text(encoding="utf-8", errors="ignore")[:500]
            except Exception as exc:
                log.debug("读取文档摘要失败 (%s): %s", md_path, exc)
                snippet = ""
        results.append({
            "source": "document",
            "path": str(entry.get("original") or entry.get("md") or token),
            "snippet": snippet or str(entry.get("name") or ""),
            "score": 1.0 if needle in str(entry.get("name") or "").lower() else 0.6,
        })

    # 2) Cognee 图谱：检索失败不阻断文档结果
    try:
        ok, output, _timeout = search_datasets(query, scopes, qtype="CHUNKS")
        if ok and output:
            results.append({
                "source": "cognee",
                "path": ",".join(scopes),
                "snippet": output[:500],
                "score": 0.8,
            })
    except Exception as exc:
        log.warning("Cognee 检索失败 (%s): %s", query, exc)

    # 3) 照片台账：项目数据集里一张照片只是清单里的一行，按文件名查命中很弱；
    # 台账里每张照片一条，单独检索才查得准。失败同样不阻断。
    ledger = ledger_scopes()
    if ledger:
        try:
            ok, output, _timeout = search_datasets(query, ledger, qtype="CHUNKS")
            if ok and output:
                results.append({
                    "source": "photo",
                    "path": ",".join(ledger),
                    "snippet": output[:500],
                    # 台账正文里直接出现问句原文（多半是落盘文件名）就是精确命中，
                    # 压过项目数据集的近似块
                    "score": PHOTO_LEDGER_EXACT_SCORE if query.lower() in output.lower() else PHOTO_LEDGER_BASE_SCORE,
                })
        except Exception as exc:
            log.warning("照片台账检索失败 (%s): %s", query, exc)

    results.sort(key=lambda item: item.get("score") or 0, reverse=True)
    return {"query": query, "results": results[:limit]}


def _project_level_suggestion(filename: str, project_dir: Path) -> dict | None:
    """不命中任何清单项时给一条改名建议。

    只做粗猜：把关键词逐个往文件名上试，命中最多关键词的那项优先；
    一个都猜不中就给通用格式，让调用方自己填清单项名。
    """
    name = str(filename or "")
    best, best_hits = None, 0
    for item in _project_checks.PROJECT_CHECKLIST:
        hits = sum(1 for kw in item["keywords"] if kw in name)
        if hits > best_hits:
            best, best_hits = item, hits
    stem = Path(name).stem
    suffix = Path(name).suffix or ".docx"
    stamp = datetime.now().strftime("%Y%m%d")
    if best:
        # 建议名 = {清单项关键词}-{原标题}-{日期}，关键词放最前便于自动匹配
        head = best["keywords"][0]
        return {
            "item": best["no"],
            "item_name": best["name"],
            "rename_to": f"{head}-{stem}-{stamp}{suffix}",
            "keywords": list(best["keywords"]),
        }
    return {
        "item": None,
        "item_name": None,
        "rename_to": f"清单项名称-{stem}-{stamp}{suffix}",
        "keywords": [],
        "hint": "文件名未命中任何清单项关键词，请按「清单项关键词-内容-日期」命名",
    }


def upload_project_file(project: str, file: UploadFile, user: dict, conn) -> dict:
    """上传项目级文件（不属于任何活动的资料）。"""
    meta = _sw_project_meta(project)
    ensure_write(user, meta["name"])          # 审计 P1-A：此前连角色都不查
    name = _sw_project_meta(meta["name"])  # 归一后重取，拿真实目录名
    project_dir = _projects._project_dir(name["name"])
    filename = activity_upload_filename(file.filename or "")

    root = project_dir
    # 命中清单项 → 落 报告/；否则落 其他/
    matched_item = None
    for item in _project_checks.PROJECT_CHECKLIST:
        if any(kw in filename for kw in item["keywords"]):
            matched_item = item
            break
    target_leaf = "报告" if matched_item else "其他"
    target_dir = root / target_leaf
    target_dir.mkdir(parents=True, exist_ok=True)

    dest = target_dir / filename
    if dest.exists():
        raise ApiError(409, "DUPLICATE_NAME", f"同名文件已存在：{filename}")

    max_mb = int(SETTINGS.upload.get("max_mb", 50))
    max_bytes = max_mb * 1024 * 1024
    size = 0
    try:
        with open(dest, "xb") as fh:
            while True:
                chunk = file.file.read(1 << 20)
                if not chunk:
                    break
                size += len(chunk)
                if size > max_bytes:
                    dest.unlink(missing_ok=True)
                    raise ApiError(413, "FILE_TOO_LARGE", f"文件超过 {max_mb} MB")
                fh.write(chunk)
    except FileExistsError:
        raise ApiError(409, "DUPLICATE_NAME", f"同名文件已存在：{filename}")

    rel = dest.relative_to(root).as_posix()
    out = {
        "stored": rel,
        "size": size,
        "matched": None,
    }
    if matched_item:
        out["matched"] = {"item": matched_item["no"], "name": matched_item["name"]}
    else:
        out["suggestion"] = _project_level_suggestion(filename, project_dir)

    _audit_mod.audit(conn, user["id"], "upload_project_file", project=meta["name"],
                     target=rel, detail={"size": size, "matched": bool(matched_item)},
                     ip="api")
    return out


def delete_activity_file(p: str, a: str, rel_in: str, request: Request,
                         user: dict, conn) -> dict:
    """删除活动内单个文件（软删除到 .trash/，可恢复）。"""
    from api.services.activity_files import ActivityFileError, soft_delete_file

    act_dir, _meta = activity_meta_or_404(p, a, user, write=True)
    try:
        rel_path, trash_path = soft_delete_file(act_dir, rel_in)
    except ActivityFileError as exc:
        raise ApiError(exc.status, exc.code, exc.message) from None

    _audit_mod.audit(conn, user["id"], "delete_activity_file", project=p,
                     target=rel_path,
                     detail={"activity": a, "via": "agent_api", "trash": trash_path},
                     ip=_audit_mod.client_ip(request))
    return {"ok": True, "path": rel_path, "trash": trash_path,
            "recover": "在活动页「回收站」可恢复；或调 POST .../trash/restore"}


def list_activity_trash(p: str, a: str, user: dict) -> dict:
    """列出活动回收站内容。"""
    from api.services.activity_files import list_trash_entries

    act_dir, _meta = activity_meta_or_404(p, a, user)
    items = [
        {"trash_path": e["trash"], "deleted_at": e["deleted_at"], "size": e["size"]}
        for e in list_trash_entries(act_dir)
    ]
    return {"total": len(items), "items": items}


def restore_activity_backup(
    project: str,
    activity: str,
    backup_rel: str,
    target_rel: str,
    user: dict,
    conn,
    *,
    client_ip: str = "",
) -> dict:
    """从活动 `.trash/` 备份原子恢复指定目标文件（供 Copilot 一键撤销使用）。"""
    from api.shared.dashboard_svc import invalidate_dashboard_cache

    act_dir, meta = _sw_activity_dir(project, activity, user, write=True)
    backup_in = str(backup_rel or "").strip().lstrip("/")
    target_in = str(target_rel or "").strip().lstrip("/")
    if not backup_in or not target_in:
        raise ApiError(400, "VALIDATION", "backup_path 与 target_path 必填")

    # 允许传 活动/<dirname>/<rel> 形式，自动剥离前缀
    prefix = f"活动/{act_dir.name}/"
    if target_in.startswith(prefix):
        target_in = target_in[len(prefix):]

    try:
        backup_path = safe_rel_path(act_dir, backup_in)
        target_path = safe_rel_path(act_dir, target_in)
    except HTTPException as exc:
        raise ApiError(400, "VALIDATION", str(exc.detail))

    act_resolved = act_dir.resolve()
    backup_parts = backup_path.relative_to(act_resolved).parts
    if not backup_parts or backup_parts[0] != ".trash":
        raise ApiError(400, "VALIDATION", "backup_path 必须位于活动 .trash/ 目录内")
    target_parts = target_path.relative_to(act_resolved).parts
    if not target_parts or target_parts[0] == ".trash":
        raise ApiError(400, "VALIDATION", "target_path 不能指向 .trash/ 目录")
    if not backup_path.is_file():
        raise ApiError(404, "BACKUP_NOT_FOUND", f"备份文件不存在：{backup_in}")

    swapped_backup_rel = ""
    if target_path.is_file():
        stamp = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
        swap_dst = act_dir / ".trash" / f"{stamp}_before_undo_{target_path.name}"
        swap_dst.parent.mkdir(parents=True, exist_ok=True)
        n = 1
        while swap_dst.exists():
            swap_dst = act_dir / ".trash" / f"{stamp}-{n}_before_undo_{target_path.name}"
            n += 1
        shutil.copy2(target_path, swap_dst)
        swapped_backup_rel = swap_dst.relative_to(act_dir).as_posix()

    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target_path.with_name(f".{target_path.name}.{os.getpid()}.restore.tmp")
    shutil.copy2(backup_path, tmp_path)
    os.replace(tmp_path, target_path)
    invalidate_dashboard_cache()

    rel_target = target_path.relative_to(act_resolved).as_posix()
    if conn is not None:
        _audit_mod.audit(
            conn,
            user["id"],
            "copilot_undo",
            project=meta["name"],
            target=f"活动/{act_dir.name}/{rel_target}",
            detail={"activity": act_dir.name, "backup_path": backup_in,
                    "replaced_backup": swapped_backup_rel},
            ip=client_ip or "api",
        )
    return {
        "ok": True,
        "project": meta["name"],
        "activity": act_dir.name,
        "restored_path": rel_target,
        "from_backup": backup_in,
        "replaced_backup": swapped_backup_rel,
    }
