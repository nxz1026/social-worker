"""杂项与运维端点：检索、生成、索引刷新、模板、飞书同步、Cognee、仪表盘。"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import urllib.request
from datetime import datetime
from pathlib import Path

from fastapi import (APIRouter, BackgroundTasks, Depends, File, HTTPException,
                     Request, UploadFile)
from api.deps import (can_write, current_user, db, ensure_write, ledger_scopes, project_short,
                      require_admin, scopes_of)
from api.errors import ApiError
from api.shared import audit as _audit_mod
from api.shared.domain import (DEFAULT_TEMPLATE_SUITE,
                               activity_yaml_data, list_template_suites,
                               project_allowed, template_library,
                               validate_suite_name)
from api.state import (ROOT, SCRIPTS, SETTINGS, TEMPLATES_DIR, TYPE_MAP, TZ,
                       _ARCHIVE_MAX_BYTES)
from engine import checks as _checks
from engine import cognee_index as _cognee_index
from engine import fill as _fill
from engine import projects as _projects
from engine import readme as _readme

router = APIRouter()


def llm_chat(prompt: str, max_tokens: int | None = None,
             llm_override: dict | None = None) -> tuple[str, str]:
    """调上游 LLM。三个参数：base_url / api_key / model_id。

    优先级：用户级覆盖 > 环境变量 > config/api.yaml 的 llm 段 > 服务端 .env。
    返回 (正文, finish_reason)。
    """
    max_tokens = max_tokens or int(SETTINGS.llm["max_tokens"])
    ov = llm_override or {}
    env: dict[str, str] = {}
    env_file = ROOT / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")

    def pick(key: str, *env_names: str) -> str:
        if ov.get(key):
            return str(ov[key]).strip()
        for name in env_names:
            val = os.environ.get(name)
            if val:
                return val
        val = SETTINGS.llm.get(key)
        if val:
            return str(val)
        for name in env_names:
            if env.get(name):
                return env[name]
        return ""

    base_url = pick("base_url", "LLM_BASE_URL", "LLM_ENDPOINT")
    api_key = pick("api_key", "LLM_API_KEY")
    model_id = pick("model_id", "LLM_MODEL_ID", "LLM_MODEL").split("/")[-1]
    if not base_url or not api_key or not model_id:
        raise RuntimeError(
            "LLM 未配置：在 config/api.yaml 的 llm 段填 base_url / api_key / model_id，"
            "或设置环境变量 LLM_BASE_URL / LLM_API_KEY / LLM_MODEL_ID")

    body = {"model": model_id,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": float(SETTINGS.llm["temperature"]),
            "max_tokens": max_tokens}
    req = urllib.request.Request(
        base_url.rstrip("/") + "/chat/completions",
        data=json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {api_key}",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(
                req, timeout=int(SETTINGS.llm["timeout_seconds"])) as resp:
            data = json.loads(resp.read().decode())
    except Exception as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, socket.timeout):
            raise TimeoutError(str(exc))
        raise

    choice = (data.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content") or ""
    finish = str(choice.get("finish_reason") or "")
    if not content:
        usage = data.get("usage") or {}
        reasoning = (usage.get("completion_tokens_details") or {}).get("reasoning_tokens")
        raise RuntimeError(
            f"上游没有返回正文（finish_reason={finish}, reasoning_tokens={reasoning}）")
    return content, finish


def search_datasets(query: str, datasets: list[str],
                    qtype: str | None = None) -> tuple[bool, str, bool]:
    """按数据集逐个检索并合并。cognee 一次只认一个数据集名。

    qtype 为空时沿用 cognee 的 auto（含日期会走 TEMPORAL，返回合成答案而非素材）；
    生成文书要的是可引用的原文片段，因此固定传 CHUNKS。
    返回 (ok, 合并文本, 是否全部超时)。
    """
    oks, outs, timeouts = [], [], 0
    for ds in datasets:
        # 选项在前、`--` 后再放 query：避免以 `-` 开头的检索词被 argparse 当成参数
        cmd = ["python3", str(SCRIPTS / "cognee.py"), "search", "--dataset", ds]
        if qtype:
            cmd += ["--type", qtype]
        cmd += ["--", query]
        try:
            proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True,
                                  text=True,
                                  timeout=int(SETTINGS.search["timeout_seconds"]))
        except subprocess.TimeoutExpired:
            timeouts += 1
            continue
        oks.append(proc.returncode == 0)
        # 取开头：cognee 输出里得分最高的片段在前，原来取尾部等于只把
        # 得分最低的几条喂给 LLM。
        text = re.sub(r"<[^>]+>", "", proc.stdout[:int(SETTINGS.search["snippet_chars"])]).strip()
        if text:
            outs.append(text)
    all_timeout = bool(datasets) and timeouts == len(datasets)
    return (any(oks) if oks else True), "\n\n".join(outs), all_timeout


@router.get("/api/search")
def search(q: str, project: str = "", user=Depends(current_user)):
    datasets = scopes_of(user, project) + ledger_scopes()
    if not datasets:
        raise HTTPException(403, "当前账号没有可检索的项目")
    ok, out, all_timeout = search_datasets(q, datasets)
    if all_timeout:
        # BUG-05：检索超时按无结果返回，不拖死调用方
        return {"ok": True, "output": "", "note": "检索超时，已按无结果返回"}
    return {"ok": ok, "output": out, "datasets": datasets}


@router.post("/api/generate")
def generate(body: dict, request: Request, user=Depends(current_user),
             conn=Depends(db)):
    doc_type = body.get("type") or ""
    context = body.get("context") or ""
    tpl_key = TYPE_MAP.get(doc_type)
    if not tpl_key:
        raise HTTPException(400, f"不支持的文书类型：{doc_type}")
    # 授权判断放在任何文件 I/O 之前：零项目用户必须稳定拿到 403，
    # 而不是因模板缺失等因素先撞 500（审计 N-01）。
    project = (body.get("project") or "").strip()
    datasets = scopes_of(user, project)
    if not datasets:
        raise HTTPException(403, "当前账号没有可用的项目")
    # 2026-12-05 审计 P2：生成会消耗外部 LLM 额度并提交项目上下文，
    # 与其它生成端点同口径——只读 Key / viewer 一律拒绝。
    if not project:
        raise HTTPException(400, "生成文书必须指定 project")
    try:
        ensure_write(user, project)
    except ApiError as exc:
        raise HTTPException(exc.status_code, exc.message) from None

    tpl_path = TEMPLATES_DIR / f"{tpl_key}.md"
    if not tpl_path.is_file():
        from api.state import REPO_ROOT
        fallback_tpl = REPO_ROOT / "config" / "md_templates" / f"{tpl_key}.md"
        if fallback_tpl.is_file():
            tpl_path = fallback_tpl
        else:
            raise HTTPException(404, f"文书模板未配置：{tpl_key}")
    template = tpl_path.read_text(encoding="utf-8")

    # 检索素材：显式 project 优先，否则合并全部授权项目
    search_out = ""
    if context:
        _, search_out, _ = search_datasets(context, datasets, qtype="CHUNKS")
        search_out = search_out[-int(SETTINGS.search["material_chars"]):]

    prompt = f"""你是社工文书生成助手。根据以下模板和素材，生成一份{doc_type}。

