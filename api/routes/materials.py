"""活动材料端点：核对、索引、模板填充、LLM 生成、图注。"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, HTTPException, Request

from api.deps import (current_user, db, project_access, require_project_write,
                      require_write)
from api.shared import audit as _audit_mod
from api.shared.domain import (activity_meta_or_404, activity_require_code,
                               activity_yaml_data, find_template,
                               project_meta_or_404)
from api.shared.paths import fill_output, safe_rel_path
from engine import activity as _activity
from engine import caption as _caption
from engine import checks as _checks
from engine import fill as _fill
from engine import ingest as _ingest
from engine import grounding as _grounding
from engine import llm as _llm
from engine import projects as _projects
from engine import readme as _readme
from api.state import TZ

router = APIRouter()

# LLM 生成进度（进程内）。一次调用 50~100 秒，前端轮询这个表来显示
# 「第几次生成 / 是否在自检重写」，避免用户以为卡死。
# 键：f"{项目}/{活动}"，值：{"stage","percent","started_at"}
_LLM_PROGRESS: dict[str, dict] = {}


def _progress_key(name: str, dirname: str) -> str:
    return f"{name}/{dirname}"


def _mark_generated(act_dir: Path) -> None:
    """生成落盘后把活动状态推进到 generated（覆盖保护依赖该状态判断）。

    只从 created（或空）起步，不倒退其它状态；活动锁内合并写，
    与 checks/ingest 等其它写者共用 .activity.lock（审计 R-02）。
    """
    from engine import ylock as _ylock

    def _mutate(data: dict):
        status = str(data.get("status") or "").strip().lower()
        if status not in ("", "created"):
            return None
        data["status"] = "generated"
        return data

    _ylock.update_yaml(act_dir / _ingest.ACTIVITY_YAML, _mutate, lock_dir=act_dir)
    from api.shared.dashboard_svc import invalidate_dashboard_cache
    invalidate_dashboard_cache()

# 带图归档件：生成时自动把活动照片插进「活动图片/物资图片/图注」区。
# 其它模板（签到表、决算表等）没有图位，不插图。
PHOTO_TEMPLATES = frozenset({"简报", "监督记录", "总结报告"})


def _resolve_photos(act_dir: Path, names) -> list[Path]:
    """把「文件名 / 相对路径」解析成活动目录里真实存在的图片。

    先按活动目录相对路径试，再按文件名在照片目录里递归找；找不到就跳过，
    不因为一张图缺失让整篇生成失败。
    """
    folder = act_dir / _caption.PHOTO_SUBDIR
    out: list[Path] = []
    for raw in names or []:
        name = str(raw or "").strip()
        if not name:
            continue
        try:
            target = safe_rel_path(act_dir, name)
        except Exception:      # noqa: BLE001 —— 非法路径当作文件名处理
            target = None
        if target is not None and target.is_file() \
                and target.suffix.lower() in _caption.IMAGE_EXTS:
            out.append(target)
            continue
        if folder.is_dir():
            hits = [p for p in folder.rglob(Path(name).name)
                    if p.is_file() and p.suffix.lower() in _caption.IMAGE_EXTS]
            if hits:
                out.append(sorted(hits)[0])
    return out


def _images_for_fill(act_dir: Path, template: Path, body: dict) -> dict:
    """给带图模板准备 {占位符: 图片}：显式 picked / materials 优先，否则自动挑图。"""
    picked = _resolve_photos(act_dir, body.get("picked"))
    materials = _resolve_photos(act_dir, body.get("materials"))
    if not picked:
        picked = _caption.pick_photos(act_dir)
    if not materials:
        materials = _caption.pick_material_photos(act_dir)
    if not picked and not materials:
        return {}
    return _caption.build_image_map(template, picked, materials)



@router.get("/api/projects/{name}/activities/{dirname}/check")
def api_check_activity(name: str, dirname: str, user=Depends(current_user),
                       ai_decide: bool = False, conn=Depends(db)):
    """15 项核对。返回 check() 的结果；ai_decide=true 时触发决策模型二次判定（带 3 层兜底）。"""
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=False)
    res = _checks.merge_review_status(_checks.check(act_dir),
                                      _checks.read_reviews(act_dir))
    if ai_decide:
        from api import user_creds as _uc
        from engine import llm_client as _llm_client
        dec_cfg = _uc.resolve_for_user(user["id"], "decision_llm", conn=conn) if conn is not None else None
        llm_cfg = _uc.resolve_for_user(user["id"], "llm", conn=conn) if conn is not None else None
        with _llm_client.decision_override_ctx(dec_cfg), _llm_client.llm_override_ctx(llm_cfg):
            res = _checks.decide_missing_items(act_dir, res)
    return res


@router.post("/api/projects/{name}/activities/{dirname}/readme")
def api_regen_readme(name: str, dirname: str, user=Depends(require_write)):
    """手动重生成单个活动的 README。内容没变时 written=False。"""
    require_write(user)
    activity_meta_or_404(name, dirname, user, write=True)
    try:
        written = _readme.write_activity_readme(name, dirname)
    except FileNotFoundError:
        raise HTTPException(404, f"活动目录不存在：{dirname}")
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, "written": written,
            "path": _readme.readme_filename(dirname=dirname)}


@router.patch("/api/projects/{name}/activities/{dirname}/check")
def api_set_na(name: str, dirname: str, body: dict,
               user=Depends(require_write)):
    """标记活动核对项不适用。body: {"not_applicable": [15, 3]}。

    只改 activity.yaml 的 not_applicable 字段，其余字段原样保留。
    """
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    raw = body.get("not_applicable") if isinstance(body, dict) else None
    if not isinstance(raw, list):
        raise HTTPException(400, "not_applicable 必须是数组")

    nos: set[int] = set()
    for value in raw:
        if isinstance(value, bool):
            raise HTTPException(400, f"核对序号非法：{value}")
        try:
            no = int(value)
        except (TypeError, ValueError):
            raise HTTPException(400, f"核对序号非法：{value}")
        if no < 1 or no > 15:
            raise HTTPException(400, f"核对序号超出范围 1-15：{no}")
        nos.add(no)

    def _mutate(data: dict) -> dict:
        data["not_applicable"] = sorted(nos)
        return data

    # 与 save_review 共用同一把活动锁：两者都改 activity.yaml 的不同字段，
    # 各自「读全量 → 改 → 覆盖写」在并发下会互相丢字段（审计 R-02）。
    from engine import ylock as _ylock
    _ylock.update_yaml(act_dir / _ingest.ACTIVITY_YAML, _mutate, lock_dir=act_dir)
    from api.shared.dashboard_svc import invalidate_dashboard_cache
    invalidate_dashboard_cache()
    return {"ok": True, "not_applicable": sorted(nos)}


@router.patch("/api/projects/{name}/activities/{dirname}/code")
def api_set_activity_code(name: str, dirname: str, body: dict,
                          user=Depends(require_write), conn=Depends(db)):
    """补写 / 修改活动编号。body: {"code": "CDXXA2026008-C-1111002"}。

    原来 activity.yaml 的 code 没有任何写入入口：生成材料时若缺 code 就返回
    CODE_MISSING，而提示里指的 PATCH 活动端点其实是重命名端点，强依赖
    new_name —— 按提示操作必然失败，活动一旦进入无编号状态就无法自愈
    （2026-11-24 客户端实测 16 个候选字段全部写不进去）。

    只改 code 一个字段，与 not_applicable / reviews 共用同一把活动锁。
    传空串或不传 code 且带 auto=true 时，按项目编号规则自动生成一个。
    """
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    code = str((body or {}).get("code") or "").strip()

    if not code:
        if not (body or {}).get("auto"):
            raise HTTPException(400, "code 不能为空（或传 auto=true 自动生成）")
        # 自动生成：按全机构号池分配（活动月日取 activity.yaml 的活动时间，
        # 取不到用今天），流水跨项目连续。
        from api.shared.domain import allocate_activity_code
        from engine import coding as _coding
        act = activity_yaml_data(act_dir)
        month_day = _coding.activity_date(act.get("活动时间"))
        if not month_day:
            month_day = (datetime.now(TZ).month, datetime.now(TZ).day)
        code = allocate_activity_code(conn, name, act_month=month_day[0],
                                     act_day=month_day[1], activity=dirname)

    # 编号格式校验：至少 6 位、含字母或数字，不含路径分隔符
    if len(code) < 6 or "/" in code or "\\" in code:
        raise HTTPException(400, f"编号格式非法：{code}")

    def _mutate(data: dict) -> dict:
        data["code"] = code
        if not str(data.get("status") or "").strip():
            data["status"] = "imported"
        return data

    from engine import ylock as _ylock
    _ylock.update_yaml(act_dir / _ingest.ACTIVITY_YAML, _mutate, lock_dir=act_dir)
    from api.shared.dashboard_svc import invalidate_dashboard_cache
    invalidate_dashboard_cache()
    return {"ok": True, "code": code}


@router.post("/api/projects/{name}/activities/backfill-code")
def api_backfill_codes(name: str, body: dict, user=Depends(require_write),
                       conn=Depends(db)):
    """给本项目里缺 code 的活动批量补编号。

    body: {"dry_run": true/false}（默认只预演）
    存量里有一批活动是旧版 split 建的、没有 activity.yaml，
    全部生成接口都报 CODE_MISSING。本接口按项目编号规则补齐。
    """
    meta = project_meta_or_404(name)
    require_project_write(user, meta)
    project_dir = Path(_projects.PROJECTS_ROOT) / name
    act_root = project_dir / "活动"
    if not act_root.is_dir():
        raise HTTPException(404, f"项目下没有活动目录：{name}")

    pending: list[tuple[str, Path, dict]] = []
    for d in sorted(act_root.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        act = activity_yaml_data(d)
        if str(act.get("code") or "").strip():
            continue
        pending.append((d.name, d, act))

    if bool((body or {}).get("dry_run", True)):
        return {"dry_run": True, "would_fill": [n for n, _d, _a in pending]}

    from api.shared.domain import allocate_activity_code
    from engine import coding as _coding
    filled: list[dict] = []
    for dirname, act_dir, act in pending:
        month_day = _coding.activity_date(act.get("活动时间"))
        if not month_day:
            month_day = (datetime.now(TZ).month, datetime.now(TZ).day)
        try:
            code = allocate_activity_code(conn, name, act_month=month_day[0],
                                          act_day=month_day[1], activity=dirname)
        except Exception:
            continue
        if not code:
            continue

        def _mutate(data: dict, _code: str = code) -> dict:
            data["code"] = _code
            if not str(data.get("status") or "").strip():
                data["status"] = "imported"
            return data

        from engine import ylock as _ylock
        _ylock.update_yaml(act_dir / _ingest.ACTIVITY_YAML, _mutate, lock_dir=act_dir)
        filled.append({"activity": dirname, "code": code})

    if filled:
        from api.shared.dashboard_svc import invalidate_dashboard_cache
        invalidate_dashboard_cache()
    return {"dry_run": False, "filled": filled, "total": len(filled)}


@router.post("/api/projects/{name}/activities/{dirname}/review")
def api_set_review(name: str, dirname: str, body: dict, request: Request,
                   user=Depends(require_write), conn=Depends(db)):
    """标记某个材料序号为已核对 / 已签字，或撤销。

    body: {"item": 1, "note": "...", "signed": false, "scan": "", "clear": false}
    """
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    if not isinstance(body, dict):
        raise HTTPException(400, "body 必须是对象")
    raw_item = body.get("item")
    if isinstance(raw_item, bool):
        raise HTTPException(400, f"核对序号非法：{raw_item}")
    try:
        item_no = int(raw_item)
    except (TypeError, ValueError):
        raise HTTPException(400, f"核对序号非法：{raw_item}")
    valid = {it["no"] for it in _checks.CHECKLIST} | {_checks.OTHER_ITEM["no"]}
    if item_no not in valid:
        raise HTTPException(400, f"核对序号超出范围 1-{_checks.OTHER_ITEM['no']}：{item_no}")

    scan = body.get("scan") or ""
    clear = bool(body.get("clear", False))
    try:
        record = _checks.save_review(
            act_dir, item_no,
            reviewed_by=str(user.get("real_name") or user.get("username") or ""),
            note=str(body.get("note") or ""),
            signed=bool(body.get("signed", False)),
            scan=str(scan),
            clear=clear,
        )
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    _audit_mod.audit(conn, user["id"], "review_material", project=name,
                     target=str(item_no),
                     detail={"activity": dirname, "clear": clear,
                             "signed": bool(body.get("signed", False)),
                             "scan": str(scan) or None},
                     ip=request.client.host)
    # 索引跟着核对记录走；写失败不影响主流程
    try:
        _readme.write_activity_readme(name, dirname)
    except Exception as exc:
        import logging; logging.getLogger(__name__).warning("ignored error: %s", exc)
    return {"ok": True, "item": item_no, "record": record}


def _reject_no_generate(tpl: Path) -> None:
    """决算表/报销单不允许生成 —— 必须人工按实际票据填。

    只在界面过滤不够：/fill 与 /api/sw/run 仍能生成空壳，
    用户拿去归档就是一份废纸（2026-11-24 审计实测）。
    """
    from api.shared.domain import canonical_template_name
    from api.shared.paths import NO_GENERATE
    canon = canonical_template_name(tpl.stem)
    reason = NO_GENERATE.get(tpl.stem) or NO_GENERATE.get(canon)
    if reason:
        raise HTTPException(400, f"该模板不支持生成：{tpl.stem} —— {reason}")


@router.post("/api/projects/{name}/activities/{dirname}/fill")
def api_activity_fill(name: str, dirname: str, body: dict, request: Request,
                      user=Depends(require_write), conn=Depends(db)):
    """模板填充：build_data → 合并 data → render → 写到活动目录。

    支持 dry_run=true：写到临时目录拿到 preview/filled/missing 后即删，不落盘。
    """
    import shutil
    import tempfile
    from api.shared.agent_ops import _sw_preview

    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    activity_require_code(act_dir)

    tpl = find_template(body.get("template"), suite=body.get("suite"))
    _reject_no_generate(tpl)
    extra = body.get("data") or {}
    if not isinstance(extra, dict):
        raise HTTPException(400, "data 必须是对象")
    dry_run = bool(body.get("dry_run", False))
    dst = fill_output(act_dir, body, tpl, check_overwrite=not dry_run)

    # 传模板名：满意度调查表/汇总表的「年月日」取活动日期，不取打印日
    merged = _activity.build_data(name, dirname, extra=extra, user=user,
                                  template=tpl.stem)
    unused = _fill.unused_data_keys(tpl, extra)
    warnings = [f"模板 {tpl.stem} 不存在占位符：{k}" for k in unused]

    tmpdir: Path | None = None
    target = dst
    if dry_run:
        tmpdir = Path(tempfile.mkdtemp())
        target = tmpdir / dst.name
    try:
        try:
            result = _fill.render(tpl, target, merged)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        preview = _sw_preview(target) if dry_run else ""
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)

    rel = dst.relative_to(act_dir.resolve()).as_posix()
    if dry_run:
        out = {"dry_run": True, "path": rel, "filled": result["filled"],
               "missing": result["missing"], "preview": preview}
        if warnings:
            out["warnings"] = warnings
        return out

    _audit_mod.audit(conn, user["id"], "fill_template", project=name, target=rel,
                     detail={"activity": dirname, "template": tpl.stem,
                              "filled": result["filled"]}, ip=request.client.host)
    _mark_generated(act_dir)
    out = {"path": rel, "filled": result["filled"],
           "missing": result["missing"]}
    if warnings:
        out["warnings"] = warnings
    from api.shared import calendar_sync as _calendar_sync
    if _calendar_sync.is_plan_template(tpl.stem):
        raw_time = (extra.get("活动时间")
                    or _activity.build_data(name, dirname, user=user,
                                            template=tpl.stem, for_llm=True).get("活动时间"))
        out["calendar_sync"] = _calendar_sync.sync_activity_calendar(
            name, act_dir, merged, raw_time=raw_time
        )
    return out


@router.post("/api/projects/{name}/activities/{dirname}/llm")
def api_activity_llm(name: str, dirname: str, body: dict, request: Request,
                     user=Depends(require_write), conn=Depends(db)):
    """LLM 生成：提取 facts → llm.write()，结果直接返回，不落盘。"""
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)

    task = str(body.get("task") or "").strip()
    if not task:
        raise HTTPException(400, "缺 task")
    style = str(body.get("style") or "")
    facts = _activity.build_data(name, dirname, user=user)
    # 冷化：从项目书/协议/知识库取事实注入 prompt，避免模型凭空编内容
    ctx = _grounding.build_context(
        Path(_projects.PROJECTS_ROOT) / name, name,
        str(facts.get("活动名称") or task))
    context_block = _grounding.render_prompt_block(ctx)
    key = _progress_key(name, dirname)

    def _on_progress(stage: str, percent: int) -> None:
        _LLM_PROGRESS[key] = {"stage": stage, "percent": percent,
                              "task": task, "ts": datetime.now(TZ).isoformat()}

    _on_progress("generating", 5)
    from .. import user_creds as _uc
    from engine import llm_client as _llm_client
    try:
        with _llm_client.llm_override_ctx(_uc.resolve_for_user(user["id"], "llm", conn=conn)):
            result = _llm.write(task, facts, style=style, on_progress=_on_progress,
                                context_block=context_block)
    except ValueError as exc:
        _LLM_PROGRESS.pop(key, None)
        raise HTTPException(400, str(exc))
    except _llm.LLMError as exc:
        _LLM_PROGRESS.pop(key, None)
        raise HTTPException(502, f"LLM 生成失败：{exc}")
    finally:
        _LLM_PROGRESS.pop(key, None)

    # 生成结果留档：一次调用 100~240 秒，不能让用户每次重开弹窗都重新生成。
    # 存到活动目录 _llm/<task>.json，下次打开弹窗直接读回来编辑（2026-11-23）。
    _save_llm_result(act_dir, task, style, result)

    _audit_mod.audit(conn, user["id"], "llm_generate", project=name, target=task,
                     detail={"activity": dirname, "style": style},
                     ip=request.client.host)
    return {"task": task, "style": style, "result": result,
            "grounding": _grounding.summarize(ctx["docs"], ctx["kb"])}


# LLM 生成结果留档目录（活动目录下）
LLM_CACHE_DIR = "_llm"
# 只缓存内容字段；_check/_rewrites 是内部元信息，一并存下来便于回看自检结果
_LLM_CACHE_EXTS = (".json",)


def _llm_cache_path(act_dir: Path, task: str) -> Path:
    """活动目录 _llm/<task>.json。task 做文件名白名单，防路径穿越。"""
    safe = "".join(ch for ch in str(task) if ch.isalnum() or ch in "_-")
    return Path(act_dir) / LLM_CACHE_DIR / f"{safe or 'task'}.json"


def _save_llm_result(act_dir: Path, task: str, style: str, result: dict) -> None:
    """把生成结果写盘；失败不影响主流程（结果已经返回给用户了）。"""
    try:
        from engine import ylock as _ylock
        path = _llm_cache_path(act_dir, task)
        payload = {
            "task": task,
            "style": style,
            "saved_at": datetime.now(TZ).isoformat(timespec="seconds"),
            "result": result,
        }
        _ylock.atomic_write_text(
            path, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    except Exception:
        pass          # 留档失败不该让生成白跑


@router.get("/api/projects/{name}/activities/{dirname}/llm-cache")
def api_llm_cache(name: str, dirname: str, task: str = "",
                  user=Depends(current_user)):
    """读上次的 LLM 生成结果：{exists, task, style, saved_at, result}。

    没传 task 时列出该活动所有已留档的任务；传了就读那一份。
    """
    act_dir, _meta = activity_meta_or_404(name, dirname, user)
    base = Path(act_dir) / LLM_CACHE_DIR
    if not task:
        tasks = []
        if base.is_dir():
            for f in sorted(base.glob("*.json")):
                try:
                    d = json.loads(f.read_text(encoding="utf-8"))
                except Exception:
                    continue
                tasks.append({"task": d.get("task") or f.stem,
                              "style": d.get("style") or "",
                              "saved_at": d.get("saved_at") or ""})
        return {"exists": bool(tasks), "tasks": tasks}
    path = _llm_cache_path(act_dir, task)
    if not path.is_file():
        return {"exists": False}
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {"exists": False}
    return {"exists": True, "task": d.get("task") or task,
            "style": d.get("style") or "", "saved_at": d.get("saved_at") or "",
            "result": d.get("result") or {}}


@router.get("/api/projects/{name}/activities/{dirname}/llm-progress")
def api_llm_progress(name: str, dirname: str, user=Depends(current_user)):
    """LLM 生成进度：{stage, percent}，没有正在跑的任务返回 {running: false}。

    一次 LLM 调用实测 50~100 秒（含文风自检重写）。前端生成期间轮询这里，
    把「生成中」细化成「第 1 次生成中 / 正在自检 / 第 2 次重写中」。
    """
    rec = _LLM_PROGRESS.get(_progress_key(name, dirname))
    if not rec:
        return {"running": False}
    return {"running": True, **rec}


@router.post("/api/projects/{name}/activities/{dirname}/llm-fill")
def api_activity_llm_fill(name: str, dirname: str, body: dict, request: Request,
                          user=Depends(require_write), conn=Depends(db)):
    """LLM 生成 + 落盘：llm.write() → 合并进 build_data() → fill.render()。

    支持 dry_run=true：写到临时目录拿到 preview/filled/missing 后即删，不落盘。
    """
    import shutil
    import tempfile
    from api.shared.agent_ops import _sw_preview
    from api.shared.domain import canonical_template_name

    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)

    task = str(body.get("task") or "").strip()
    if not task:
        raise HTTPException(400, "缺 task")
    tpl = find_template(body.get("template"), suite=body.get("suite"))
    _reject_no_generate(tpl)
    style = str(body.get("style") or "")
    dry_run = bool(body.get("dry_run", False))
    dst = fill_output(act_dir, body, tpl, check_overwrite=not dry_run)

    facts = _activity.build_data(name, dirname, user=user, template=tpl.stem,
                                 for_llm=True)
    ctx = _grounding.build_context(
        Path(_projects.PROJECTS_ROOT) / name, name,
        str(facts.get("活动名称") or task))
    from .. import user_creds as _uc
    from engine import llm_client as _llm_client
    try:
        with _llm_client.llm_override_ctx(_uc.resolve_for_user(user["id"], "llm", conn=conn)):
            generated = _llm.write(task, facts, style=style,
                                   context_block=_grounding.render_prompt_block(ctx))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except _llm.LLMError as exc:
        raise HTTPException(502, f"LLM 生成失败：{exc}")

    # 默认启用轻量去 AI 味后处理（事实零篡改护栏 + 异常静默降级不阻断出件）
    de_ai_stats = None
    if body.get("de_ai", True) and isinstance(generated, dict):
        try:
            from engine import ai_tone as _ai_tone
            dt_map = {"plan": "plan", "brief": "brief", "summary": "summary",
                      "supervision": "supervision", "notice": "notice", "report": "report"}
            dt_key = dt_map.get(task, "summary")
            generated, de_ai_stats = _ai_tone.polish_generated_fields(generated, dt_key)
        except Exception:  # noqa: BLE001
            de_ai_stats = {"skipped": True}

    merged = _activity.build_data(name, dirname, extra=generated, user=user,
                                  template=tpl.stem)
    # 带图模板（简报 / 监督记录 / 机构B 08新闻稿模板等）顺手插图：图注来自 generated["图注"]，
    # 照片优先用 body.picked，没给就按文件名自动挑。
    canon_stem = canonical_template_name(tpl.stem)
    images = _images_for_fill(act_dir, tpl, body) \
        if (tpl.stem in PHOTO_TEMPLATES or canon_stem in PHOTO_TEMPLATES) else {}
    if images:
        captions = generated.get("图注") if isinstance(generated, dict) else None
        if isinstance(captions, list) and captions:
            merged.update(_caption.as_fill_data(
                [{"caption": str(c)} for c in captions]))

    tmpdir: Path | None = None
    target = dst
    if dry_run:
        tmpdir = Path(tempfile.mkdtemp())
        target = tmpdir / dst.name
    try:
        try:
            result = _fill.render(tpl, target, merged, images=images)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        preview = _sw_preview(target) if dry_run else ""
    finally:
        if tmpdir is not None:
            shutil.rmtree(tmpdir, ignore_errors=True)

    rel = dst.relative_to(act_dir.resolve()).as_posix()
    if dry_run:
        return {"dry_run": True, "path": rel, "filled": result["filled"],
                "missing": result["missing"], "generated": generated,
                "images": len(images), "preview": preview}

    _audit_mod.audit(conn, user["id"], "llm_fill", project=name, target=rel,
                     detail={"activity": dirname, "task": task,
                              "template": tpl.stem, "images": len(images)},
                     ip=request.client.host)
    _mark_generated(act_dir)
    out = {"path": rel, "filled": result["filled"],
           "missing": result["missing"], "generated": generated,
           "images": len(images)}
    if de_ai_stats is not None:
        out["de_ai"] = de_ai_stats
    from api.shared import calendar_sync as _calendar_sync
    if _calendar_sync.is_plan_template(tpl.stem):
        raw_time = ((generated.get("活动时间") if isinstance(generated, dict) else None)
                    or facts.get("活动时间"))
        out["calendar_sync"] = _calendar_sync.sync_activity_calendar(
            name, act_dir, merged, raw_time=raw_time
        )
    return out


@router.post("/api/projects/{name}/activities/{dirname}/captions")
def api_activity_captions(name: str, dirname: str, body: dict,
                          user=Depends(require_write)):
    """生成图注：picked 为空时由程序按文件名挑图。"""
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)

    sub = str(body.get("sub") or _caption.PHOTO_SUBDIR).strip()
    style = str(body.get("style") or "")
    picked = body.get("picked") or []
    if not isinstance(picked, list):
        raise HTTPException(400, "picked 必须是文件名数组")

    folder = safe_rel_path(act_dir, sub)
    if picked:
        photos: list[Path] = []
        for raw in picked:
            target = safe_rel_path(folder, str(raw).strip())
            if target.is_file() and target.suffix.lower() in _caption.IMAGE_EXTS:
                photos.append(target)
        if not photos:
            raise HTTPException(400, "勾选的照片都不存在")
    else:
        photos = _caption.pick_photos(act_dir, sub)
    if not photos:
        raise HTTPException(404, f"没有可用的照片：{sub}")

    facts = _activity.build_data(name, act_dir.name, user=user)
    if body.get("async"):
        from fastapi.responses import JSONResponse
        from api.shared.sw_tasks import submit_task

        task_id = submit_task(
            _caption.write_captions, photos, facts,
            owner_user_id=user.get("id"), style=style,
        )
        return JSONResponse(status_code=202,
                            content={"task_id": task_id, "status": "pending"})
    try:
        return _caption.write_captions(photos, facts, style=style)
    except _llm.LLMError as exc:
        raise HTTPException(502, f"图注生成失败：{exc}")


@router.post("/api/projects/{name}/activities/{dirname}/captions/fill")
def api_captions_fill(name: str, dirname: str, body: dict,
                      user=Depends(require_write)):
    """把图注（和照片）填进模板的 {{图注_N}}，返回 {path, filled, missing, images}。

    带图模板（简报 / 监督记录）会顺带插图：body.picked 显式指定照片就用它们，
    没指定就按文件名自动挑；图注与照片按顺序一一对应。
    """
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)

    from api.shared.photos import parse_captions
    raw = body.get("captions")
    if not isinstance(raw, list) or not raw:
        raise HTTPException(400, "captions 不能为空")
    captions = parse_captions(raw)
    if not captions:
        raise HTTPException(400, "captions 里没有有效图注")

    from api.shared.agent_ops import load_fill_cache, save_fill_cache

    tpl = find_template(body.get("template"), suite=body.get("suite"))
    merge = bool(body.get("merge", True))
    dst = fill_output(act_dir, body, tpl, check_overwrite=not merge)
    cached = load_fill_cache(act_dir, dst, tpl.stem) if merge else {}
    if cached:
        # 优先用空白模板 + 缓存正文 + 新图注合并渲染：既保留正文，又完整保留 {{图注_N}} 与插图槽位
        data = _activity.build_data(name, act_dir.name, user=user, template=tpl.stem)
        data.update(cached)
        data.update(_caption.as_fill_data(captions))
        src_tpl = tpl
    elif merge and dst.is_file() and dst.suffix.lower() == ".docx":
        data = _caption.as_fill_data(captions)
        src_tpl = dst
    else:
        data = _activity.build_data(name, act_dir.name, user=user, template=tpl.stem)
        data.update(_caption.as_fill_data(captions))
        src_tpl = tpl
    from api.shared.domain import canonical_template_name
    canon_stem = canonical_template_name(tpl.stem)
    images = _images_for_fill(act_dir, tpl, body) \
        if (tpl.stem in PHOTO_TEMPLATES or canon_stem in PHOTO_TEMPLATES) else {}
    try:
        result = _fill.render(src_tpl, dst, data, images=images)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    if cached or not (merge and src_tpl == dst):
        save_fill_cache(act_dir, dst, data)

    return {"path": dst.relative_to(act_dir.resolve()).as_posix(),
            "filled": result["filled"], "missing": result["missing"],
            "images": len(images)}


@router.post("/api/projects/{name}/activities/{dirname}/images/fill")
def api_images_fill(name: str, dirname: str, body: dict, request: Request,
                    user=Depends(require_write), conn=Depends(db)):
    """插图落盘：build_data + 图注 + 照片 → 生成一份带图的 docx。

    body：
      template  模板名（简报 / 监督记录）
      picked    活动照片，文件名或相对路径数组；留空自动按文件名挑
      materials 物资照片（水果、劳保手套等），同上
      captions  可选，[{"file","caption"}]，按顺序填 {{图注_N}}
      output / force 同其它生成端点
    返回 {path, filled, missing, images}。
    """
    require_write(user)
    act_dir, _meta = activity_meta_or_404(name, dirname, user, write=True)
    activity_require_code(act_dir)

    tpl = find_template(body.get("template"), suite=body.get("suite"))
    _reject_no_generate(tpl)
    if tpl.suffix.lower() != ".docx":
        raise HTTPException(400, "只有 docx 模板支持插图")
    dst = fill_output(act_dir, body, tpl)

    extra = body.get("data") or {}
    if not isinstance(extra, dict):
        raise HTTPException(400, "data 必须是对象")
    from api.shared.photos import parse_captions
    data = _activity.build_data(name, act_dir.name, extra=extra, user=user,
                                template=tpl.stem)

    captions = parse_captions(body.get("captions") or [])
    if captions:
        data.update(_caption.as_fill_data(captions))

    images = _images_for_fill(act_dir, tpl, body)
    try:
        result = _fill.render(tpl, dst, data, images=images)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    rel = dst.relative_to(act_dir.resolve()).as_posix()
    _audit_mod.audit(conn, user["id"], "fill_images", project=name, target=rel,
                     detail={"activity": dirname, "template": tpl.stem,
                             "images": len(images)},
                     ip=request.client.host)
    _mark_generated(act_dir)
    return {"path": rel, "filled": result["filled"],
            "missing": result["missing"], "images": len(images)}
