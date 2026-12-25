"""Copilot 业务工具集与高风险确认动作执行器。

设计约束：
- 全部工具强制使用当前登录用户的 `user` 与 `conn`，绝不绕过 RBAC；
- 零确认：查待办、查缺件、模糊定位、记速记、查知识库/通讯录、首次/自动备份生成材料；
- 必须确认：`submit_review`（提交督导审阅）、`create_activity`（新建活动目录）、`delete_file`（软删除文件）。
"""
from __future__ import annotations

import json
import urllib.parse
from pathlib import Path
from typing import Any, Callable

from fastapi import HTTPException

from api.errors import ApiError
from engine import llm_guardrails as _guardrails
from . import resolver as _resolver
from . import store as _store

_TASK_LABELS = {
    "plan": "活动计划书",
    "brief": "活动简报",
    "summary": "活动总结报告",
    "supervision": "监督记录",
    "notice": "活动通知",
}

_CONFIRM_ACTION_TYPES = {"submit_review", "create_activity", "delete_file"}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "resolve_activity",
            "description": "按自然语言关键词模糊定位用户有权限的项目与活动（生成、查缺件、记速记前优先调用）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "活动简称或关键词，例如「端午手工」「共治行动第一期」"},
                    "project_hint": {"type": "string", "description": "可选，项目名或简称提示"},
                    "include_planned": {"type": "boolean", "description": "是否同时匹配尚未建目录的计划项，默认 true"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_my_todos",
            "description": "查询当前用户可见项目下的今日待办、缺件提醒、督导驳回、待审活动及居民待跟进摘要。",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "可选，仅筛选某个项目"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "check_activity_gaps",
            "description": "查看指定活动的 15 项材料核对状态、缺失项、已有文件、审阅状态与下一步建议。",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "项目完整名称"},
                    "activity": {"type": "string", "description": "活动目录名"},
                },
                "required": ["project", "activity"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "generate_material",
            "description": "为指定活动生成材料（plan=计划书、brief=简报、summary=总结、supervision=监督记录、notice=活动通知）。默认自动备份旧版，支持把用户口语要求放入 extra_instructions。",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "项目完整名称"},
                    "activity": {"type": "string", "description": "活动目录名"},
                    "task": {
                        "type": "string",
                        "enum": ["plan", "brief", "summary", "supervision", "notice"],
                        "description": "文档任务类型",
                    },
                    "style": {"type": "string", "description": "可选文风：务实 / 平实 / 党建 / 轻松活泼"},
                    "extra_instructions": {
                        "type": "string",
                        "description": "用户口语提出的增量要求，如预算、对象、主题重点、环节增删、语气调整",
                    },
                    "with_images": {"type": "boolean", "description": "是否自动挑图并写图注嵌图（适合简报/总结）"},
                },
                "required": ["project", "activity", "task"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_field_note",
            "description": "把用户口述或输入的现场人数、居民反馈、活动细节记录为该活动的一手现场速记。",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "项目完整名称"},
                    "activity": {"type": "string", "description": "活动目录名"},
                    "text": {"type": "string", "description": "速记正文"},
                },
                "required": ["project", "activity", "text"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_kb",
            "description": "检索政策知识库与项目资料片段，用于回答政策、项目指标或历史文档问题。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词"},
                    "project": {"type": "string", "description": "可选，限定某个项目"},
                    "limit": {"type": "integer", "description": "返回条数，默认 6"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "query_people",
            "description": "查询人员通讯录（受 RBAC 与脱敏规则保护，电话仅返回脱敏值）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "姓名、楼栋、标签或关键词"},
                    "limit": {"type": "integer", "description": "返回条数，默认 10"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_confirm_action",
            "description": "针对高风险或需要人工拍板的操作（submit_review 提交督导审阅、create_activity 新建活动目录、delete_file 软删除文件）生成确认卡片，由用户点击确认后才执行。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action_type": {
                        "type": "string",
                        "enum": ["submit_review", "create_activity", "delete_file"],
                    },
                    "summary": {"type": "string", "description": "用人话概括即将执行的操作与影响"},
                    "payload": {
                        "type": "object",
                        "description": "执行参数：submit_review={project,activity,comment?}；create_activity={project,dirname,fields?}；delete_file={project,activity,path}",
                    },
                },
                "required": ["action_type", "summary", "payload"],
            },
        },
    },
]

