"""Agent 接口 /api/sw/*：能力自述、项目活动查询、一步生成、批量、检索、照片、项目资料。"""
from __future__ import annotations

import logging
import os
import re
import subprocess
import time
from pathlib import Path

from fastapi import (APIRouter, Depends, File, Form, HTTPException, Request,
                     UploadFile)
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

_STARTED_AT = time.time()


def _detect_git_sha() -> str:
    env = (os.environ.get("SOCIALWORK_GIT_SHA") or "").strip()
    if env:
        return env
    repo_root = Path(__file__).resolve().parents[2]
    sha_file = repo_root / ".git-sha"
    if sha_file.is_file():
        val = sha_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    try:
        res = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, timeout=2,
            cwd=str(repo_root),
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except Exception:
        pass
    return "unknown"


_GIT_SHA = _detect_git_sha()

from api.deps import (can_write, check_project, current_user, db,
                      ensure_write, project_short, require_delete)
from api.errors import ApiError
from api.shared.agent_ops import (SW_VERSION, _atomic_write,
                                  _sw_activity_dir, _sw_decode_upload,
                                  _sw_project_meta, _sw_run_impl,
                                  delete_activity_file, execute_batch,
                                  list_activity_trash, unified_search,
                                  upload_project_file)
from api.shared.domain import activity_yaml_data, project_allowed
from api.shared.photos import (_archive_collect, _match_activity_dir,
                               precheck_photos, upload_photos,
                               upload_photos_archive)
from api.state import (_ARCHIVE_MAX_BYTES, _ARCHIVE_MAX_UNCOMPRESSED,
                       _PHOTO_MAX_PIXELS, _PHOTO_MAX_TOTAL_BYTES)
from engine import activities as _activities
from engine import projects as _projects
from engine import llm as _llm
from engine import kb_backend as _kb_backend
from engine import llm_client as _llm_client

__all__ = [
    "router",
    "SW_VERSION",
    "_ARCHIVE_MAX_BYTES",
    "_ARCHIVE_MAX_UNCOMPRESSED",
    "_PHOTO_MAX_PIXELS",
    "_PHOTO_MAX_TOTAL_BYTES",
    "_archive_collect",
    "_atomic_write",
    "_match_activity_dir",
    "_sw_decode_upload",
]

router = APIRouter()


# ---------- 统一智能分类 / 移动端问答 ----------

class SwClassifyBody(BaseModel):
    kind: str = Field("photo", description="photo | document")
    filename: str = ""
    ocr_text: str = ""
    caption: str = ""
    use_decision: bool = False


class SwAskBody(BaseModel):
    question: str = Field(..., min_length=1)
    project: str = ""
    max_chars: int = Field(220, ge=50, le=1000)
    top_k: int = Field(5, ge=1, le=20)


_PHOTO_RULES: tuple[tuple[tuple[str, ...], str, str, float], ...] = (
    (("发票", "税号", "价税合计", "开票日期", "收据"),
     "invoice", "12-发票", 0.95),
    (("物资", "清单", "签收", "领取", "采购", "物料", "横幅"),
     "supplies", "10-物资照片资料", 0.9),
)

_PHOTO_DEFAULT = ("activity_photo", "11-活动照片资料", 0.5)

_DOC_RULES: tuple[tuple[tuple[str, ...], str, str, float], ...] = (
    (("签到",), "sign_in", "03-签到表", 0.95),
    (("满意度", "问卷", "测评"), "satisfaction", "04-满意度调查表资料", 0.95),
    (("发票", "报销", "决算", "收据"), "invoice", "12-发票", 0.95),
    (("计划书", "方案"), "plan", "01-活动计划书", 0.9),
    (("通知",), "notice", "02-活动通知", 0.9),
    (("简报", "新闻"), "brief", "05-活动简报", 0.9),
    (("总结",), "summary", "06-活动总结", 0.9),
)

_DOC_DEFAULT = ("other", "13-其他佐证", 0.4)

