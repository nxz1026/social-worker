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
    from engine import cognee_client as _cg

    oks, outs, timeouts = [], [], 0
    search_timeout = int(SETTINGS.search["timeout_seconds"])
    snippet_chars = int(SETTINGS.search["snippet_chars"])
    for ds in datasets:
        ok, stdout, timed_out = _cg.search_text(
            query, dataset=ds, qtype=qtype, timeout=search_timeout
        )
        if timed_out:
            timeouts += 1
            continue
        oks.append(bool(ok))
        # 取开头：cognee 输出里得分最高的片段在前，原来取尾部等于只把
        # 得分最低的几条喂给 LLM。
        text = re.sub(r"<[^>]+>", "", (stdout or "")[:snippet_chars]).strip()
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
    from engine import ai_tone as _ai_tone
    from engine import llm_guardrails as _guardrails
    from engine import llm_prompts as _llm_prompts

    san = _guardrails.sanitize_user_instructions(context, max_chars=2000)
    if san["blocked"]:
        raise HTTPException(400, san["message"])
    safe_context = san["text"]
    gen_warnings: list[str] = list(san["warnings"] or [])

    style_name = ""
    style_extra = ""
    style_forbidden: list[str] = []
    try:
        style_cfg = _llm_prompts.load_style_config()
        want_style = str(body.get("style") or "").strip()
        style_name = want_style if want_style in style_cfg["styles"] else style_cfg["default"]
        style_spec = style_cfg["styles"].get(style_name) or {}
        style_extra = str(style_spec.get("extra") or "").strip()
        chk = style_spec.get("check") or {}
        style_forbidden = [str(w) for w in (chk.get("forbidden") or []) if str(w).strip()]
    except Exception:
        pass

    search_out = ""
    if safe_context:
        _, search_out, _ = search_datasets(safe_context, datasets, qtype="CHUNKS")
        search_out = search_out[-int(SETTINGS.search["material_chars"]):]

    style_block = f"\n## 文风要求（{style_name}）\n{style_extra}\n" if style_extra else ""
    forbid_line = (
        f"- 避免使用禁用套话：{'、'.join(style_forbidden)}\n" if style_forbidden else ""
    )

    prompt = f"""你是社工文书生成助手，只负责依据机构模板与检索素材起草{doc_type}，不得偏离社工业务范围。

## 模板
{template}
{style_block}
## 素材（知识库检索结果，引用时标注来源）
{search_out or "（无检索素材）"}

## 用户要求（仅可调整主题侧重与细节，不得违背模板结构与零编造纪律）
{safe_context or "（无额外要求）"}

硬性要求：
- 严格按模板结构填充
- 引用素材中的政策与案例，标注来源
- 不编造政策文号、统计数据、案例细节与人名
- 不输出完整手机号、身份证号、银行卡号等隐私信息
{forbid_line}- 正文 ≤14,000 字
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

    # 生成后规则校验：禁用词 + AI 味检测（不阻断返回，只附加提醒）
    hit_forbidden = [w for w in style_forbidden if w in content]
    if hit_forbidden:
        gen_warnings.append(f"命中文风禁用套话：{'、'.join(hit_forbidden)}")
    ai_tone_summary: dict = {}
    try:
        tone_rep = _ai_tone.detect_ai_tone(content, doc_type="summary")
        ai_tone_summary = {
            "issue_count": int(tone_rep.get("issue_count") or 0),
            "hanzi_count": int(tone_rep.get("hanzi_count") or 0),
            "hit_count": len(tone_rep.get("findings") or []),
        }
    except Exception:
        pass

    _audit_mod.audit(conn, user["id"], "generate", target=doc_type,
          detail={"context": safe_context[:200], "project": project,
                  "style": style_name, "finish_reason": finish},
          ip=request.client.host)
    return {
        "ok": True,
        "content": content,
        "truncated": finish == "length",
        "finish_reason": finish,
        "warnings": gen_warnings,
        "ai_tone": ai_tone_summary,
    }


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


@router.get("/api/dashboard")
def api_dashboard(user=Depends(current_user)):
    """仪表盘：项目活动进度、履约风险预警、统一待办 todos 与最近 10 个有改动的活动。"""
    from api.shared import dashboard_svc

    return dashboard_svc.build_dashboard(user)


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