LOCAL_FS_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "local_save_workbench_file",
            "description": "（仅桌面端）将工作台某活动里的材料文件（如计划书、简报、总结）下载保存到用户本机指定目录。白名单目录会自动保存，超出白名单由桌面端弹窗让用户授权。",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "项目完整名称"},
                    "activity": {"type": "string", "description": "活动目录名"},
                    "filename_hint": {"type": "string", "description": "要保存的文件关键词或文件名，例如「计划书」「简报」「总结」"},
                    "dest_dir": {"type": "string", "description": "目标本机目录，支持 \"desktop\"、\"downloads\" 或具体 Windows 路径（如 D:\\\\项目\\\\23-活动），默认 desktop"},
                },
                "required": ["project", "activity", "filename_hint"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "local_list_dir",
            "description": "（仅桌面端）只读列出用户本机某个目录下的文件列表（不读文件内容、不删除），方便查看本地已有材料并支持一键上传。",
            "parameters": {
                "type": "object",
                "properties": {
                    "dest_dir": {"type": "string", "description": "本机目录路径，支持 \"desktop\"、\"downloads\" 或具体 Windows 路径"},
                },
                "required": ["dest_dir"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "local_upload_to_activity",
            "description": "（仅桌面端）将用户本机指定路径的文件上传归档到工作台对应活动目录。",
            "parameters": {
                "type": "object",
                "properties": {
                    "project": {"type": "string", "description": "项目完整名称"},
                    "activity": {"type": "string", "description": "活动目录名"},
                    "local_path": {"type": "string", "description": "用户本机文件完整路径"},
                    "sub": {"type": "string", "description": "可选，目标子目录名"},
                },
                "required": ["project", "activity", "local_path"],
            },
        },
    },
]