_PHOTO_CATEGORIES = {
    "12-发票": "invoice",
    "10-物资照片资料": "supplies",
    "11-活动照片资料": "activity_photo",
}

_DOC_CATEGORIES = {
    "03-签到表": "sign_in",
    "04-满意度调查表资料": "satisfaction",
    "12-发票": "invoice",
    "01-活动计划书": "plan",
    "02-活动通知": "notice",
    "05-活动简报": "brief",
    "06-活动总结": "summary",
    "13-其他佐证": "other",
}

_SHARED_KB = "共享参考资料"
_EMPTY_ANSWER = "未在知识库中找到相关记录"


def _classify_rule(kind: str, text: str) -> dict:
    if kind == "photo":
        for keywords, category, subdir, confidence in _PHOTO_RULES:
            if any(k in text for k in keywords):
                return {"category": category, "subdir": subdir,
                        "confidence": confidence, "source": "rule"}
        category, subdir, confidence = _PHOTO_DEFAULT
        return {"category": category, "subdir": subdir,
                "confidence": confidence, "source": "rule"}
    if kind == "document":
        for keywords, category, subdir, confidence in _DOC_RULES:
            if any(k in text for k in keywords):
                return {"category": category, "subdir": subdir,
                        "confidence": confidence, "source": "rule"}
        category, subdir, confidence = _DOC_DEFAULT
        return {"category": category, "subdir": subdir,
                "confidence": confidence, "source": "rule"}
    raise ApiError(400, "VALIDATION", "kind 必须是 photo 或 document")


def _decision_confirm(kind: str, filename: str, ocr_text: str, caption: str,
                      rule: dict) -> dict | None:
    """用决策模型做二次确认；任何失败/无效输出都返回 None，由调用方保留规则结果。"""
    options = _PHOTO_CATEGORIES if kind == "photo" else _DOC_CATEGORIES
    reverse = {v: k for k, v in options.items()}
    questions = {
        "subdir": {
            "type": "choice",
            "question": "请确认该文件应归入哪个目录",
            "options": [{"key": subdir, "label": subdir} for subdir in options],
        },
    }
    state = {
        "kind": kind,
        "filename": filename,
        "ocr_text": ocr_text[:2000],
        "caption": caption[:500],
        "rule_subdir": rule["subdir"],
        "rule_category": rule["category"],
    }
    try:
        res = _llm_client.decide(state, questions)
    except Exception as exc:  # noqa: BLE001 - 二次确认失败必须降级
        logger.warning("classify 决策模型调用失败，降级为规则：%s", exc)
        return None
    if not isinstance(res, dict):
        return None
    answers = res.get("answers")
    if not isinstance(answers, dict) or not answers:
        return None
    ans = answers.get("subdir")
    if not isinstance(ans, dict):
        ans = next((v for v in answers.values() if isinstance(v, dict)), None)
    if not isinstance(ans, dict):
        return None
    choice = str(ans.get("choice") or "").strip()
    if choice in options:
        subdir = choice
    elif choice in reverse:
        subdir = reverse[choice]
    else:
        return None
    try:
        confidence = float(ans.get("confidence"))
    except (TypeError, ValueError):
        confidence = rule["confidence"]
    confidence = max(0.0, min(1.0, confidence))
    return {
        "category": options[subdir],
        "subdir": subdir,
        "confidence": confidence,
        "source": "decision_llm",
    }


def _ask_scopes(user: dict) -> list[str]:
    """未指定 project 时的检索范围：有权访问的项目 + 公共知识库。"""
    scopes: list[str] = []

    def add(name) -> None:
        s = str(name or "").strip()
        if s and s not in scopes:
            scopes.append(s)

    try:
        for item in _projects.list_projects():
            if project_allowed(user, item):
                add(item.get("name"))
    except Exception as exc:  # noqa: BLE001 - 项目目录缺失不应阻断公共库问答
        logger.warning("ask 列项目失败：%s", exc)
    for key in (user.get("projects") or {}):
        add(key)
    add(_SHARED_KB)
    return scopes


