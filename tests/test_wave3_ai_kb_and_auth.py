"""Wave 3 AI 与机构资料中心闭环测试：统一 PG kb_documents、范例沉淀、Copilot v7 工具对齐与 PII 自动脱敏、自助改密校验。"""
from __future__ import annotations

import io
import sqlite3
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException

from api import auth as auth_mod
from api.routes import kb as kb_routes
from engine.copilot import agent as copilot_agent
from engine.copilot import tools as copilot_tools
from engine.v7 import blob_store, db as v7_db, repo


def _make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    return conn


def test_copilot_skills_yaml_has_no_dead_v6_tools():
    cfg_path = Path("config/copilot_skills.yaml")
    text = cfg_path.read_text(encoding="utf-8")
    dead_names = (
        "resolve_activity",
        "generate_material",
        "check_activity_gaps",
        "add_field_note",
        "create_activity",
        "delete_file",
        "local_save_workbench_file",
        "local_upload_to_activity",
        "/ai-tone",
    )
    for bad in dead_names:
        assert bad not in text, f"copilot_skills.yaml 不应再引用已退役名称: {bad}"
    parsed = yaml.safe_load(text)
    assert isinstance(parsed.get("skills"), list) and len(parsed["skills"]) >= 3


def test_copilot_tool_schemas_include_wave3_tools():
    names = {t["function"]["name"] for t in copilot_tools.TOOL_SCHEMAS}
    for expected in ("query_people", "add_person_note", "v7_add_note", "ai_tone_polish_deliverable", "propose_confirm_action"):
        assert expected in names
    assert "v7_create_unit" in copilot_tools._CONFIRM_ACTION_TYPES


def test_copilot_pii_auto_masks_instead_of_hard_blocking(monkeypatch):
    captured_msgs: list[str] = []

    def fake_chat(messages, tools=None):
        captured_msgs.extend(m.get("content", "") for m in messages if m.get("role") == "user")
        return {"role": "assistant", "content": "已记录该现场速记。"}

    conn = _make_conn()
    user = {"id": 1, "username": "u1", "role": "editor", "projects": {}}
    sess = {"id": "cps_test", "active_project": "", "active_activity": "", "context": {}}
    res = copilot_agent.run_copilot_turn(
        "居民反馈很好，测试身份证 510104199001011234 需要记一下",
        user=user,
        conn=conn,
        session=sess,
        history=[],
        chat_fn=fake_chat,
    )
    assert not res.get("blocked")
    assert "510104199001011234" not in " ".join(captured_msgs)
    assert "已自动隐藏证件/卡号" in res["reply"]
    conn.close()


def test_kb_documents_insert_list_search_doc_from_deliverable_and_delete(tmp_path: Path, monkeypatch):
    from api import state as api_state
    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setattr(kb_routes, "ROOT", tmp_path)
    monkeypatch.setattr(kb_routes, "audit", lambda *a, **k: None)

    conn = _make_conn()
    user = {"id": 1, "username": "worker1", "role": "editor", "auth_type": "session", "projects": {"P_KB": "write"}}

    rec = kb_routes._insert_kb_doc(
        conn,
        title="社区应急响应操作规范",
        category="操作规范",
        source_kind="shared",
        filename="sop.md",
        content_text="社区遇到暴雨积水需 15 分钟内启动应急响应预案并联系网格员。",
        uploaded_by="worker1",
    )
    token = rec["id"]
    assert token.startswith("kbd_")

    docs = kb_routes.kb_docs(category="操作规范", source_kind="shared", q="暴雨", limit=50, offset=0, user=user, conn=conn)
    assert docs["total"] == 1
    assert docs["items"][0]["token"] == token

    detail = kb_routes.kb_doc(token, user=user, conn=conn)
    assert "网格员" in detail["body"]

    hits = kb_routes.kb_search(q="暴雨", limit=5, user=user, conn=conn)
    assert hits["backend"] == "pg_index"
    assert hits["items"][0]["token"] == token

    # from-deliverable exemplar archiving
    p = repo.create_project(conn, slug="P_KB", name="知识库范例项目", short_name="PKB")
    u = repo.create_unit(conn, project_id=p["id"], title="防汛演练", seq_no=1)
    ast = blob_store.put_blob(
        conn,
        "演练共组织 45 位居民参与疏散。".encode("utf-8"),
        orig_filename="07-简报.md",
        project_id=p["id"],
        unit_id=u["id"],
        blobs_root=tmp_path / "blobs",
    )
    repo.upsert_deliverable(conn, project_id=p["id"], unit_id=u["id"], deliverable_key="brief", current_asset_id=ast["id"])
    ex = kb_routes.kb_from_deliverable(
        kb_routes.FromDeliverableBody(unit_id=u["id"], deliverable_key="brief"),
        user=user,
        conn=conn,
    )
    assert ex["source_kind"] == "exemplar"
    assert "防汛演练" in ex["title"]

    # delete
    kb_routes.kb_delete_doc(token, user=user, conn=conn)
    with pytest.raises(HTTPException) as ei:
        kb_routes.kb_doc(token, user=user, conn=conn)
    assert ei.value.status_code == 404
    conn.close()


def test_me_change_password_validation():
    class _Req:
        headers = {"x-token": "tok_cur"}
        client = None

    user = {"id": 1, "username": "u", "role": "editor", "auth_type": "session"}
    with pytest.raises(HTTPException) as ei:
        auth_mod.api_me_change_password({"old_password": "abc", "new_password": "123"}, _Req(), conn=None, user=user)
    assert ei.value.status_code == 400
    with pytest.raises(HTTPException) as ei2:
        auth_mod.api_me_change_password({"old_password": "abc", "new_password": "a" * 73}, _Req(), conn=None, user=user)
    assert ei2.value.status_code == 400
