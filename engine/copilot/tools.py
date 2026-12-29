"""Copilot 业务工具集与高风险确认动作执行器（纯 v7）。

设计约束：
- 全部工具强制使用当前登录用户的 `user` 与 `conn`，绝不绕过 RBAC；
- 保留人员库、公共知识库、v7 领域模型事实卡/三脉冲工具与用户自定义技能（user_skills）注入；
- 高风险确认动作支持 `submit_review`（提交 v7 服务单元督导审阅）与 `delete_asset`（解绑资产）。
"""
from __future__ import annotations

import json
from typing import Any, Callable

from fastapi import HTTPException

from api.errors import ApiError
from engine import llm_guardrails as _guardrails
from . import store as _store

_CONFIRM_ACTION_TYPES = {"submit_review", "delete_asset", "v7_create_unit"}

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "get_my_todos",
            "description": "查询当前用户可见 v7 项目下的今日待办、缺项目书提醒、红灯预警、督导驳回与待审单元。",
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
            "name": "v7_resolve_unit",
            "description": "（v7 工作台）按关键词模糊定位活动/连续小组/专业个案，并绑定当前会话上下文 active_unit_id。",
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
                    "facts_patch": {"type": "object", "description": "要更新的事实字段字典"},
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
            "description": "（v7 工作台）一键触发三脉冲或个案打包生成（pre_pack/post_pack/finance_pack/case_pack），默认保护 wps_edited 人工精修稿。",
            "parameters": {
                "type": "object",
                "properties": {
                    "unit_id": {"type": "string", "description": "可选，默认使用当前会话绑定的 active_unit_id"},
                    "pack_kind": {
                        "type": "string",
                        "enum": ["pre_pack", "post_pack", "finance_pack", "case_pack"],
                    },
                },
                "required": ["pack_kind"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_kb",
            "description": "检索政策知识库与公共参考资料片段。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词"},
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
            "description": "查询人员通讯录（支持待回访 follow_due / 逾期 overdue_days 筛选，电话仅返回脱敏值）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "姓名、楼栋、标签或关键词（查待回访时可留空）"},
                    "follow_due": {"type": "boolean", "description": "为 true 时仅筛选到期待回访人员"},
                    "overdue_days": {"type": "integer", "description": "可选，筛选逾期天数"},
                    "limit": {"type": "integer", "description": "返回条数，默认 10"},
                },
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "add_person_note",
            "description": "为指定居民/志愿者新增一条走访或跟进记录（敏感证件/卡号自动脱敏）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "person_id": {"type": "integer", "description": "人员通讯录 ID"},
                    "content": {"type": "string", "description": "走访/跟进内容"},
                    "next_follow_at": {"type": "string", "description": "可选，下次跟进日期 YYYY-MM-DD"},
                },
                "required": ["person_id", "content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "v7_add_note",
            "description": "向当前或指定 v7 服务单元追加一条现场速记（敏感证件/卡号自动脱敏）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "unit_id": {"type": "string", "description": "服务单元 ID（省略则用当前活跃单元）"},
                    "content": {"type": "string", "description": "现场速记内容"},
                },
                "required": ["content"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "ai_tone_polish_deliverable",
            "description": "对指定 v7 交付物（.docx）执行去 AI 味说人话润色并生成新版本（保留数字事实）。",
            "parameters": {
                "type": "object",
                "properties": {
                    "unit_id": {"type": "string", "description": "服务单元 ID（省略则用当前活跃单元）"},
                    "deliverable_key": {"type": "string", "description": "交付物 key，如 brief / summary / plan"},
                    "doc_type": {"type": "string", "description": "文书类型：brief / summary / plan 等"},
                },
                "required": ["deliverable_key"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "propose_confirm_action",
            "description": "针对高风险操作（submit_review 提交督导审阅、v7_create_unit 新建服务单元、delete_asset 解绑资产）生成确认卡片，由用户点击确认后才执行。",
            "parameters": {
                "type": "object",
                "properties": {
                    "action_type": {"type": "string", "enum": ["submit_review", "v7_create_unit", "delete_asset"]},
                    "summary": {"type": "string", "description": "用人话概括即将执行的操作与影响"},
                    "payload": {
                        "type": "object",
                        "description": "submit_review={unit_id,comment?}；v7_create_unit={project_id,title,unit_kind?,occurred_date?}；delete_asset={unit_id,asset_id}",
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
            "name": "local_list_dir",
            "description": "（仅桌面端）只读列出用户本机指定目录下的文件列表。",
            "parameters": {
                "type": "object",
                "properties": {
                    "dest_dir": {"type": "string", "description": "支持 desktop / downloads 或具体 Windows 路径"},
                },
                "required": ["dest_dir"],
            },
        },
    },
]

_TOOL_STATUS_LABEL = {
    "get_my_todos": "正在整理你的待办与预警…",
    "search_kb": "正在检索机构资料库…",
    "query_people": "正在查询人员通讯录…",
    "add_person_note": "正在记录居民走访跟进…",
    "v7_add_note": "正在保存现场速记…",
    "ai_tone_polish_deliverable": "正在为你润色文稿去 AI 味…",
    "propose_confirm_action": "正在准备确认卡片…",
    "local_list_dir": "正在请求桌面端列出本机目录…",
    "v7_resolve_unit": "正在定位服务单元…",
    "v7_inspect_unit": "正在读取事实卡与体检报告…",
    "v7_update_unit_facts": "正在更新活动事实卡…",
    "v7_run_pulse_pack": "正在一键生成阶段材料包…",
}


def tool_status_label(name: str, _args: dict[str, Any] | None = None) -> str:
    return _TOOL_STATUS_LABEL.get(name, f"正在执行 {name}…")


class CopilotToolbox:
    """绑定当前会话与用户身份的 v7 工具执行器。"""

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

    def _user_habit_suffix(self) -> str:
        return ""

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

    def _tool_get_my_todos(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.v7_projects import api_v7_dashboard

        project_filter = str(args.get("project") or "").strip()
        dash = api_v7_dashboard(user=self.user, conn=self.conn)
        todos = list(dash.get("todos") or [])
        if project_filter:
            todos = [t for t in todos if project_filter in str(t.get("project_name") or "")]
        return {
            "ok": True,
            "summary": dash.get("summary") or {},
            "todos": todos[:15],
            "project_count": len(dash.get("projects") or []),
        }

    def _tool_search_kb(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.kb import kb_search

        query = str(args.get("query") or "").strip()
        if not query:
            return {"ok": False, "error": "检索关键词不能为空"}
        limit = max(1, min(int(args.get("limit") or 6), 15))
        if self.conn is not None:
            res = kb_search(q=query, limit=limit, user=self.user, conn=self.conn)
        else:
            res = kb_search(q=query, limit=limit, user=self.user)
        return {"ok": True, **(res if isinstance(res, dict) else {"items": res})}

    def _tool_query_people(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.people import _actor
        from engine import people as _people

        query = str(args.get("query") or "").strip()
        follow_due = bool(args.get("follow_due", False))
        overdue_days = int(args.get("overdue_days") or 0)
        limit = max(1, min(int(args.get("limit") or 10), 20))
        if self.conn is None:
            return {"ok": False, "error": "当前环境未连接通讯录数据库"}
        actor = _actor(self.conn, self.user)
        kwargs: dict[str, Any] = {"q": query, "limit": limit}
        if follow_due:
            kwargs["follow_due"] = True
        if overdue_days > 0:
            kwargs["overdue"] = True
        try:
            res = _people.list_people(self.conn, actor, **kwargs)
        except TypeError:
            res = _people.list_people(self.conn, actor, q=query, limit=limit)
        return {"ok": True, "total": int(res.get("total") or 0), "items": res.get("items") or []}

    def _tool_add_person_note(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.people import _actor
        from engine import people as _people
        from engine.v7 import inbox_pipeline as _v7_inb

        if self.conn is None:
            return {"ok": False, "error": "当前环境未连接通讯录数据库"}
        pid = int(args.get("person_id") or 0)
        content = _v7_inb.mask_high_risk_pii(str(args.get("content") or "").strip())
        if pid <= 0 or not content:
            return {"ok": False, "error": "需提供有效 person_id 与非空 content"}
        actor = _actor(self.conn, self.user)
        next_at = str(args.get("next_follow_at") or "").strip() or None
        note = _people.add_note(self.conn, actor, pid, {"content": content, "kind": "visit", "next_follow_at": next_at})
        return {"ok": True, "note": note}

    def _tool_v7_add_note(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.v7_common import require_v7_unit
        from engine.v7 import inbox_pipeline as _v7_inb, repo as _v7_repo

        uid = self._v7_ctx_unit_id(args)
        require_v7_unit(self.conn, self.user, uid, write=True)
        content = _v7_inb.mask_high_risk_pii(str(args.get("content") or "").strip())
        if not content:
            return {"ok": False, "error": "速记内容不能为空"}
        note = _v7_repo.add_unit_note(
            self.conn, uid, content, source="copilot", author=str(self.user.get("username") or "")
        )
        self._add_card({"type": "ui_refresh", "unit_id": uid, "note_added": True})
        return {"ok": True, "unit_id": uid, "note": note}

    def _tool_ai_tone_polish_deliverable(self, args: dict[str, Any]) -> dict[str, Any]:
        from api.routes.ai_tone import MaterialRewriteDocxRequest, api_materials_ai_tone_rewrite_docx

        uid = self._v7_ctx_unit_id(args)
        dkey = str(args.get("deliverable_key") or "").strip()
        if not dkey:
            return {"ok": False, "error": "请提供 deliverable_key"}
        doc_type = str(args.get("doc_type") or dkey or "summary").strip()
        if doc_type not in {"plan", "brief", "summary", "supervision", "case_record", "notice", "report"}:
            doc_type = "summary"
        res = api_materials_ai_tone_rewrite_docx(
            MaterialRewriteDocxRequest(unit_id=uid, deliverable_key=dkey, doc_type=doc_type),
            user=self.user,
            conn=self.conn,
        )
        self._add_card({"type": "ui_refresh", "unit_id": uid, "polished_key": dkey})
        return {"ok": True, **res}

    def _tool_propose_confirm_action(self, args: dict[str, Any]) -> dict[str, Any]:
        action_type = str(args.get("action_type") or "").strip()
        summary = str(args.get("summary") or "").strip() or f"确认执行操作：{action_type}"
        payload = args.get("payload") if isinstance(args.get("payload"), dict) else {}
        if action_type not in _CONFIRM_ACTION_TYPES:
            return {"ok": False, "error": f"不支持的确认动作类型：{action_type}"}
        action = _store.create_pending_action(self.session["id"], int(self.user["id"]), action_type, summary, payload)
        self._add_card({
            "type": "confirm",
            "action_id": action["id"],
            "action_type": action_type,
            "summary": summary,
            "payload": payload,
        })
        return {"ok": True, "action_id": action["id"], "status": "pending", "summary": summary}

    def _tool_local_list_dir(self, args: dict[str, Any]) -> dict[str, Any]:
        dest_dir = str(args.get("dest_dir") or "desktop").strip() or "desktop"
        self._add_card({
            "type": "local_fs",
            "card_id": f"lfs_list_{hash((dest_dir, self.session.get('id'))) & 0xffffffff:x}",
            "action": "list_dir",
            "project": self.active_project,
            "activity": self.active_activity,
            "dest_dir": dest_dir,
            "status": "pending",
        })
        return {"ok": True, "action": "list_dir", "dispatched_to_desktop": True, "dest_dir": dest_dir}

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
        projs = _v7_repo.list_projects(self.conn, allowed_projects=allowed_project_keys(self.user))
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
            self.active_project = top["project_name"]
            self.active_activity = top["title"]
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
        from engine.v7 import audit_engine as _v7_audit, inbox_pipeline as _v7_inb, repo as _v7_repo

        uid = self._v7_ctx_unit_id(args)
        require_v7_unit(self.conn, self.user, uid, write=True)
        raw_patch = args.get("facts_patch") if isinstance(args.get("facts_patch"), dict) else {}

        def _mask_val(v: Any) -> Any:
            if isinstance(v, str):
                return _v7_inb.mask_high_risk_pii(v)
            if isinstance(v, list):
                return [_mask_val(x) for x in v]
            if isinstance(v, dict):
                return {mk: _mask_val(mv) for mk, mv in v.items()}
            return v

        patch = {k: _mask_val(v) for k, v in raw_patch.items()}
        note_text = str(args.get("note") or "").strip()
        username = str(self.user.get("username") or "")
        res = _v7_repo.update_unit_facts(self.conn, uid, patch, updated_by=username)
        note_obj = None
        if note_text:
            note_obj = _v7_repo.add_unit_note(self.conn, uid, _v7_inb.mask_high_risk_pii(note_text), source="copilot", author=username)
        aud = _v7_audit.run_unit_audit(self.conn, uid, blobs_root=v7_blobs_root())
        if uid != self.active_unit_id:
            self.active_unit_id = uid
            self.context_dirty = True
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
        require_v7_unit(self.conn, self.user, uid, write=True)
        pack_kind = str(args.get("pack_kind") or "").strip().lower()
        forced: set[str] = set()
        broot = v7_blobs_root()
        username = str(self.user.get("username") or "")
        habit = self._user_habit_suffix()
        llm_fn = _v7_packs.default_llm_writer
        if habit:
            base_fn = _v7_packs.default_llm_writer
            llm_fn = lambda task, data, context_block="", de_ai=True: base_fn(task, data, context_block=f"{context_block}\n{habit}".strip(), de_ai=de_ai)

        if pack_kind == "pre_pack":
            res = _v7_packs.generate_pre_pack(self.conn, uid, force_overwrite_keys=forced, llm_fn=llm_fn, blobs_root=broot, uploaded_by=username)
        elif pack_kind == "post_pack":
            res = _v7_packs.generate_post_pack(self.conn, uid, force_overwrite_keys=forced, llm_fn=llm_fn, blobs_root=broot, uploaded_by=username)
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
    """在用户点击「确认执行」后，按现有 RBAC 执行 v7 动作。"""
    del client_ip
    atype = str(action.get("action_type") or "")
    payload = action.get("payload") if isinstance(action.get("payload"), dict) else {}

    if atype == "submit_review":
        from api.routes.v7_schemas import WorkflowBody
        from api.routes.v7_units import api_v7_workflow_transition

        uid = str(payload.get("unit_id") or "").strip()
        if not uid:
            raise ApiError(400, "VALIDATION", "缺少 unit_id")
        return api_v7_workflow_transition(
            uid,
            WorkflowBody(action="submit", comment=str(payload.get("comment") or "")),
            user=user,
            conn=conn,
        )

    if atype == "v7_create_unit":
        from api.routes.v7_schemas import CreateUnitBody
        from api.routes.v7_units import api_v7_create_unit

        pid = str(payload.get("project_id") or "").strip()
        title = str(payload.get("title") or "").strip()
        if not pid or not title:
            raise ApiError(400, "VALIDATION", "缺少 project_id 或 title")
        ukind = str(payload.get("unit_kind") or "activity").strip()
        if ukind not in ("activity", "group", "group_session", "case"):
            ukind = "activity"
        init_facts = {"occurred_date": str(payload["occurred_date"])} if payload.get("occurred_date") else None
        return api_v7_create_unit(
            pid,
            CreateUnitBody(title=title, unit_kind=ukind, initial_facts=init_facts),
            user=user,
            conn=conn,
        )

    if atype == "delete_asset":
        from api.routes.v7_units import api_v7_unbind_unit_asset

        uid = str(payload.get("unit_id") or "").strip()
        aid = str(payload.get("asset_id") or "").strip()
        if not uid or not aid:
            raise ApiError(400, "VALIDATION", "缺少 unit_id 或 asset_id")
        return api_v7_unbind_unit_asset(uid, aid, user=user, conn=conn)

    raise ApiError(400, "VALIDATION", f"未知确认动作类型：{atype}")