def _normalize_hits(res, top_k: int) -> list[dict]:
    if not isinstance(res, dict):
        return []
    raw = res.get("hits")
    if not isinstance(raw, list):
        raw = res.get("items") if isinstance(res.get("items"), list) else []
    out: list[dict] = []
    for hit in raw:
        if not isinstance(hit, dict):
            continue
        title = str(hit.get("title") or hit.get("name")
                    or hit.get("source") or "").strip()
        snippet = str(hit.get("snippet") or hit.get("text")
                      or hit.get("content") or "").strip()
        if not snippet:
            snippet = title
        if not title and not snippet:
            continue
        try:
            score = float(hit.get("score") or 0.0)
        except (TypeError, ValueError):
            score = 0.0
        out.append({"title": title, "snippet": snippet, "score": score})
    out.sort(key=lambda x: x["score"], reverse=True)
    return out[:top_k]


def _search_ask_hits(question: str, project: str, scopes: list[str],
                     top_k: int) -> list[dict]:
    targets = [project] if project else scopes
    merged: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for scope in targets:
        try:
            res = _kb_backend.search_kb(question, project=scope, top_k=top_k)
        except Exception as exc:  # noqa: BLE001 - 检索失败按无结果降级
            logger.warning("ask 检索失败（project=%s）：%s", scope, exc)
            continue
        for hit in _normalize_hits(res, top_k):
            key = (hit["title"], hit["snippet"])
            if key in seen:
                continue
            seen.add(key)
            merged.append(hit)
    merged.sort(key=lambda x: x["score"], reverse=True)
    return merged[:top_k]


def _extractive_answer(hits: list[dict], max_chars: int) -> str:
    pieces: list[str] = []
    total = 0
    for hit in hits:
        snippet = re.sub(r"\s+", " ", str(hit.get("snippet") or "")).strip()
        if not snippet:
            continue
        title = str(hit.get("title") or "").strip()
        piece = f"{title}：{snippet}" if title else snippet
        pieces.append(piece)
        total += len(piece) + 1
        if total >= max_chars:
            break
    if not pieces:
        return ""
    answer = "；".join(pieces)
    return answer[:max_chars].strip()


def _ask_llm(question: str, hits: list[dict], max_chars: int) -> str | None:
    """调用 LLM 合成精简回答；未配置/失败/空输出返回 None 触发降级。"""
    context = "\n".join(
        f"[{i}] {h['title']}: {h['snippet']}"
        for i, h in enumerate(hits, start=1)
    )
    prompt = (
        "你是社工移动端知识问答助手。仅依据下面知识库片段回答用户问题。\n"
        "要求：\n"
        "- 结论先行，第一句直接回答问题；\n"
        f"- 手机一屏可读完，不超过 {max_chars} 字（含标点）；\n"
        "- 严格依据片段，零编造；片段不足时直接说明未在知识库中找到相关记录；\n"
        "- 不要输出 Markdown 标题或代码块。\n\n"
        f"用户问题：{question}\n\n"
        f"知识库片段：\n{context}\n"
    )
    try:
        text = _llm_client._chat(
            prompt, max_tokens=max(256, min(max_chars * 2, 2000)))
    except Exception as exc:  # noqa: BLE001 - LLM 不可用时优雅降级
        logger.warning("ask LLM 合成失败，降级为抽取摘要：%s", exc)
        return None
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return None
    return text[:max_chars]


@router.post("/api/sw/classify")
def api_sw_classify(body: SwClassifyBody, user=Depends(current_user)):
    """统一智能分类：照片 / 文档 → 规范目录。"""
    if isinstance(body, dict):
        body = SwClassifyBody(**body)
    kind = str(body.kind or "photo").strip().lower()
    filename = str(body.filename or "")
    ocr_text = str(body.ocr_text or "")
    caption = str(body.caption or "")
    text = "\n".join((filename, ocr_text, caption))
    result = _classify_rule(kind, text)
    if body.use_decision:
        confirmed = _decision_confirm(kind, filename, ocr_text, caption, result)
        if confirmed is not None:
            result = confirmed
    return {"ok": True, "kind": kind, **result}


