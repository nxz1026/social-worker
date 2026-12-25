"""Copilot 桌面端受控本地磁盘协作工具测试。"""
from __future__ import annotations

from pathlib import Path

from api.shared import domain as _domain
from engine.copilot import agent as cp_agent
from engine.copilot import skills as cp_skills
from engine.copilot.tools import CopilotToolbox


def test_local_fs_tools_only_exposed_when_capability_present(monkeypatch):
    seen_tools: list[list[str]] = []

    def fake_chat(messages, tools=None):
        seen_tools.append([t["function"]["name"] for t in (tools or [])])
        return {"content": "好的", "tool_calls": []}

    user = {"id": 1, "username": "u", "role": "editor", "projects": {}}
    sess = {"id": "s1", "active_project": "", "active_activity": ""}

    # Web 浏览器（无 local_fs）
    cp_agent.run_copilot_turn("看看我桌面有什么", user=user, conn=None, session=sess, chat_fn=fake_chat)
    assert "local_save_workbench_file" not in seen_tools[0]
    assert "local_list_dir" not in seen_tools[0]

    # Windows 桌面端（带 local_fs）
    cp_agent.run_copilot_turn(
        "把计划书拉到我本机",
        user=user,
        conn=None,
        session=sess,
        chat_fn=fake_chat,
        client_capabilities=["local_fs"],
    )
    assert "local_save_workbench_file" in seen_tools[1]
    assert "local_list_dir" in seen_tools[1]
    assert "local_upload_to_activity" in seen_tools[1]

    prompt_desktop = cp_skills.build_copilot_system_prompt(user, sess, "拉到本机", client_capabilities=["local_fs"])
    assert "local_save_workbench_file" in prompt_desktop
    prompt_web = cp_skills.build_copilot_system_prompt(user, sess, "拉到本机")
    assert "local_save_workbench_file" not in prompt_web


def test_local_save_list_upload_cards(tmp_path: Path, monkeypatch):
    act_dir = tmp_path / "demo_act"
    act_dir.mkdir(parents=True)
    (act_dir / "01-活动计划书.docx").write_bytes(b"docx-content")
    (act_dir / "_internal.md").write_text("hidden", encoding="utf-8")

    monkeypatch.setattr(
        _domain,
        "activity_meta_or_404",
        lambda project, activity, user, write=False: (act_dir, {"name": activity}),
    )

    emitted: list[dict] = []
    tb = CopilotToolbox(
        user={"id": 1, "username": "u", "role": "editor", "projects": {"示范项目": "write"}},
        conn=None,
        session={"id": "s2", "active_project": "", "active_activity": ""},
        emit_card=lambda c: emitted.append(c),
    )

    # 1. 保存计划书到本地
    r1 = tb.execute("local_save_workbench_file", {
        "project": "示范项目",
        "activity": "23-示范活动",
        "filename_hint": "计划书",
        "dest_dir": r"D:\Work\23-示范活动",
    })
    assert r1["ok"] is True
    assert r1["filename"] == "01-活动计划书.docx"
    assert emitted[-1]["type"] == "local_fs"
    assert emitted[-1]["action"] == "save_file"
    assert "/download?path=" in emitted[-1]["download_url"]
    assert emitted[-1]["dest_dir"] == r"D:\Work\23-示范活动"

    # 2. 查不存在的隐藏文件不会被选中
    r_miss = tb.execute("local_save_workbench_file", {
        "project": "示范项目",
        "activity": "23-示范活动",
        "filename_hint": "internal",
    })
    assert r_miss["ok"] is False

    # 3. 列本地目录卡片
    r2 = tb.execute("local_list_dir", {"dest_dir": "desktop"})
    assert r2["ok"] is True
    assert emitted[-1]["action"] == "list_dir"

    # 4. 上传本地文件卡片
    r3 = tb.execute("local_upload_to_activity", {
        "project": "示范项目",
        "activity": "23-示范活动",
        "local_path": r"D:\Work\23-示范活动\签到表.jpg",
    })
    assert r3["ok"] is True
    assert emitted[-1]["action"] == "upload_file"