## 模板
{template}

## 素材（知识库检索结果，引用时标注来源）
{search_out or "（无检索素材）"}

## 用户要求
{context or "（无额外要求）"}

要求：
- 严格按模板结构填充
- 引用素材中的政策与案例，标注来源
- 不编造政策文号、统计数据、案例细节
- 正文 ≤14,000 字
- 直接输出文书正文，不要额外说明"""

    import traceback
    from .. import user_creds as _uc
    try:
        content, finish = llm_chat(prompt, llm_override=_uc.resolve_for_user(user["id"], "llm", conn=conn))
    except (TimeoutError, socket.timeout) as exc:
        traceback.print_exc()
        raise HTTPException(504, f"生成超时（LLM 未在限时内返回）：{exc}")
    except Exception as exc:
        traceback.print_exc()
        raise HTTPException(500, f"生成失败：{exc}")
    _audit_mod.audit(conn, user["id"], "generate", target=doc_type,
          detail={"context": context[:200], "project": project,
                  "finish_reason": finish},
          ip=request.client.host)
    return {"ok": True, "content": content, "truncated": finish == "length",
            "finish_reason": finish}


@router.post("/api/readme/refresh")
def api_refresh_all_readme(user=Depends(require_admin)):
    require_admin(user)
    result = _readme.refresh_all()
    return {"written": len(result["written"]), "skipped": result["skipped"]}


def _run_feishu_sync(projects: list[str] | str, user_id: int | None = None) -> list[dict]:
    """后台任务：飞书同步（按用户解析凭据并仅同步指定项目）。"""
    from .. import user_creds as _uc
    creds = _uc.resolve_for_user(user_id, "feishu") if user_id is not None else {}
    from engine import feishu_sync as mod
    target_list = [projects] if isinstance(projects, str) else list(projects)
    # 临时注入用户飞书凭据到环境变量（若脚本支持或 lark-cli 读取）
    old_id = os.environ.get("FEISHU_APP_ID")
    old_sec = os.environ.get("FEISHU_APP_SECRET")
    try:
        if creds.get("app_id"):
            os.environ["FEISHU_APP_ID"] = creds["app_id"]
        if creds.get("app_secret"):
            os.environ["FEISHU_APP_SECRET"] = creds["app_secret"]
        results = []
        for p in target_list:
            results.extend(mod.sync(p) or [])
        return results
    finally:
        if old_id is None:
            os.environ.pop("FEISHU_APP_ID", None)
        else:
            os.environ["FEISHU_APP_ID"] = old_id
        if old_sec is None:
            os.environ.pop("FEISHU_APP_SECRET", None)
        else:
            os.environ["FEISHU_APP_SECRET"] = old_sec


def _run_cognee_index(project: str) -> dict:
    """后台任务：Cognee 入库。单独成函数，测试可 monkeypatch。"""
    from engine import cognee_sync
    return cognee_sync.run(ROOT, project)


def _activity_mtime(act_dir: Path) -> float:
    """活动目录的最近改动时间：取目录本身与所有文件 mtime 的最大值。"""
    latest = act_dir.stat().st_mtime
    for p in act_dir.rglob("*"):
        if p.is_file():
            latest = max(latest, p.stat().st_mtime)
    return latest


from api.shared.paths import NO_GENERATE as _NO_GENERATE  # noqa: E402


@router.get("/api/template-suites")
def api_template_suites(user=Depends(current_user)):
    """列出所有可用模板套及默认模板套。"""
    return {
        "suites": list_template_suites(),
        "default": DEFAULT_TEMPLATE_SUITE,
    }


@router.get("/api/templates")
def api_templates(suite: str | None = None, user=Depends(current_user)):
    """列指定模板套下的 docx/xlsx 及占位符（默认益嘉仁）。"""
    suite_name = validate_suite_name(suite)
    suite_dir = template_library() / suite_name
    out: list[dict] = []
    if not suite_dir.is_dir():
        return out
    for p in sorted(suite_dir.iterdir(), key=lambda x: x.name):
        if not p.is_file() or p.suffix.lower() not in (".docx", ".xlsx"):
            continue
        try:
            placeholders = _fill.scan_placeholders(p)
        except Exception:
            # 单个模板损坏不该让整个列表 500
            placeholders = []
        from api.shared.domain import canonical_template_name
        name = p.stem
        canon = canonical_template_name(name)
        reason = _NO_GENERATE.get(name) or _NO_GENERATE.get(canon, "")
        out.append({"name": name,
                    "suite": suite_name,
                    "kind": p.suffix.lower().lstrip("."),
                    "placeholders": placeholders,
                    # 有些模板只用于「上传后校验」，不该出现在生成列表里：
                    # 决算表与报销单必须由人按实际票据填写，系统生成出来的一次性
                    # 都是空壳（2026-11-24 用户明确要求）。
                    "fillable": not bool(reason),
                    "reason": reason})
    return out


@router.post("/api/template-suites")
def api_create_template_suite(body: dict, user=Depends(require_admin), conn=Depends(db)):
    """新建模板套（仅 admin）。"""
    raw = str(body.get("name") or "").strip()
    if not raw:
        raise HTTPException(400, "模板套名称不能为空")
    suite_name = validate_suite_name(raw)
    suite_dir = template_library() / suite_name
    if suite_dir.exists():
        raise HTTPException(409, f"模板套已存在：{suite_name}")
    suite_dir.mkdir(parents=True, exist_ok=True)
    _audit_mod.audit(conn, user["id"], "create_template_suite", target=suite_name)
    return {"ok": True, "suite": suite_name}


@router.post("/api/template-suites/{suite}/templates")
def api_upload_template(suite: str, file: UploadFile = File(...),
                        user=Depends(require_admin), conn=Depends(db)):
    """向指定模板套上传模板文件（.docx/.xlsx，仅 admin）。"""
    suite_name = validate_suite_name(suite)
    suite_dir = template_library() / suite_name
    if not suite_dir.is_dir():
        raise HTTPException(404, f"模板套不存在：{suite_name}")
    filename = Path(str(file.filename or "")).name.strip()
    if not filename or filename in (".", "..") or "/" in filename or "\\" in filename:
        raise HTTPException(400, "文件名非法")
    suffix = Path(filename).suffix.lower()
    if suffix not in (".docx", ".xlsx"):
        raise HTTPException(400, "仅支持 .docx 或 .xlsx 模板文件")
    dest = suite_dir / filename
    max_bytes = _ARCHIVE_MAX_BYTES
    content = file.file.read(max_bytes + 1)
    if len(content) > max_bytes:
        raise HTTPException(413, f"模板文件过大，超过上限 {max_bytes // (1024 * 1024)}MB")
    if not content:
        raise HTTPException(400, "上传文件为空")
    dest.write_bytes(content)
    try:
        placeholders = _fill.scan_placeholders(dest)
    except Exception:
        placeholders = []
    from api.shared.domain import canonical_template_name
    name = dest.stem
    canon = canonical_template_name(name)
    reason = _NO_GENERATE.get(name) or _NO_GENERATE.get(canon, "")
    _audit_mod.audit(conn, user["id"], "upload_template", target=f"{suite_name}/{filename}")
    return {
        "ok": True,
        "suite": suite_name,
        "name": name,
        "kind": suffix.lstrip("."),
        "placeholders": placeholders,
        "fillable": not bool(reason),
        "reason": reason,
    }


def _sync_targets(project: str) -> list[str]:
    """同步范围：空 = 全部项目；指定项目必须存在。"""
    names = [p["name"] for p in _projects.list_projects()]
    if not project:
        return names
    if project not in names:
        raise HTTPException(404, f"项目不存在：{project}")
    return [project]


@router.post("/api/sync/feishu")
def api_sync_feishu(body: dict, background: BackgroundTasks, request: Request,
                    user=Depends(current_user), conn=Depends(db)):
    """飞书同步：不同用户各自同步自己有读写权限的项目（含 admin）。"""
    project = str(body.get("project") or "").strip()
    all_targets = _sync_targets(project)
    targets = [p for p in all_targets if can_write(user, p)]
    if not targets:
        raise HTTPException(403, "没有可同步的读写权限项目")
    background.add_task(_run_feishu_sync, targets, user["id"])
    _audit_mod.audit(conn, user["id"], "sync_feishu", target=project or "*",
          detail={"projects": targets}, ip=request.client.host)
    return {
        "started": True,
        "task": "飞书同步已在后台开始",
        # 目录与镜像结果要等后台跑完才知道，这里先给出范围
        "projects": [{"name": n, "created_dir": None, "pushed": None}
                     for n in targets],
    }


@router.post("/api/cognee/index")
def api_cognee_index(body: dict, background: BackgroundTasks, request: Request,
                     user=Depends(require_admin), conn=Depends(db)):
    """Cognee 入库。建图很慢，放后台跑，请求立即返回。"""
    require_admin(user)
    project = str(body.get("project") or "").strip()
    targets = _sync_targets(project)
    background.add_task(_run_cognee_index, project)
    _audit_mod.audit(conn, user["id"], "cognee_index", target=project or "*",
          detail={"projects": targets}, ip=request.client.host)
    return {"started": True, "task": "Cognee 入库已在后台开始",
            "projects": targets}


@router.get("/api/cognee/datasets")
def api_cognee_datasets(user=Depends(current_user)):
    """Cognee 数据集列表 + 每个数据集的文档条数与图节点数。"""
    try:
        datasets = _cognee_index.list_datasets(ROOT)
    except Exception as exc:
        raise HTTPException(502, f"Cognee 不可用：{exc}")

    try:
        summary = _cognee_index.graph_summary(ROOT)
    except Exception:
        summary = {}          # 图还没建 / 接口暂不可用时节点数留 None

    # 审计 P2：此前零项目账号也能看到全部数据集（会泄露项目名与规模），
    # 这里只保留当前用户有读权限的项目。
    visible = [p for p in _projects.list_projects() if project_allowed(user, p)]
    allowed_names = {str(p.get("name") or "") for p in visible}
    items: list[dict] = []
    for ds in datasets:
        if not isinstance(ds, dict):
            continue
        if str(ds.get("name") or "") not in allowed_names:
            continue
        did = str(ds.get("id") or "")
        try:
            count = _cognee_index.data_count(ROOT, did) if did else None
        except Exception:
            count = None
        nodes = (summary.get(did) or {}).get("numNodes")
        items.append({
            "id": did,
            "name": ds.get("name"),
            "count": count,
            "nodes": nodes,
            "created_at": ds.get("createdAt"),
        })
    return {"total": len(items), "items": items}


def _parse_iso_date(val) -> datetime | None:
    import re
    raw = str(val or "").strip()
    m = re.search(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", raw)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=TZ)
    except ValueError:
        return None


@router.get("/api/dashboard")
def api_dashboard(user=Depends(current_user)):
    """仪表盘：项目活动进度、履约风险预警、预算概览与最近 10 个有改动的活动。"""
    now = datetime.now(TZ)
    projects: list[dict] = []
    recent: list[dict] = []
    alerts: list[dict] = []

    for item in _projects.list_projects():
        if not project_allowed(user, item):
            continue
        name = str(item.get("name") or "")
        short = project_short(item)
        proj_data = _projects.load_project(name) or {}
        p_sec = proj_data.get("project") if isinstance(proj_data.get("project"), dict) else {}
        period = p_sec.get("period") if isinstance(p_sec.get("period"), dict) else {}
        budget = proj_data.get("budget") if isinstance(proj_data.get("budget"), dict) else {}
        budget_total = budget.get("total")
        period_end = str(period.get("end") or "").strip()
        end_dt = _parse_iso_date(period_end)
        days_left = (end_dt.date() - now.date()).days if end_dt else None

        act_root = Path(_projects.PROJECTS_ROOT) / name / "活动"
        dirs = ([p for p in sorted(act_root.iterdir(), key=lambda x: x.name)
                 if p.is_dir() and not p.name.startswith(".")]
                if act_root.is_dir() else [])

        complete = 0
        approved_cnt = 0
        submitted_cnt = 0
        for act_dir in dirs:
            act_data = activity_yaml_data(act_dir)
            wf = act_data.get("workflow") if isinstance(act_data.get("workflow"), dict) else {}
            wf_stage = str(wf.get("stage") or "draft")
            if wf_stage == "approved":
                approved_cnt += 1
            elif wf_stage == "submitted":
                submitted_cnt += 1
                alerts.append({
                    "level": "info",
                    "kind": "pending_review",
                    "project": name,
                    "short": short,
                    "activity": act_dir.name,
                    "message": f"「{short} / {act_dir.name}」已提交督导审阅，待管理员确认",
                })
            try:
                merged = _checks.merge_review_status(
                    _checks.check(act_dir), _checks.read_reviews(act_dir))
                ok = merged["complete"]
            except Exception:
                ok = False
            if ok:
                complete += 1
            else:
                act_dt = _parse_iso_date(act_data.get("活动时间"))
                if act_dt and (now.date() - act_dt.date()).days >= 7:
                    lag = (now.date() - act_dt.date()).days
                    alerts.append({
                        "level": "warn",
                        "kind": "activity_lag",
                        "project": name,
                        "short": short,
                        "activity": act_dir.name,
                        "message": f"「{short} / {act_dir.name}」开展已满 {lag} 天但材料仍未齐备",
                    })
            recent.append({
                "project": name,
                "activity": act_dir.name,
                "status": str(act_data.get("status") or ""),
                "workflow_stage": wf_stage,
                "mtime": datetime.fromtimestamp(
                    _activity_mtime(act_dir), TZ).isoformat(),
            })

        total_cnt = len(dirs)
        pct = round((complete / total_cnt) * 100) if total_cnt else 0
        if days_left is not None and days_left <= 30 and total_cnt > 0 and pct < 80:
            alerts.append({
                "level": "high" if days_left <= 7 else "warn",
                "kind": "project_deadline",
                "project": name,
                "short": short,
                "activity": "",
                "message": (
                    f"「{short}」已超结项期 {abs(days_left)} 天，材料完备率仅 {pct}%"
                    if days_left < 0
                    else f"「{short}」距结项仅剩 {days_left} 天，材料完备率 {pct}%（{complete}/{total_cnt}）"
                ),
            })

        projects.append({
            "name": name,
            "short": short,
            "activity_total": total_cnt,
            "activity_complete": complete,
            "approved_count": approved_cnt,
            "submitted_count": submitted_cnt,
            "budget_total": budget_total,
            "period_end": period_end,
            "days_left": days_left,
        })

    level_rank = {"high": 0, "warn": 1, "info": 2}
    alerts.sort(key=lambda a: (level_rank.get(a["level"], 9), a["project"], a["activity"]))
    recent.sort(key=lambda x: x["mtime"], reverse=True)
    return {"projects": projects, "recent": recent[:10], "alerts": alerts[:20]}


@router.get("/api/admin/llm-metrics")
def api_admin_llm_metrics(days: int = 30, _admin=Depends(require_admin)):
    """管理员查看近 N 天 LLM 调用质量、耗时与自检分汇总。"""
    from engine import llm_metrics as _llm_metrics

    return _llm_metrics.summarize_llm_metrics(days=days)


@router.get("/api/template-suites/{suite}/schema")
def api_template_suite_schema(suite: str, _user=Depends(current_user)):
    """返回指定模板套的 suite.yaml 配置、校验结果及每个模板的占位符清单（供自助接入核验）。"""
    from api.shared.domain import template_library, template_suite_dir, validate_suite_name
    from engine import fill as _fill
    from engine import suites as _suites

    sname = validate_suite_name(suite)
    sdir = template_suite_dir(sname)
    if not sdir.is_dir():
        raise HTTPException(404, f"模板套不存在：{sname}")
    cfg = _suites.load_suite(sname, library_dir=template_library())
    errors = _suites.validate_suite_config(cfg) if cfg else []
    tpls = []
    for p in sorted(sdir.iterdir(), key=lambda x: x.name):
        if p.is_file() and p.suffix.lower() in (".docx", ".xlsx") and not p.name.startswith("."):
            try:
                phs = sorted(_fill.scan_placeholders(p))
            except Exception:
                phs = []
            tpls.append({"name": p.stem.strip(), "file": p.name, "kind": p.suffix.lower().lstrip("."), "placeholders": phs})
    return {"suite": sname, "config": cfg, "validation_errors": errors, "templates": tpls}