@router.post("/api/sw/ask")
def api_sw_ask(body: SwAskBody, user=Depends(current_user)):
    """移动端知识问答：知识库检索 + 可选 LLM 摘要，失败优雅降级。"""
    if isinstance(body, dict):
        body = SwAskBody(**body)
    question = str(body.question or "").strip()
    if not question:
        raise ApiError(400, "VALIDATION", "question 不能为空")
    project = str(body.project or "").strip()
    max_chars = int(body.max_chars)
    top_k = int(body.top_k)
    if project:
        check_project(user, project, write=False)
        scopes = [project]
    else:
        scopes = _ask_scopes(user)
    hits = _search_ask_hits(question, project, scopes, top_k)
    if not hits:
        return {"ok": True, "answer": _EMPTY_ANSWER,
                "sources": [], "source": "empty"}
    sources = [{"title": h["title"], "snippet": h["snippet"]} for h in hits]
    answer = _ask_llm(question, hits, max_chars)
    source = "llm"
    if not answer:
        answer = _extractive_answer(hits, max_chars)
        source = "extractive"
    if not answer:
        return {"ok": True, "answer": _EMPTY_ANSWER,
                "sources": [], "source": "empty"}
    return {"ok": True, "answer": answer, "sources": sources, "source": source}


@router.get("/api/sw/capabilities")
def api_sw_capabilities():
    """能力自描述。不需要认证：Agent 先探能力，再拿 Key 干活。"""
    # 文风清单随 config/llm_style.yaml 走，让调用方不必读配置文件就知道能传什么
    try:
        style_config = _llm.load_style_config()
        styles = sorted(style_config.get("styles") or {})
        default_style = str(style_config.get("default") or "")
    except Exception:  # 文风配置坏了不该拖垮能力探测，只告警
        logger.warning("读文风配置失败，capabilities 里的 styles 留空", exc_info=True)
        styles, default_style = [], ""
    return {
        "version": SW_VERSION,
        "git_sha": _GIT_SHA,
        "started_at": _STARTED_AT,
        "docs": {
            "api_doc": "/api/public/api-doc.md",
            "skill": "/api/public/skill.md",
            "skill_alt": "/api/sw/skill",
        },
        "auth": {
            "header": "Authorization: Bearer sk-sw-xxx",
            "alt": "x-api-key: sk-sw-xxx",
            "issue": "POST /api/sw/keys (需 admin)",
        },
        "permissions": {
            "model": "项目级 readonly/write，admin 全权",
            "list_projects": "GET /api/sw/projects",
        },
        "llm": {
            "tasks": sorted(_llm.TASKS),
            "styles": styles,
            "default_style": default_style,
        },
        "endpoints": [
            {"method": "GET", "path": "/api/sw/activities",
             "desc": "跨项目一步检索活动（按关键词/编号/项目/状态直查，免逐个遍历项目）",
             "params": {"q": "可选，空格分词 AND 匹配", "project": "可选，项目全名或简称",
                        "code": "可选，活动编号", "status": "可选，status 或 workflow_stage",
                        "include_planned": "可选，true 时合并未建目录计划项",
                        "limit": "可选，默认 50，上限 200"}},
            {"method": "GET", "path": "/api/sw/projects", "desc": "列项目", "params": {}},
            {"method": "GET", "path": "/api/sw/projects/{p}/activities",
             "desc": "列活动", "params": {"p": "项目名"}},
            {"method": "GET", "path": "/api/sw/projects/{p}/activities/{a}",
             "desc": "活动详情", "params": {}},
            {"method": "POST", "path": "/api/sw/run", "desc": "一步生成文件",
             "params": {"project": "项目名", "activity": "活动目录名",
                        "template": "模板名（与 task 二选一）",
                        "task": "LLM 任务（与 template 二选一）",
                        "style": "文风", "data": "覆盖字段",
                        "output": "输出文件名", "dry_run": "只预演"}},
            {"method": "POST", "path": "/api/sw/batch", "desc": "批量操作",
             "params": {"action": "check|generate|readme|backfill_code|tidy|upload", "project": "可选",
                        "activities": "可选", "params": "动作参数"}},
            {"method": "GET", "path": "/api/sw/tasks/{id}",
             "desc": "查询异步任务状态（pending/running/done/failed）",
             "params": {}},
            {"method": "GET", "path": "/api/sw/search", "desc": "检索",
             "params": {"q": "关键词", "project": "可选", "limit": "默认 10"}},
            {"method": "POST", "path": "/api/sw/classify",
             "desc": "统一智能分类（照片/文档目录判定）",
             "params": {"kind": "photo|document", "filename": "可选",
                        "ocr_text": "可选", "caption": "可选",
                        "use_decision": "是否调用决策模型二次确认"}},
            {"method": "POST", "path": "/api/sw/ask",
             "desc": "移动端知识问答（检索 + 可选 LLM 摘要，失败降级）",
             "params": {"question": "问题", "project": "可选",
                        "max_chars": "默认 220", "top_k": "默认 5"}},
            {"method": "GET", "path": "/api/sw/me", "desc": "当前身份与权限",
             "params": {}},
            {"method": "GET", "path": "/api/sw/keys", "desc": "列 API Key", "params": {}},
        ],
        "errors": {
            "PROJECT_NOT_FOUND": "项目不存在",
            "ACTIVITY_NOT_FOUND": "活动目录不存在",
            "FORBIDDEN": "无该项目权限",
            "READONLY": "该项目只读",
            "CODE_MISSING": "项目编号未配置（调 PATCH /api/projects/{p}/activities/{a}/code 补编号）",
            "TEMPLATE_NOT_FOUND": "模板不存在",
            "VALIDATION": "参数校验失败",
            "LLM_FAILED": "LLM 生成失败",
        },
    }