V7_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "v7_resolve_unit",
            "description": "（v7 工作台）在 PG 领域模型中按关键词模糊定位活动/连续小组/专业个案，并绑定当前会话上下文 active_unit_id。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "服务单元关键词或标题简称"},
                    "project_hint": {"type": "string", "description": "可选，项目名或简称提示"},
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "v7_inspect_unit",
            "description": "（v7 工作台）查看指定服务单元的结构化事实卡、交付物状态与红黄灯迎检体检摘要。",
            "parameters": {
                "type": "object",
                "properties": {
                    "unit_id": {"type": "string", "description": "可选，默认使用当前会话绑定的 active_unit_id"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "v7_update_unit_facts",
            "description": "（v7 工作台）直接修改指定服务单元的结构化事实卡（日期、地点、人数、预算等，自动递增 facts_rev），可选附带一条速记，并推送 ui_refresh 实时刷新前端卡片。",
            "parameters": {
                "type": "object",
                "properties": {
                    "unit_id": {"type": "string", "description": "可选，默认使用当前会话绑定的 active_unit_id"},
                    "facts_patch": {"type": "object", "description": "要更新的事实字段字典，如 occurred_date/location/actual_count/volunteer_count/highlights"},
                    "note": {"type": "string", "description": "可选，同步追加的一手现场速记"},
                },
                "required": ["facts_patch"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "v7_run_pulse_pack",
            "description": "（v7 工作台）一键触发三脉冲或个案打包生成（pre_pack=备料包、post_pack=交差包、finance_pack=报账包、case_pack=个案包）。默认保护 wps_edited 人工精修稿。",
            "parameters": {
                "type": "object",
                "properties": {
                    "unit_id": {"type": "string", "description": "可选，默认使用当前会话绑定的 active_unit_id"},
                    "pack_kind": {
                        "type": "string",
                        "enum": ["pre_pack", "post_pack", "finance_pack", "case_pack"],
                    },
                    "force_overwrite_keys": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "可选，需强制覆盖 wps_edited 的交付物 key 列表",
                    },
                },
                "required": ["pack_kind"],
            },
        },
    },
]
TOOL_SCHEMAS.extend(V7_TOOL_SCHEMAS)

_TOOL_STATUS_LABEL = {
    "resolve_activity": "正在定位项目与活动…",
    "get_my_todos": "正在整理你的待办与预警…",
    "check_activity_gaps": "正在核对 15 项材料清单…",
    "generate_material": "正在起草并填充机构模板…",
    "add_field_note": "正在保存现场速记…",
    "search_kb": "正在检索知识库与项目资料…",
    "query_people": "正在查询人员通讯录…",
    "propose_confirm_action": "正在准备确认卡片…",
    "local_save_workbench_file": "正在定位工作台文件并下发保存到本机…",
    "local_list_dir": "正在请求桌面端列出本机目录…",
    "local_upload_to_activity": "正在请求桌面端上传本机文件…",
    "v7_resolve_unit": "正在定位服务单元…",
    "v7_inspect_unit": "正在读取事实卡与体检报告…",
    "v7_update_unit_facts": "正在更新活动事实卡…",
    "v7_run_pulse_pack": "正在一键生成阶段材料包…",
}


def tool_status_label(name: str, args: dict[str, Any] | None = None) -> str:
    if name == "generate_material":
        task = str((args or {}).get("task") or "").strip()
        label = _TASK_LABELS.get(task, "材料")
        return f"正在生成{label}…"
    return _TOOL_STATUS_LABEL.get(name, f"正在执行 {name}…")


def _strip_activity_prefix(rel_path: str, act_dirname: str) -> str:
    raw = str(rel_path or "").strip().lstrip("/")
    prefix = f"活动/{act_dirname}/"
    if raw.startswith(prefix):
        return raw[len(prefix):]
    return raw


def _file_urls(project: str, activity: str, rel_inside_act: str) -> tuple[str, str]:
    p_q = urllib.parse.quote(project, safe="")
    a_q = urllib.parse.quote(activity, safe="")
    f_q = urllib.parse.quote(rel_inside_act, safe="")
    base = f"/sw-api/api/projects/{p_q}/activities/{a_q}"
    return f"{base}/download?path={f_q}", f"{base}/preview?path={f_q}"


def _build_artifact_card(
    *,
    project: str,
    activity: str,
    task: str,
    run_res: dict[str, Any],
) -> dict[str, Any]:
    task_label = _TASK_LABELS.get(task, "材料")
    rel_inside = _strip_activity_prefix(str(run_res.get("path") or ""), activity)
    filename = Path(rel_inside).name or rel_inside
    dl_url, preview_url = _file_urls(project, activity, rel_inside)
    preview_txt = str(run_res.get("preview") or "").strip()
    summary = preview_txt[:180].replace("\n", " ") + ("…" if len(preview_txt) > 180 else "")
    warnings = list(run_res.get("warnings") or [])
    return {
        "type": "artifact",
        "title": f"已生成{task_label}",
        "project": project,
        "activity": activity,
        "task": task,
        "filename": filename,
        "rel_path": rel_inside,
        "download_url": dl_url,
        "preview_url": preview_url,
        "backup_path": str(run_res.get("backup_path") or ""),
        "summary": summary or f"已完成「{filename}」填充与保存。",
        "warnings": warnings,
        "incomplete_content": bool(run_res.get("incomplete_content", False)),
        "client_action": {
            "type": "open_file",
            "project": project,
            "activity": activity,
            "rel_path": rel_inside,
            "filename": filename,
        },
    }


def _next_step_hint(check_res: dict[str, Any], workflow_stage: str) -> str:
    items = check_res.get("items") or []
    missing = [str(it.get("name") or "") for it in items if it.get("status") in ("missing", "partial")]
    if workflow_stage == "changes_requested":
        return "督导已退回修改，请先按批注补齐或重写材料后重新提交审阅。"
    if workflow_stage == "approved":
        return "该活动已通过督导审阅，可直接导出验收包归档。"
    if any("计划书" in m for m in missing):
        return "建议先生成活动计划书。"
    if any("照片" in m for m in missing):
        return "建议补传现场照片或物资照。"
    if any("简报" in m for m in missing):
        return "建议一键生成活动简报。"
    if any("总结" in m for m in missing):
        return "建议生成活动总结报告。"
    if missing:
        return f"还缺 {len(missing)} 项材料：{ '、'.join(missing[:3]) }。"
    if workflow_stage == "draft":
        return "材料已基本齐备，可以提交督导审阅。"
    return "继续按流程跟进即可。"


class CopilotToolbox:
    """绑定当前会话与用户身份的工具执行器。"""

    def __init__(
        self,
        *,
        user: dict[str, Any],
        conn,
        session: dict[str, Any],
        client_ip: str = "",
        emit_card: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.user = user
        self.conn = conn
        self.session = session
        self.client_ip = client_ip
        self.emit_card = emit_card
        self.cards: list[dict[str, Any]] = []
        self.active_project: str = str(session.get("active_project") or "")
        self.active_activity: str = str(session.get("active_activity") or "")
        ctx = session.get("context") if isinstance(session.get("context"), dict) else {}
        self.active_unit_id: str = str(ctx.get("active_unit_id") or "")
        self.context_dirty = False

    def _add_card(self, card: dict[str, Any]) -> None:
        self.cards.append(card)
        if self.emit_card is not None:
            self.emit_card(card)

    def _set_active(self, project: str, activity: str) -> None:
        p = str(project or "").strip()
        a = str(activity or "").strip()
        if p and a and (p != self.active_project or a != self.active_activity):
            self.active_project = p
            self.active_activity = a
            self.context_dirty = True

    def execute(self, name: str, raw_args: dict[str, Any] | str) -> dict[str, Any]:
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except Exception:
                return {"ok": False, "error": "工具参数 JSON 解析失败"}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}

        handler = getattr(self, f"_tool_{name}", None)
        if handler is None:
            return {"ok": False, "error": f"不支持的工具：{name}"}
        try:
            return handler(args)
        except ApiError as exc:
            return {"ok": False, "code": exc.code, "error": exc.message, "hint": exc.hint}
        except HTTPException as exc:
            return {"ok": False, "status": exc.status_code, "error": str(exc.detail)}
        except Exception as exc:
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

    def _tool_resolve_activity(self, args: dict[str, Any]) -> dict[str, Any]:
        query = str(args.get("query") or "").strip()
        project_hint = str(args.get("project_hint") or self.active_project or "").strip()
        include_planned = bool(args.get("include_planned", True))
        res = _resolver.resolve_activity(
            query,
            self.user,
            project_hint=project_hint,
            include_planned=include_planned,
        )
        if res["status"] == "unique" and res["best"]:
            best = res["best"]
            if best.get("exists"):
                self._set_active(best["project"], best["dirname"])
            return {"ok": True, **res}
        if res["status"] == "ambiguous":
            self._add_card({
                "type": "disambiguation",
                "title": f"找到多个与「{query}」相关的活动，请点选一个：",
                "query": query,
                "candidates": [
                    {
                        "project": c["project"],
                        "project_short": c.get("project_short") or c["project"],
                        "activity": c["dirname"],
                        "name": c.get("name") or c["dirname"],
                        "exists": bool(c.get("exists")),
                        "workflow_stage": c.get("workflow_stage") or "",
                    }
                    for c in res["candidates"][:5]
                ],
            })
        return {"ok": True, **res}

    def _tool_get_my_todos(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.shared.dashboard_svc import build_dashboard

        project_filter = str(args.get("project") or "").strip()
        dash = build_dashboard(self.user, use_cache=True)
        todos = list(dash.get("todos") or [])
        alerts = list(dash.get("alerts") or [])
        if project_filter:
            todos = [t for t in todos if not t.get("project") or project_filter in str(t.get("project"))]
            alerts = [a for a in alerts if project_filter in str(a.get("project"))]
        return {
            "ok": True,
            "todos": todos[:15],
            "alerts": alerts[:10],
            "project_count": len(dash.get("projects") or []),
        }

    def _tool_check_activity_gaps(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.shared.agent_ops import _sw_activity_dir
        from api.shared.domain import activity_yaml_data
        from engine import checks as _checks

        project = str(args.get("project") or self.active_project or "").strip()
        activity = str(args.get("activity") or self.active_activity or "").strip()
        if not project or not activity:
            return {"ok": False, "error": "请先提供 project 与 activity"}
        act_dir, meta = _sw_activity_dir(project, activity, self.user, write=False)
        self._set_active(meta["name"], act_dir.name)
        chk = _checks.merge_review_status(_checks.check(act_dir), _checks.read_reviews(act_dir))
        act_meta = activity_yaml_data(act_dir)
        wf = act_meta.get("workflow") if isinstance(act_meta.get("workflow"), dict) else {}
        wf_stage = str(wf.get("stage") or "draft")
        items = chk.get("items") or []
        missing = [
            {"no": it.get("no"), "name": it.get("name"), "status": it.get("status")}
            for it in items
            if it.get("status") in ("missing", "partial")
        ]
        from api.services.activity_files import is_user_visible_name
        files = sorted(
            p.relative_to(act_dir).as_posix()
            for p in act_dir.rglob("*")
            if p.is_file()
            and not any(not is_user_visible_name(part, is_dir=True) for part in p.relative_to(act_dir).parts[:-1])
            and is_user_visible_name(p.name, is_dir=False)
        )
        return {
            "ok": True,
            "project": meta["name"],
            "activity": act_dir.name,
            "code": str(act_meta.get("code") or ""),
            "workflow_stage": wf_stage,
            "complete": bool(chk.get("complete")),
            "missing_count": len(missing),
            "missing": missing,
            "files": files[:30],
            "next_step": _next_step_hint(chk, wf_stage),
        }

    def _tool_generate_material(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.shared.agent_ops import _sw_run_impl

        project = str(args.get("project") or self.active_project or "").strip()
        activity = str(args.get("activity") or self.active_activity or "").strip()
        task = _resolver.resolve_task(str(args.get("task") or ""))
        if not project or not activity:
            return {"ok": False, "error": "缺少 project 或 activity，请先调用 resolve_activity"}
        if not task:
            return {"ok": False, "error": "不支持的材料类型，可选：plan/brief/summary/supervision/notice"}

        san = _guardrails.sanitize_user_instructions(str(args.get("extra_instructions") or ""))
        if san["blocked"]:
            return {"ok": False, "code": "PII_BLOCKED", "error": san["message"]}
        extra_warnings = list(san["warnings"] or [])

        # 轻量化应用当前用户隔离的写作习惯与偏好（绝不覆盖本轮显式要求）
        extra_text = san["text"]
        req_style = str(args.get("style") or "").strip()
        try:
            from . import user_skills as _user_skills
            u_prof = _user_skills.get_user_skill(int(self.user["id"])).get("profile") or {}
            habit_bits: list[str] = []
            if not req_style and u_prof.get("preferred_style"):
                habit_bits.append(f"优先文风：{u_prof['preferred_style']}")
            if u_prof.get("writing_habits"):
                habit_bits.append(f"个人写作习惯：{'；'.join(u_prof['writing_habits'])}")
            if u_prof.get("avoid_phrases"):
                habit_bits.append(f"避免表达：{'；'.join(u_prof['avoid_phrases'])}")
            if habit_bits:
                habit_note = "（用户个人习惯参考：" + "，".join(habit_bits) + "）"
                extra_text = f"{extra_text}\n{habit_note}".strip() if extra_text else habit_note
        except Exception:
            pass

        body = {
            "project": project,
            "activity": activity,
            "task": task,
            "style": req_style,
            "extra_instructions": extra_text,
            "with_images": bool(args.get("with_images", False)),
            "auto_backup": True,
        }
        try:
            res = _sw_run_impl(body, None, self.conn, self.user, client_ip=self.client_ip)
        except ApiError as exc:
            if exc.code == "ACTIVITY_NOT_FOUND":
                action = _store.create_pending_action(
                    self.session["id"],
                    int(self.user["id"]),
                    "create_activity",
                    f"活动目录「{activity}」尚未创建，是否先在「{project}」下新建该活动？",
                    {"project": project, "dirname": activity},
                )
                self._add_card({
                    "type": "confirm",
                    "action_id": action["id"],
                    "action_type": "create_activity",
                    "summary": action["summary"],
                    "payload": action["payload"],
                })
                return {
                    "ok": False,
                    "code": "ACTIVITY_NOT_FOUND",
                    "error": f"活动目录尚未创建：{activity}，已推送新建确认卡",
                    "action_id": action["id"],
                }
            raise

        actual_act = str(res.get("activity") or activity)
        self._set_active(project, actual_act)
        card = _build_artifact_card(project=project, activity=actual_act, task=task, run_res=res)
        if extra_warnings:
            card["warnings"] = [*extra_warnings, *card["warnings"]]
        self._add_card(card)
        return {
            "ok": True,
            "project": project,
            "activity": actual_act,
            "task": task,
            "path": card["rel_path"],
            "filename": card["filename"],
            "backup_path": card["backup_path"],
            "warnings": card["warnings"],
            "incomplete_content": card["incomplete_content"],
            "summary": card["summary"],
        }

    def _tool_add_field_note(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.shared.agent_ops import _sw_activity_dir
        from engine import field_notes as _fn

        project = str(args.get("project") or self.active_project or "").strip()
        activity = str(args.get("activity") or self.active_activity or "").strip()
        text = str(args.get("text") or "").strip()
        if not project or not activity:
            return {"ok": False, "error": "缺少 project 或 activity，请先定位活动"}
        if not text:
            return {"ok": False, "error": "速记内容不能为空"}
        pii = _guardrails.detect_pii(text)
        if pii["has_high_risk"]:
            return {
                "ok": False,
                "code": "PII_BLOCKED",
                "error": "现场速记中疑似包含身份证号或银行卡号，请先脱敏后再记录。",
            }
        act_dir, meta = _sw_activity_dir(project, activity, self.user, write=True)
        self._set_active(meta["name"], act_dir.name)
        author = str(self.user.get("real_name") or self.user.get("username") or "")
        entry = _fn.append_field_note(act_dir, text, author=author, source="copilot")
        return {
            "ok": True,
            "project": meta["name"],
            "activity": act_dir.name,
            "note": entry,
        }

    def _tool_search_kb(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.shared.agent_ops import unified_search

        query = str(args.get("query") or "").strip()
        project = str(args.get("project") or "").strip()
        limit = max(1, min(int(args.get("limit") or 6), 15))
        if not query:
            return {"ok": False, "error": "检索关键词不能为空"}
        res = unified_search(query, project, limit, self.user)
        return {"ok": True, **res}

    def _tool_query_people(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.people import _actor
        from engine import people as _people

        query = str(args.get("query") or "").strip()
        limit = max(1, min(int(args.get("limit") or 10), 20))
        if self.conn is None:
            return {"ok": False, "error": "当前环境未连接通讯录数据库"}
        actor = _actor(self.conn, self.user)
        res = _people.list_people(self.conn, actor, q=query, limit=limit)
        return {
            "ok": True,
            "total": int(res.get("total") or 0),
            "items": res.get("items") or [],
        }

    def _tool_propose_confirm_action(self, args: dict[str, Any]) -> dict[str, Any]:
        action_type = str(args.get("action_type") or "").strip()
        summary = str(args.get("summary") or "").strip()
        payload = args.get("payload") if isinstance(args.get("payload"), dict) else {}
        if action_type not in _CONFIRM_ACTION_TYPES:
            return {"ok": False, "error": f"不支持的确认动作类型：{action_type}"}
        if not summary:
            summary = f"确认执行操作：{action_type}"
        action = _store.create_pending_action(
            self.session["id"],
            int(self.user["id"]),
            action_type,
            summary,
            payload,
        )
        card = {
            "type": "confirm",
            "action_id": action["id"],
            "action_type": action_type,
            "summary": summary,
            "payload": payload,
        }
        self._add_card(card)
        return {"ok": True, "action_id": action["id"], "status": "pending", "summary": summary}

    def _tool_local_save_workbench_file(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.services.activity_files import is_user_visible_entry
        from api.shared.domain import activity_meta_or_404

        project = str(args.get("project") or self.active_project or "").strip()
        activity = str(args.get("activity") or self.active_activity or "").strip()
        hint = str(args.get("filename_hint") or "").strip()
        dest_dir = str(args.get("dest_dir") or "desktop").strip() or "desktop"
        if not project or not activity:
            return {"ok": False, "error": "请先明确项目与活动名称"}
        if not hint:
            return {"ok": False, "error": "请提供要保存的文件关键词或名称"}

        act_dir, _meta = activity_meta_or_404(project, activity, self.user, write=False)
        self._set_active(project, activity)

        candidates: list[tuple[int, float, Path, str]] = []
        hint_low = hint.lower()
        for f in act_dir.rglob("*"):
            if not f.is_file():
                continue
            if not is_user_visible_entry(f):
                continue
            rel = f.relative_to(act_dir).as_posix()
            # 跳过隐藏/内部父目录
            if any(part.startswith((".", "_")) for part in Path(rel).parts[:-1]):
                continue
            name_low = f.name.lower()
            score = 0
            if name_low == hint_low:
                score = 100
            elif hint_low in name_low:
                score = 80
            elif hint_low in rel.lower():
                score = 50
            if score > 0:
                if f.suffix.lower() in (".docx", ".xlsx", ".pdf"):
                    score += 10
                candidates.append((score, f.stat().st_mtime, f, rel))

        if not candidates:
            available = [
                f.relative_to(act_dir).as_posix()
                for f in sorted(act_dir.rglob("*"))
                if f.is_file() and is_user_visible_entry(f)
                and not any(p.startswith((".", "_")) for p in f.relative_to(act_dir).parts[:-1])
            ][:15]
            return {
                "ok": False,
                "error": f"活动「{activity}」中未找到匹配「{hint}」的文件",
                "available_files": available,
            }

        candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
        _score, _mt, chosen, rel_path = candidates[0]
        dl_url, _preview_url = _file_urls(project, activity, rel_path)
        card = {
            "type": "local_fs",
            "card_id": f"lfs_{_store.uuid.uuid4().hex[:10]}" if hasattr(_store, "uuid") else f"lfs_{hash((project, activity, rel_path, dest_dir)) & 0xffffffff:x}",
            "action": "save_file",
            "project": project,
            "activity": activity,
            "filename": chosen.name,
            "rel_path": rel_path,
            "download_url": dl_url,
            "dest_dir": dest_dir,
            "status": "pending",
        }
        self._add_card(card)
        return {
            "ok": True,
            "action": "save_file",
            "dispatched_to_desktop": True,
            "filename": chosen.name,
            "rel_path": rel_path,
            "dest_dir": dest_dir,
            "note": "已向桌面客户端下发本地保存动作卡（白名单目录自动保存，非白名单会弹窗并展示授权卡片）。",
        }

    def _tool_local_list_dir(self, args: dict[str, Any]) -> dict[str, Any]:
        dest_dir = str(args.get("dest_dir") or "desktop").strip() or "desktop"
        card = {
            "type": "local_fs",
            "card_id": f"lfs_list_{hash((dest_dir, self.session.get('id'))) & 0xffffffff:x}",
            "action": "list_dir",
            "project": self.active_project,
            "activity": self.active_activity,
            "dest_dir": dest_dir,
            "status": "pending",
        }
        self._add_card(card)
        return {
            "ok": True,
            "action": "list_dir",
            "dispatched_to_desktop": True,
            "dest_dir": dest_dir,
            "note": "已向桌面客户端下发列目录动作卡（白名单内自动显示文件列表，非白名单会弹窗请求授权）。",
        }

    def _tool_local_upload_to_activity(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.shared.domain import activity_meta_or_404

        project = str(args.get("project") or self.active_project or "").strip()
        activity = str(args.get("activity") or self.active_activity or "").strip()
        local_path = str(args.get("local_path") or "").strip()
        sub = str(args.get("sub") or "").strip()
        if not project or not activity or not local_path:
            return {"ok": False, "error": "缺少 project / activity / local_path"}
        activity_meta_or_404(project, activity, self.user, write=True)
        self._set_active(project, activity)
        card = {
            "type": "local_fs",
            "card_id": f"lfs_up_{hash((project, activity, local_path)) & 0xffffffff:x}",
            "action": "upload_file",
            "project": project,
            "activity": activity,
            "local_path": local_path,
            "filename": Path(local_path.replace("\\", "/")).name,
            "sub": sub,
            "status": "pending",
        }
        self._add_card(card)
        return {
            "ok": True,
            "action": "upload_file",
            "dispatched_to_desktop": True,
            "project": project,
            "activity": activity,
            "local_path": local_path,
            "note": "已向桌面客户端下发上传动作卡。",
        }

    # ------------------------------------------------------------------
    # v7 领域模型事实卡与三脉冲打包工具
    # ------------------------------------------------------------------

    def _v7_ctx_unit_id(self, args: dict[str, Any]) -> str:
        uid = str(args.get("unit_id") or self.active_unit_id or "").strip()
        if not uid:
            raise ApiError(400, "MISSING_UNIT", "请先定位或传入 unit_id")
        return uid

    def _tool_v7_resolve_unit(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.v7_common import allowed_project_keys
        from engine.v7 import repo as _v7_repo

        query = str(args.get("query") or "").strip().lower()
        project_hint = str(args.get("project_hint") or "").strip().lower()
        if not query:
            return {"ok": False, "error": "缺少 query"}
        allowed = allowed_project_keys(self.user)
        projs = _v7_repo.list_projects(self.conn, allowed_projects=allowed)
        if project_hint:
            filtered = [
                p for p in projs
                if project_hint in str(p.get("name") or "").lower()
                or project_hint in str(p.get("slug") or "").lower()
                or project_hint in str(p.get("short_name") or "").lower()
            ]
            if filtered:
                projs = filtered

        matches: list[dict[str, Any]] = []
        for p in projs:
            for u in _v7_repo.list_units(self.conn, p["id"]):
                hay = f"{u.get('title') or ''} {u.get('code') or ''} {u.get('legacy_dirname') or ''}".lower()
                if query in hay or (len(query) >= 2 and all(ch in hay for ch in query[:4])):
                    matches.append({
                        "unit_id": u["id"],
                        "project_id": p["id"],
                        "project_name": p.get("short_name") or p["slug"],
                        "title": u["title"],
                        "unit_kind": u["unit_kind"],
                        "code": u.get("code") or "",
                        "exact": query in hay,
                    })
        matches.sort(key=lambda m: (0 if m["exact"] else 1, m["title"]))
        if not matches:
            return {"ok": True, "status": "not_found", "matches": []}
        if len(matches) == 1 or (matches[0]["exact"] and not (len(matches) > 1 and matches[1]["exact"])):
            top = matches[0]
            self.active_unit_id = top["unit_id"]
            self.context_dirty = True
            return {"ok": True, "status": "matched", "unit": top}
        return {"ok": True, "status": "ambiguous", "matches": matches[:5]}

    def _tool_v7_inspect_unit(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.v7_common import require_v7_unit, v7_blobs_root
        from engine.v7 import audit_engine as _v7_audit, repo as _v7_repo

        uid = self._v7_ctx_unit_id(args)
        unit, proj = require_v7_unit(self.conn, self.user, uid, write=False)
        facts = _v7_repo.ensure_unit_facts(self.conn, uid)
        dlvs = _v7_repo.list_deliverables(self.conn, proj["id"], unit_id=uid)
        aud = _v7_audit.run_unit_audit(self.conn, uid, blobs_root=v7_blobs_root())
        return {
            "ok": True,
            "project": {"id": proj["id"], "name": proj.get("short_name") or proj["slug"]},
            "unit": unit,
            "facts": facts,
            "deliverables": [
                {
                    "key": d["deliverable_key"],
                    "source": d["source"],
                    "has_file": bool(d.get("current_asset_id")),
                    "has_signed": bool(d.get("signed_asset_id")),
                    "facts_rev": d.get("based_on_facts_rev"),
                }
                for d in dlvs
            ],
            "audit": aud,
        }

    def _tool_v7_update_unit_facts(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.v7_common import require_v7_unit, v7_blobs_root
        from engine.v7 import audit_engine as _v7_audit, repo as _v7_repo

        uid = self._v7_ctx_unit_id(args)
        _unit, _proj = require_v7_unit(self.conn, self.user, uid, write=True)
        patch = args.get("facts_patch") if isinstance(args.get("facts_patch"), dict) else {}
        note_text = str(args.get("note") or "").strip()
        username = str(self.user.get("username") or "")

        res = _v7_repo.update_unit_facts(self.conn, uid, patch, updated_by=username)
        note_obj = None
        if note_text:
            from engine.v7 import inbox_pipeline as _v7_inb

            note_obj = _v7_repo.add_unit_note(self.conn, uid, _v7_inb.mask_high_risk_pii(note_text), source="copilot", author=username)
        aud = _v7_audit.run_unit_audit(self.conn, uid, blobs_root=v7_blobs_root())

        self.active_unit_id = uid
        self._add_card({
            "type": "ui_refresh",
            "unit_id": uid,
            "facts_rev": res["facts"]["facts_rev"],
            "changed_fields": res["changed_fields"],
            "note_added": bool(note_obj),
        })
        return {
            "ok": True,
            "unit_id": uid,
            "facts": res["facts"],
            "changed": res["changed"],
            "changed_fields": res["changed_fields"],
            "note": note_obj,
            "audit_summary": aud["summary"],
        }

    def _tool_v7_run_pulse_pack(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.v7_common import require_v7_unit, v7_blobs_root
        from engine.v7 import audit_engine as _v7_audit, pack_generator as _v7_packs, series_and_case as _v7_sc

        uid = self._v7_ctx_unit_id(args)
        _unit, _proj = require_v7_unit(self.conn, self.user, uid, write=True)
        pack_kind = str(args.get("pack_kind") or "").strip().lower()
        forced = set(args.get("force_overwrite_keys") or [])
        broot = v7_blobs_root()
        username = str(self.user.get("username") or "")

        if pack_kind == "pre_pack":
            res = _v7_packs.generate_pre_pack(
                self.conn,
                uid,
                force_overwrite_keys=forced,
                llm_fn=_v7_packs.default_llm_writer,
                blobs_root=broot,
                uploaded_by=username,
            )
        elif pack_kind == "post_pack":
            res = _v7_packs.generate_post_pack(
                self.conn,
                uid,
                force_overwrite_keys=forced,
                llm_fn=_v7_packs.default_llm_writer,
                blobs_root=broot,
                uploaded_by=username,
            )
        elif pack_kind == "finance_pack":
            res = _v7_packs.generate_finance_pack(self.conn, uid, force_overwrite_keys=forced, blobs_root=broot, uploaded_by=username)
        elif pack_kind == "case_pack":
            res = _v7_sc.generate_case_deliverables(self.conn, uid, blobs_root=broot)
        else:
            return {"ok": False, "error": f"不支持的 pack_kind：{pack_kind}"}

        aud = _v7_audit.run_unit_audit(self.conn, uid, blobs_root=broot)
        self._add_card({
            "type": "ui_refresh",
            "unit_id": uid,
            "pack_kind": pack_kind,
            "generated_keys": [g["deliverable_key"] for g in (res.get("generated") or res.get("rendered") or [])],
            "skipped_wps_edited": res.get("skipped_wps_edited") or [],
        })
        return {"ok": True, "unit_id": uid, "pack_kind": pack_kind, "result": res, "audit_summary": aud["summary"]}


def execute_confirmed_action(
    action: dict[str, Any],
    user: dict[str, Any],
    conn,
    *,
    client_ip: str = "",
) -> dict[str, Any]:
    """在用户点击「确认执行」后，按现有 RBAC 真正执行对应动作。"""
    atype = str(action.get("action_type") or "")
    payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}

    if atype == "submit_review":
        from api.routes.activities import api_transition_activity_workflow

        project = str(payload.get("project") or "").strip()
        activity = str(payload.get("activity") or "").strip()
        comment = str(payload.get("comment") or "").strip()
        if not project or not activity:
            raise ApiError(400, "VALIDATION", "缺少 project 或 activity")
        return api_transition_activity_workflow(
            project,
            activity,
            {"action": "submit", "comment": comment, "ai_precheck": True},
            request=None,
            user=user,
            conn=conn,
        )

    if atype == "create_activity":
        from api.routes.activities import api_create_activity

        project = str(payload.get("project") or "").strip()
        dirname = str(payload.get("dirname") or "").strip()
        if not project or not dirname:
            raise ApiError(400, "VALIDATION", "缺少 project 或 dirname")
        body: dict[str, Any] = {"dirname": dirname}
        if isinstance(payload.get("fields"), dict):
            body["fields"] = payload["fields"]
        if payload.get("code"):
            body["code"] = payload["code"]
        return api_create_activity(project, body, user, conn)

    if atype == "delete_file":
        from api.services.activity_files import ActivityFileError, soft_delete_file
        from api.shared import audit as _audit_mod
        from api.shared.agent_ops import _sw_activity_dir

        project = str(payload.get("project") or "").strip()
        activity = str(payload.get("activity") or "").strip()
        rel_in = str(payload.get("path") or "").strip()
        if not project or not activity or not rel_in:
            raise ApiError(400, "VALIDATION", "缺少 project、activity 或 path")
        act_dir, meta = _sw_activity_dir(project, activity, user, write=True)
        try:
            rel_path, trash_path = soft_delete_file(act_dir, rel_in)
        except ActivityFileError as exc:
            raise ApiError(exc.status, exc.code, exc.message) from None
        if conn is not None:
            _audit_mod.audit(
                conn,
                user["id"],
                "delete_activity_file",
                project=meta["name"],
                target=rel_path,
                detail={"activity": act_dir.name, "via": "copilot_confirm", "trash": trash_path},
                ip=client_ip or "api",
            )
        return {"ok": True, "path": rel_path, "trash": trash_path}

    raise ApiError(400, "VALIDATION", f"未知确认动作类型：{atype}")
