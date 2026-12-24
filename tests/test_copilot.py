"""Copilot M1 单元测试：模糊定位、增量指令、自动备份与撤销、SSE 对话流、确认门禁与权限隔离。"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException

from api.routes import copilot as cp_routes
from api.shared import agent_ops
from engine import llm as eng_llm
from engine import llm_prompts as eng_prompts
from engine import projects as eng_projects
from engine.copilot import agent as cp_agent
from engine.copilot import resolver as cp_resolver
from engine.copilot import store as cp_store


class _FakeReq:
    def __init__(self, host: str = "127.0.0.1"):
        self.client = type("C", (), {"host": host})()


async def _read_sse(streaming_resp) -> str:
    chunks: list[str] = []
    async for chunk in streaming_resp.body_iterator:
        if isinstance(chunk, bytes):
            chunks.append(chunk.decode("utf-8"))
        else:
            chunks.append(str(chunk))
    return "".join(chunks)


def _setup_workspace(tmp_path: Path, monkeypatch) -> dict[str, Path]:
    projects_root = tmp_path / "projects"
    tpl_root = tmp_path / "templates"
    tpl_root.mkdir(parents=True)

    # 项目 A：惠民项目
    pa = projects_root / "惠民社区保障资金项目"
    a1 = pa / "活动" / "08-端午节手工制作活动-第一期"
    a2 = pa / "活动" / "11-共治行动-第一期"
    a1.mkdir(parents=True)
    a2.mkdir(parents=True)
    (pa / "project.yaml").write_text(
        yaml.safe_dump({"project": {"name": "惠民社区保障资金项目", "short": "惠民"}, "suite": "益嘉仁"}, allow_unicode=True),
        encoding="utf-8",
    )
    (a1 / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026005-C-0520001", "活动名称": "端午节手工制作活动", "status": "created"}, allow_unicode=True),
        encoding="utf-8",
    )
    (a2 / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026005-C-0601001", "活动名称": "共治行动第一期", "status": "created"}, allow_unicode=True),
        encoding="utf-8",
    )

    # 项目 B：分水项目（含相近活动名，用于测试歧义消歧与权限隔离）
    pb = projects_root / "分水社区服务项目"
    b1 = pb / "活动" / "03-端午节手工体验-第二期"
    b1.mkdir(parents=True)
    (pb / "project.yaml").write_text(
        yaml.safe_dump({"project": {"name": "分水社区服务项目", "short": "分水"}, "suite": "益嘉仁"}, allow_unicode=True),
        encoding="utf-8",
    )
    (b1 / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026006-C-0521001", "活动名称": "端午节手工体验", "status": "created"}, allow_unicode=True),
        encoding="utf-8",
    )

    # 简单测试模板（计划书.docx）
    from docx import Document
    doc = Document()
    doc.add_paragraph("标题：{{活动名称}}")
    doc.add_paragraph("背景：{{活动背景内容}}")
    doc.add_paragraph("目的：{{活动目的内容}}")
    doc.add_paragraph("目标：{{活动目标内容}}")
    doc.save(str(tpl_root / "计划书.docx"))

    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", projects_root)
    monkeypatch.setattr(agent_ops, "_sw_template", lambda name, suite=None: tpl_root / "计划书.docx")
    return {"projects_root": projects_root, "a1": a1, "a2": a2, "b1": b1, "tpl_root": tpl_root}


@pytest.fixture()
def cp_users():
    return {
        "editor_a": {
            "id": 101, "username": "editor_a", "real_name": "张社工", "role": "editor",
            "projects": {"惠民社区保障资金项目": "write"},
        },
        "editor_both": {
            "id": 102, "username": "editor_both", "real_name": "李社工", "role": "editor",
            "projects": {"惠民社区保障资金项目": "write", "分水社区服务项目": "write"},
        },
        "viewer_a": {
            "id": 103, "username": "viewer_a", "real_name": "王查看", "role": "viewer",
            "projects": {"惠民社区保障资金项目": "readonly"},
        },
        "admin": {
            "id": 1, "username": "admin", "real_name": "陈督导", "role": "admin",
            "projects": {"惠民社区保障资金项目": "write", "分水社区服务项目": "write"},
        },
    }


@pytest.fixture(autouse=True)
def _clean_mem_store(monkeypatch):
    from api import state as api_state
    monkeypatch.setattr(api_state, "PG_DSN", "sqlite:///:memory:")
    cp_store.reset_memory_store()
    yield
    cp_store.reset_memory_store()


def test_resolver_unique_ambiguous_not_found_and_rbac(tmp_path: Path, monkeypatch, cp_users):
    _setup_workspace(tmp_path, monkeypatch)

    # 单项目权限用户：唯一命中端午手工
    r_unique = cp_resolver.resolve_activity("端午手工", cp_users["editor_a"])
    assert r_unique["status"] == "unique"
    assert r_unique["best"]["project"] == "惠民社区保障资金项目"
    assert r_unique["best"]["dirname"] == "08-端午节手工制作活动-第一期"

    # 双项目权限用户：跨项目出现两个相近「端午节手工」→ ambiguous
    r_amb = cp_resolver.resolve_activity("端午手工", cp_users["editor_both"])
    assert r_amb["status"] == "ambiguous"
    assert len(r_amb["candidates"]) == 2

    # 给出 project_hint 后消歧为唯一
    r_hint = cp_resolver.resolve_activity("端午手工", cp_users["editor_both"], project_hint="分水")
    assert r_hint["status"] == "unique"
    assert r_hint["best"]["project"] == "分水社区服务项目"

    # 不存在关键词
    r_none = cp_resolver.resolve_activity("火星登月计划", cp_users["editor_both"])
    assert r_none["status"] == "not_found"
    assert r_none["best"] is None

    # 任务映射
    assert cp_resolver.resolve_task("帮我写份活动方案") == "plan"
    assert cp_resolver.resolve_task("出新闻稿简报") == "brief"
    assert cp_resolver.resolve_task("活动总结报告") == "summary"


def test_extra_instructions_in_prompt_and_auto_backup_undo(tmp_path: Path, monkeypatch, cp_users):
    ws = _setup_workspace(tmp_path, monkeypatch)

    # build_prompt 包含本次用户补充要求
    prompt = eng_prompts.build_prompt(
        "plan",
        {"项目名称": "惠民社区保障资金项目", "活动名称": "端午节手工制作活动"},
        "务实",
        extra_instructions="预算控制在1200元以内，主要面向独居老人",
    )
    assert "【本次用户补充要求】" in prompt
    assert "预算控制在1200元以内" in prompt

    captured = {}

    def _fake_write(task, facts, *, style="", context_block="", extra_instructions="", **kw):
        captured["extra_instructions"] = extra_instructions
        return {
            "活动背景内容": f"背景-{extra_instructions or 'v1'}",
            "活动目的内容": "增强邻里联系",
            "活动目标内容": "覆盖30位独居老人",
            "_check": {"ok": True, "score": 100, "issues": []},
        }

    monkeypatch.setattr(eng_llm, "write", _fake_write)

    # 首次生成（无旧版）
    res1 = agent_ops._sw_run_impl(
        {
            "project": "惠民社区保障资金项目",
            "activity": "08-端午节手工制作活动-第一期",
            "task": "plan",
            "extra_instructions": "第一版说明",
            "auto_backup": True,
        },
        None,
        None,
        cp_users["editor_a"],
    )
    assert res1["ok"] is True
    assert captured["extra_instructions"] == "第一版说明"
    assert not res1.get("backup_path")
    out_file = ws["a1"] / Path(res1["path"]).name
    first_bytes = out_file.read_bytes()

    # 第二次覆盖生成（auto_backup=true → 备份旧版到 .trash/）
    res2 = agent_ops._sw_run_impl(
        {
            "project": "惠民社区保障资金项目",
            "activity": "08-端午节手工制作活动-第一期",
            "task": "plan",
            "extra_instructions": "预算改成800元",
            "auto_backup": True,
        },
        None,
        None,
        cp_users["editor_a"],
    )
    assert res2["ok"] is True
    assert res2.get("backup_path", "").startswith(".trash/")
    second_bytes = out_file.read_bytes()
    assert second_bytes != first_bytes

    # viewer 调 undo 被拒 403
    resp_403 = cp_routes.api_copilot_undo(
        cp_routes.UndoBody(
            project="惠民社区保障资金项目",
            activity="08-端午节手工制作活动-第一期",
            backup_path=res2["backup_path"],
            target_path=res2["path"],
        ),
        _FakeReq(),
        user=cp_users["viewer_a"],
        conn=None,
    )
    assert resp_403.status_code == 403

    # editor 调 undo 成功恢复第一版
    undo_res = cp_routes.api_copilot_undo(
        cp_routes.UndoBody(
            project="惠民社区保障资金项目",
            activity="08-端午节手工制作活动-第一期",
            backup_path=res2["backup_path"],
            target_path=res2["path"],
        ),
        _FakeReq(),
        user=cp_users["editor_a"],
        conn=None,
    )
    assert undo_res["ok"] is True
    assert out_file.read_bytes() == first_bytes


def test_chat_json_and_sse_and_context_carryover(tmp_path: Path, monkeypatch, cp_users):
    _setup_workspace(tmp_path, monkeypatch)

    monkeypatch.setattr(eng_llm, "write", lambda task, facts, **kw: {
        "活动背景内容": f"针对：{kw.get('extra_instructions', '')}",
        "活动目的内容": "促进社区参与",
        "活动目标内容": "完成一场手工活动",
        "_check": {"ok": True, "score": 95, "issues": []},
    })

    calls_round = {"n": 0}

    def _fake_chat(messages, *, tools=None, cfg=None):
        calls_round["n"] += 1
        if calls_round["n"] == 1:
            return {
                "content": "",
                "tool_calls": [{
                    "id": "tc1",
                    "type": "function",
                    "function": {
                        "name": "resolve_activity",
                        "arguments": json.dumps({"query": "端午手工"}, ensure_ascii=False),
                    },
                }],
            }
        if calls_round["n"] == 2:
            return {
                "content": "",
                "tool_calls": [{
                    "id": "tc2",
                    "type": "function",
                    "function": {
                        "name": "generate_material",
                        "arguments": json.dumps({
                            "project": "惠民社区保障资金项目",
                            "activity": "08-端午节手工制作活动-第一期",
                            "task": "plan",
                            "extra_instructions": "预算1200元，面向独居老人",
                        }, ensure_ascii=False),
                    },
                }],
            }
        return {"content": "已经帮你生成了端午手工活动的计划书初稿，点击下方即可预览或打开编辑。", "tool_calls": []}

    monkeypatch.setattr(cp_agent, "call_chat_completions", _fake_chat)

    # 1) 非流式模式
    data = cp_routes.api_copilot_chat(
        cp_routes.ChatBody(
            message="帮我生成端午手工活动的计划书，预算1200元，给独居老人办的",
            stream=False,
        ),
        _FakeReq(),
        user=cp_users["editor_a"],
        conn=None,
    )
    assert data["session_id"].startswith("cp_")
    assert data["active_project"] == "惠民社区保障资金项目"
    assert data["active_activity"] == "08-端午节手工制作活动-第一期"
    arts = [c for c in data["cards"] if c["type"] == "artifact"]
    assert len(arts) == 1
    assert arts[0]["client_action"]["type"] == "open_file"
    assert "/download?path=" in arts[0]["download_url"]

    # 2) SSE 流式模式
    calls_round["n"] = 0
    sse_resp = cp_routes.api_copilot_chat(
        cp_routes.ChatBody(
            message="再帮我出一版端午手工计划书",
            session_id=data["session_id"],
            stream=True,
        ),
        _FakeReq(),
        user=cp_users["editor_a"],
        conn=None,
    )
    assert "text/event-stream" in sse_resp.media_type
    body = asyncio.run(_read_sse(sse_resp))
    assert "event: session" in body
    assert "event: tool_start" in body
    assert "event: card" in body
    assert "event: done" in body

    # 3) 会话消息已持久化且上下文已保留
    sess_detail = cp_routes.api_copilot_get_session(data["session_id"], user=cp_users["editor_a"])
    assert sess_detail["active_project"] == "惠民社区保障资金项目"
    assert len(sess_detail["messages"]) == 4


def test_confirm_action_lifecycle_and_user_isolation(tmp_path: Path, monkeypatch, cp_users):
    _setup_workspace(tmp_path, monkeypatch)

    sess = cp_store.create_session(cp_users["editor_a"]["id"], title="测试提审")
    action = cp_store.create_pending_action(
        sess["id"],
        cp_users["editor_a"]["id"],
        "submit_review",
        "提交「08-端午节手工制作活动-第一期」给督导审阅",
        {"project": "惠民社区保障资金项目", "activity": "08-端午节手工制作活动-第一期", "comment": "请督导审阅"},
    )

    # 另一个普通用户访问他人会话和确认动作 → 403
    with pytest.raises(HTTPException) as ei1:
        cp_routes.api_copilot_get_session(sess["id"], user=cp_users["editor_both"])
    assert ei1.value.status_code == 403

    with pytest.raises(HTTPException) as ei2:
        cp_routes.api_copilot_confirm_action(
            action["id"],
            cp_routes.ConfirmBody(decision="confirm"),
            _FakeReq(),
            user=cp_users["editor_both"],
            conn=None,
        )
    assert ei2.value.status_code == 403

    # 本人确认执行成功
    ok_res = cp_routes.api_copilot_confirm_action(
        action["id"],
        cp_routes.ConfirmBody(decision="confirm"),
        _FakeReq(),
        user=cp_users["editor_a"],
        conn=None,
    )
    assert ok_res["status"] == "executed"
    assert ok_res["result"]["workflow"]["stage"] == "submitted"

    # 重复确认 → 409
    with pytest.raises(HTTPException) as ei3:
        cp_routes.api_copilot_confirm_action(
            action["id"],
            cp_routes.ConfirmBody(decision="confirm"),
            _FakeReq(),
            user=cp_users["editor_a"],
            conn=None,
        )
    assert ei3.value.status_code == 409

    # 取消分支
    action2 = cp_store.create_pending_action(
        sess["id"],
        cp_users["editor_a"]["id"],
        "submit_review",
        "测试取消",
        {"project": "惠民社区保障资金项目", "activity": "11-共治行动-第一期"},
    )
    cancel_res = cp_routes.api_copilot_confirm_action(
        action2["id"],
        cp_routes.ConfirmBody(decision="cancel"),
        _FakeReq(),
        user=cp_users["editor_a"],
        conn=None,
    )
    assert cancel_res["status"] == "cancelled"

    # suggestions 返回不超过 3 条真实建议
    sug_res = cp_routes.api_copilot_suggestions(user=cp_users["editor_a"])
    items = sug_res["items"]
    assert 1 <= len(items) <= 3


def test_activity_upload_overwrite_with_auto_backup(tmp_path: Path, monkeypatch, cp_users):
    import io
    from starlette.datastructures import UploadFile as StarletteUploadFile
    from api.routes import assets as asset_routes

    ws = _setup_workspace(tmp_path, monkeypatch)
    monkeypatch.setattr(asset_routes._audit_mod, "audit", lambda *a, **k: None)

    def _make_upload(name: str, data: bytes) -> StarletteUploadFile:
        return StarletteUploadFile(filename=name, file=io.BytesIO(data))

    # 1) 首次上传成功
    r1 = asset_routes.api_activity_upload(
        "惠民社区保障资金项目",
        "08-端午节手工制作活动-第一期",
        file=_make_upload("01-活动计划书.docx", b"version-1"),
        sub="",
        create_sub=False,
        overwrite=False,
        user=cp_users["editor_a"],
        conn=None,
    )
    assert r1["path"] == "01-活动计划书.docx"
    assert "backup_path" not in r1
    target = ws["a1"] / "01-活动计划书.docx"
    assert target.read_bytes() == b"version-1"

    # 2) 未传 overwrite → 409
    with pytest.raises(HTTPException) as ei:
        asset_routes.api_activity_upload(
            "惠民社区保障资金项目",
            "08-端午节手工制作活动-第一期",
            file=_make_upload("01-活动计划书.docx", b"version-2"),
            sub="",
            create_sub=False,
            overwrite=False,
            user=cp_users["editor_a"],
            conn=None,
        )
    assert ei.value.status_code == 409
    assert target.read_bytes() == b"version-1"

    # 3) overwrite=True → 覆盖并自动备份旧版至 .trash/
    r2 = asset_routes.api_activity_upload(
        "惠民社区保障资金项目",
        "08-端午节手工制作活动-第一期",
        file=_make_upload("01-活动计划书.docx", b"version-2"),
        sub="",
        create_sub=False,
        overwrite=True,
        user=cp_users["editor_a"],
        conn=None,
    )
    assert r2["backup_path"].startswith(".trash/")
    assert target.read_bytes() == b"version-2"

    # 4) 可通过 /api/copilot/undo 恢复第一版
    undo_res = cp_routes.api_copilot_undo(
        cp_routes.UndoBody(
            project="惠民社区保障资金项目",
            activity="08-端午节手工制作活动-第一期",
            backup_path=r2["backup_path"],
            target_path=r2["path"],
        ),
        _FakeReq(),
        user=cp_users["editor_a"],
        conn=None,
    )
    assert undo_res["ok"] is True
    assert target.read_bytes() == b"version-1"