@router.get("/api/sw/activities")
def api_sw_search_activities(
    q: str = "",
    project: str = "",
    code: str = "",
    status: str = "",
    include_planned: bool = False,
    limit: int = 50,
    user=Depends(current_user),
):
    """跨项目一步检索活动（直扫磁盘，无缓存）。

    按关键词（空白分词 AND）、项目（全名/简称，精确优先）、编号、状态过滤；
    默认只返回磁盘已有活动目录，include_planned=true 时合并尚未建目录的计划项。
    """
    q_tokens = [tok.lower() for tok in str(q or "").split() if tok.strip()]
    proj_q = str(project or "").strip().lower()
    code_q = str(code or "").strip().lower()
    status_q = str(status or "").strip().lower()
    lim = max(1, min(int(limit or 50), 200))

    allowed_projects: list[tuple[dict, str]] = []
    for item in _projects.list_projects():
        if not project_allowed(user, item):
            continue
        allowed_projects.append((item, project_short(item)))

    if proj_q:
        exact = [
            pair for pair in allowed_projects
            if pair[0]["name"].lower() == proj_q or pair[1].lower() == proj_q
        ]
        if exact:
            selected = exact
        else:
            selected = [
                pair for pair in allowed_projects
                if proj_q in pair[0]["name"].lower() or proj_q in pair[1].lower()
            ]
    else:
        selected = allowed_projects

    matched: list[dict] = []
    for item, p_short in selected:
        p_name = item["name"]
        access = "write" if can_write(user, p_name) else "readonly"
        p_dir = Path(_projects.PROJECTS_ROOT) / p_name
        existing = _activities.list_existing_activities(p_dir)

        indicator_by_dir: dict[str, str] = {}
        unbuilt_planned: list[dict] = []
        if include_planned and isinstance(item.get("data"), dict):
            planned = _activities.plan_activities(item["data"])
            paired, _missing, _extra = _activities.pair_planned(planned, existing)
            for p_item in paired:
                actual = p_item.get("existing")
                ind = str(p_item.get("indicator_name") or "")
                if actual:
                    if ind:
                        indicator_by_dir[str(actual)] = ind
                else:
                    unbuilt_planned.append(p_item)

        candidates: list[dict] = []
        seen_dirs: set[str] = set()
        for dirname in existing:
            seen_dirs.add(dirname)
            act = activity_yaml_data(_projects.activity_dir(p_name, dirname))
            wf = act.get("workflow") if isinstance(act.get("workflow"), dict) else {}
            entry: dict = {
                "project": p_name,
                "project_short": p_short,
                "access": access,
                "dirname": dirname,
                "name": str(act.get("活动名称") or act.get("name") or dirname),
                "code": str(act.get("code") or ""),
                "date": str(act.get("活动时间") or ""),
                "status": str(act.get("status") or ""),
                "workflow_stage": str(wf.get("stage") or "draft"),
                "exists": True,
            }
            ind = indicator_by_dir.get(dirname)
            if ind:
                entry["indicator"] = ind
            candidates.append(entry)

        if include_planned:
            for p_item in unbuilt_planned:
                dirname = str(p_item.get("dirname") or "")
                if not dirname or dirname in seen_dirs:
                    continue
                seen_dirs.add(dirname)
                entry = {
                    "project": p_name,
                    "project_short": p_short,
                    "access": access,
                    "dirname": dirname,
                    "name": dirname,
                    "code": "",
                    "date": "",
                    "status": "",
                    "workflow_stage": "",
                    "exists": False,
                }
                ind = str(p_item.get("indicator_name") or "")
                if ind:
                    entry["indicator"] = ind
                candidates.append(entry)

        for entry in candidates:
            if code_q and code_q not in entry["code"].lower():
                continue
            if status_q and status_q not in (
                entry["status"].lower(),
                entry["workflow_stage"].lower(),
            ):
                continue
            if q_tokens:
                hay = " ".join((
                    entry["project"],
                    entry["project_short"],
                    entry["dirname"],
                    entry["name"],
                    entry["code"],
                    entry.get("indicator", ""),
                )).lower()
                if not all(tok in hay for tok in q_tokens):
                    continue
            matched.append(entry)

    sliced = matched[:lim]
    return {"total": len(matched), "returned": len(sliced), "items": sliced}


@router.get("/api/sw/projects")
def api_sw_projects(user=Depends(current_user)):
    """列当前 Key / 账号可见的项目，并标出 access。"""
    items = []
    for item in _projects.list_projects():
        if not project_allowed(user, item):
            continue
        access = "write" if can_write(user, item["name"]) else "readonly"
        items.append({**item, "access": access})
    return {"total": len(items), "items": items}


@router.get("/api/sw/projects/{p}/activities")
def api_sw_activities(p: str, user=Depends(current_user)):
    """列活动（直接复用 Web 端点的数据结构）。"""
    from api.routes.projects import api_list_activities

    try:
        return api_list_activities(p, user)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise ApiError(404, "PROJECT_NOT_FOUND", str(exc.detail))
        if exc.status_code == 403:
            raise ApiError(403, "FORBIDDEN", str(exc.detail))
        raise ApiError(400, "VALIDATION", str(exc.detail))


@router.get("/api/sw/projects/{p}/activities/{a}")
def api_sw_activity_detail(p: str, a: str, user=Depends(current_user)):
    """活动详情（直接复用 Web 端点的数据结构）。"""
    from api.routes.activities import api_activity_detail

    try:
        return api_activity_detail(p, a, user)
    except HTTPException as exc:
        if exc.status_code == 404:
            raise ApiError(404, "ACTIVITY_NOT_FOUND", str(exc.detail))
        if exc.status_code == 403:
            raise ApiError(403, "FORBIDDEN", str(exc.detail))
        raise ApiError(400, "VALIDATION", str(exc.detail))


@router.post("/api/sw/run")
def api_sw_run(body: dict, request: Request, conn=Depends(db),
               user=Depends(current_user)):
    """一步生成：template 走模板填充，task 走 LLM 生成后填充。支持 async=true 后台执行。"""
    if body.get("async"):
        from fastapi.responses import JSONResponse
        from api.shared.sw_tasks import submit_task

        client_ip = request.client.host if (request and request.client) else ""
        payload = dict(body)

        def _bg_run():
            bg_conn = None
            try:
                from api.deps import PG_DSN
                import psycopg
                if PG_DSN and not PG_DSN.startswith("sqlite"):
                    bg_conn = psycopg.connect(PG_DSN)
            except Exception:
                bg_conn = None
            try:
                return _sw_run_impl(payload, None, bg_conn, user, client_ip=client_ip)
            finally:
                if bg_conn is not None:
                    bg_conn.close()

        task_id = submit_task(_bg_run, owner_user_id=user.get("id"))
        return JSONResponse(status_code=202,
                            content={"task_id": task_id, "status": "pending"})
    try:
        return _sw_run_impl(body, request, conn, user)
    except ApiError:
        raise
    except HTTPException as exc:
        # 兜底：引擎里仍有用 HTTPException 抛出的参数错误，统一成机器可读格式
        code = "VALIDATION" if exc.status_code < 500 else "INTERNAL"
        raise ApiError(exc.status_code, code, str(exc.detail))


@router.post("/api/sw/batch")
def api_sw_batch(body: dict, request: Request, conn=Depends(db),
                 user=Depends(current_user)):
    """批量核对 / 生成 / README / 补编号 / 自动整理 / 上传。每项独立执行，单项失败不影响其余项。"""
    action = str(body.get("action") or "").strip()
    allowed = ("check", "generate", "readme", "backfill_code", "tidy", "upload")
    if action not in allowed:
        raise ApiError(400, "VALIDATION", f"action 必须是 {' / '.join(allowed)}")
    params = body.get("params") or {}
    if not isinstance(params, dict):
        raise ApiError(400, "VALIDATION", "params 必须是对象")
    picked = body.get("activities") or []
    if picked and not isinstance(picked, list):
        raise ApiError(400, "VALIDATION", "activities 必须是数组")

    return execute_batch(action, params, picked, body, request, conn, user)


@router.get("/api/sw/tasks/{task_id}")
def api_sw_task(task_id: str, user=Depends(current_user)):
    """查询异步任务状态（仅 admin 或任务发起人可见）。"""
    from api.shared.sw_tasks import get_task

    task = get_task(task_id)
    if task is None:
        raise ApiError(404, "TASK_NOT_FOUND", f"任务不存在：{task_id}")
    owner_id = task.get("owner_user_id")
    if user.get("role") != "admin" and owner_id is not None and owner_id != user.get("id"):
        raise ApiError(403, "FORBIDDEN", "无权查看该任务")
    return task


@router.get("/api/sw/search")
def api_sw_search(q: str, project: str = "", limit: int = 10,
                  user=Depends(current_user)):
    """统一检索：文档台账 + Cognee 图谱。"""
    query = str(q or "").strip()
    if not query:
        raise ApiError(400, "VALIDATION", "q 不能为空")
    limit = max(1, min(int(limit or 10), 50))
    return unified_search(query, project, limit, user)


@router.post("/api/sw/project-files/upload")
def api_sw_project_file_upload(
    project: str = Form(...),
    file: UploadFile = File(...),
    user=Depends(current_user),
    conn=Depends(db),
):
    """上传项目级文件（不属于任何活动的资料）。"""
    return upload_project_file(project, file, user, conn)


@router.post("/api/sw/photos/precheck")
def api_sw_photos_precheck(body: dict, user=Depends(current_user)):
    """body: {project, activity, hashes: [sha256...]}

    只比对不落盘。返回 {new: int, duplicated: [hash...], duplicate_batch: str|None}
    """
    data = body if isinstance(body, dict) else {}
    project = str(data.get("project") or "").strip()
    activity = str(data.get("activity") or "").strip()
    if not project or not activity:
        raise ApiError(400, "VALIDATION", "project 与 activity 都必填")
    act_dir, _meta = _sw_activity_dir(project, activity, user, write=False)

    hashes = data.get("hashes") or []
    if not isinstance(hashes, list):
        raise ApiError(400, "VALIDATION", "hashes 必须是字符串数组")
    return precheck_photos(
        act_dir,
        [str(h) for h in hashes],
        shot_date=str(data.get("shot_date") or "").strip(),
        scene=str(data.get("scene") or ""),
    )


@router.post("/api/sw/photos/upload")
def api_sw_photos_upload(
        project: str = Form(...), activity: str = Form(...),
        shot_date: str = Form(""), scene: str = Form(""), note: str = Form(""),
        allow_duplicate: bool = Form(False), compress: bool = Form(True),
        files: list[UploadFile] = File(...),
        user=Depends(current_user), conn=Depends(db)):
    """多文件批量上传。张数与单张体积见 api/state.py 的 _PHOTO_MAX_*；返回协议 §3.1 的结构。"""
    act_dir, meta = _sw_activity_dir(project, activity, user, write=True)
    return upload_photos(
        act_dir, meta, activity, files, shot_date, scene, note,
        allow_duplicate, compress, user, conn,
    )


@router.post("/api/sw/photos/upload-archive")
def api_sw_photos_upload_archive(
        project: str = Form(...), archive: UploadFile = File(...),
        shot_date: str = Form(""), allow_duplicate: bool = Form(False),
        user=Depends(current_user), conn=Depends(db)):
    """zip 上传。一级目录名 = 活动目录名（允许前缀匹配，如 '11' 匹配 '11-共治行动-第一期'）。"""
    meta = _sw_project_meta(project)
    ensure_write(user, meta["name"])
    return upload_photos_archive(meta, archive, shot_date, allow_duplicate, user, conn)


@router.delete("/api/sw/projects/{p}/activities/{a}/files")
def api_sw_delete_activity_file(p: str, a: str, body: dict,
                                request: Request,
                                user=Depends(require_delete),
                                conn=Depends(db)):
    """删除活动内单个文件（软删除到 .trash/，可恢复）。"""
    if str(body.get("confirm") or "") != "DELETE":
        raise ApiError(400, "CONFIRM_REQUIRED",
                       "删除需要显式确认：请求体带 confirm=\"DELETE\"",
                       "这是防误删；确认可恢复后再发")
    rel_in = str(body.get("path") or "").strip()
    if not rel_in:
        raise ApiError(400, "VALIDATION", "缺 path")
    return delete_activity_file(p, a, rel_in, request, user, conn)


@router.get("/api/sw/projects/{p}/activities/{a}/trash")
def api_sw_list_trash(p: str, a: str, user=Depends(current_user)):
    """列出活动回收站内容（删除后想找回时用）。"""
    return list_activity_trash(p, a, user)


@router.post("/api/sw/transcribe")
def api_sw_transcribe(
    file: UploadFile = File(...),
    language: str = Form("zh"),
    _user=Depends(current_user),
):
    """服务端语音转文字兜底（供鸿蒙端 Core Speech Kit 失败或方言场景调用）。"""
    from engine import asr as _asr

    raw = file.file.read(_asr.MAX_AUDIO_BYTES + 1)
    if not raw:
        raise ApiError(400, "EMPTY_AUDIO", "音频文件为空")
    if len(raw) > _asr.MAX_AUDIO_BYTES:
        mb = _asr.MAX_AUDIO_BYTES // (1024 * 1024)
        raise ApiError(413, "AUDIO_TOO_LARGE", f"音频文件超过上限 {mb} MB")
    try:
        return _asr.transcribe_audio_bytes(
            raw,
            filename=file.filename or "audio.m4a",
            language=language,
        )
    except ValueError as exc:
        raise ApiError(400, "INVALID_AUDIO", str(exc)) from exc
    except OverflowError as exc:
        raise ApiError(413, "AUDIO_TOO_LARGE", str(exc)) from exc
    except _asr.AsrUnavailableError as exc:
        raise ApiError(503, "ASR_UNAVAILABLE", str(exc), "请检查本机 faster-whisper 环境") from exc
