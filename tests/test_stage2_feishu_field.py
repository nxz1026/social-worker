"""Stage 2 飞书现场轻入口单元测试：现场速记、Prompt 注入、绑定、卡片、防抖传图、语音转文字与路由。"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
import yaml
from fastapi import HTTPException

from api import app as app_mod
from api.routes import feishu_field as feishu_routes
from api.shared import feishu_field as ff
from engine import activity as eng_activity
from engine import field_notes
from engine import llm_prompts
from engine import projects as eng_projects


def _make_demo_activity(tmp_path: Path) -> tuple[Path, Path]:
    pdir = tmp_path / "惠民演示"
    adir = pdir / "活动" / "01-社区剪纸"
    adir.mkdir(parents=True)
    (pdir / "project.yaml").write_text(
        yaml.safe_dump({
            "project": {"name": "惠民演示", "short": "惠民演示"},
            "staff": {"leader": {"name": "聂聃"}},
        }, allow_unicode=True),
        encoding="utf-8",
    )
    (adir / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026006-C-1214001", "活动时间": "2026-12-14"}, allow_unicode=True),
        encoding="utf-8",
    )
    return pdir, adir


def test_field_notes_store_and_prompt_injection(tmp_path: Path, monkeypatch):
    _, adir = _make_demo_activity(tmp_path)
    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", tmp_path)

    n1 = field_notes.append_field_note(adir, "今天实到 32 位老人，张阿姨说剪纸很解压", author="聂聃", source="feishu_voice")
    n2 = field_notes.append_field_note(adir, "共发放剪纸工具包 30 份", author="聂聃", source="feishu_text")
    assert n1["id"] != n2["id"]

    items = field_notes.read_field_notes(adir)
    assert len(items) == 2

    data = eng_activity.build_data("惠民演示", "01-社区剪纸")
    assert "32 位老人" in data["现场速记"]
    assert "语音速记" in data["现场速记"]

    prompt = llm_prompts.build_prompt("brief", data, style="务实")
    assert "一线现场速记" in prompt
    assert "张阿姨说剪纸很解压" in prompt


def test_feishu_field_full_flow_text_voice_image_and_card(tmp_path: Path, monkeypatch):
    _, adir = _make_demo_activity(tmp_path)
    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setenv("SOCIALWORK_TASKS_DB", ":memory:")

    sent_cards: list[tuple[str, dict]] = []
    patched_cards: list[tuple[str, dict]] = []

    monkeypatch.setattr(ff._feishu, "send_card", lambda oid, card, **kw: sent_cards.append((oid, card)) or "om_card_1")
    monkeypatch.setattr(ff._feishu, "patch_card", lambda mid, card, **kw: patched_cards.append((mid, card)) or True)
    monkeypatch.setattr(ff._feishu, "send_message", lambda oid, mt, c, **kw: "om_msg_1")
    monkeypatch.setattr(ff._feishu, "download_message_resource", lambda mid, fk, rt="image", **kw: b"fake-jpeg-" + fk.encode())
    monkeypatch.setattr(ff._feishu, "speech_to_text", lambda b, **kw: "现场来了二十八位居民，反响非常好")

    # 清理内存态
    ff._MEM_BINDINGS.clear()
    ff._MEM_SESSIONS.clear()
    ff._SEEN_EVENTS.clear()

    # 1. 未绑定用户发消息 → 收到绑定卡片，token 仅可消费一次
    ev_unbound = {
        "header": {"event_id": "ev_01", "tenant_key": "t1"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_test_1"}},
            "message": {"message_id": "om_1", "message_type": "text", "content": json.dumps({"text": "/现场"})},
        },
    }
    r0 = ff.handle_message_event(ev_unbound, conn=None, debounce_seconds=0)
    assert r0["action"] == "prompt_bind"
    assert len(sent_cards) == 1
    bind_url = sent_cards[0][1]["elements"][1]["actions"][0]["url"]
    tok = bind_url.split("feishu_bind=")[1]
    consumed = ff.consume_bind_token(tok)
    assert consumed is not None and consumed["open_id"] == "ou_test_1"
    assert ff.consume_bind_token(tok) is None  # 一次性消费

    # 2. 完成绑定（写入内存模拟用户）
    ff._MEM_BINDINGS["ou_test_1"] = {
        "open_id": "ou_test_1",
        "user_id": 7,
        "user": {"id": 7, "username": "nie", "real_name": "聂聃", "role": "admin", "projects": {"惠民演示": "write"}},
    }

    # 3. 发 /现场 → 收到活动选择卡片
    ev_picker = {
        "header": {"event_id": "ev_02"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_test_1"}},
            "message": {"message_id": "om_2", "message_type": "text", "content": json.dumps({"text": "/现场"})},
        },
    }
    r1 = ff.handle_message_event(ev_picker, conn=None, debounce_seconds=0)
    assert r1["action"] == "send_picker"
    assert r1["count"] == 1

    # 4. 重复 event_id 直接去重忽略
    assert ff.handle_message_event(ev_picker, conn=None, debounce_seconds=0)["ignored"] == "duplicate_event"

    # 5. 点击卡片选择活动 → 锁定 4 小时会话
    card_res = ff.handle_card_action(
        {
            "open_id": "ou_test_1",
            "open_message_id": "om_card_1",
            "action": {"value": {"action": "select_activity", "project": "惠民演示", "activity": "01-社区剪纸"}},
        },
        conn=None,
    )
    assert "现场采集中" in card_res["header"]["title"]["content"]

    # 6. 发文字速记
    r_txt = ff.handle_message_event(
        {
            "header": {"event_id": "ev_03"},
            "event": {
                "sender": {"sender_id": {"open_id": "ou_test_1"}},
                "message": {"message_id": "om_3", "message_type": "text", "content": json.dumps({"text": "签到表已签满"})},
            },
        },
        conn=None,
        debounce_seconds=0,
    )
    assert r_txt["action"] == "note_added"

    # 7. 发语音 → 调飞书 speech_to_text 转文字写入 field_notes
    r_voice = ff.handle_message_event(
        {
            "header": {"event_id": "ev_04"},
            "event": {
                "sender": {"sender_id": {"open_id": "ou_test_1"}},
                "message": {"message_id": "om_4", "message_type": "audio", "content": json.dumps({"file_key": "fk_audio_1"})},
            },
        },
        conn=None,
        debounce_seconds=0,
    )
    assert r_voice["action"] == "voice_note_added"
    assert "二十八位居民" in r_voice["text"]

    # 8. 发图片 → 落盘至 11-活动照片资料；同图重发去重跳过；切物资模式落入 10-物资照片资料
    ev_img = {
        "header": {"event_id": "ev_05"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_test_1"}},
            "message": {"message_id": "om_5", "message_type": "image", "content": json.dumps({"image_key": "img_1"})},
        },
    }
    r_img1 = ff.handle_message_event(ev_img, conn=None, debounce_seconds=0)
    assert r_img1["action"] == "photo_ingested"
    assert r_img1["info"].startswith("11-活动照片资料/feishu_")

    ev_img_dup = dict(ev_img, header={"event_id": "ev_06"})
    r_img_dup = ff.handle_message_event(ev_img_dup, conn=None, debounce_seconds=0)
    assert r_img_dup["action"] == "photo_duplicate"

    # 切换物资模式
    ff.handle_card_action({"open_id": "ou_test_1", "action": {"value": {"action": "toggle_mode"}}}, conn=None)
    r_mat = ff.handle_message_event(
        {
            "header": {"event_id": "ev_07"},
            "event": {
                "sender": {"sender_id": {"open_id": "ou_test_1"}},
                "message": {"message_id": "om_7", "message_type": "image", "content": json.dumps({"image_key": "img_2"})},
            },
        },
        conn=None,
        debounce_seconds=0,
    )
    assert r_mat["action"] == "photo_ingested"
    assert r_mat["info"].startswith("10-物资照片资料/feishu_")

    # 9. 点击一键生成简报 → 提交异步任务并回推完成卡片
    from api.shared import agent_ops
    monkeypatch.setattr(
        agent_ops,
        "_sw_run_impl",
        lambda body, **kw: {"ok": True, "path": "活动/01-社区剪纸/简报.docx", "images": 2, "self_check": {"score": 98}, "preview": "社区剪纸活动顺利开展"},
    )
    gen_card = ff.handle_card_action(
        {"open_id": "ou_test_1", "action": {"value": {"action": "generate_brief"}}},
        conn=None,
    )
    assert "task_id=" in gen_card["elements"][0]["content"]
    # 等待后台线程推送完成卡片
    for _ in range(30):
        if any(c["header"]["title"]["content"] == "简报草稿已就绪" for _, c in sent_cards):
            break
        time.sleep(0.05)
    assert any(c["header"]["title"]["content"] == "简报草稿已就绪" for _, c in sent_cards)


def test_feishu_http_routes_challenge_and_field_notes(tmp_path: Path, monkeypatch):
    _, adir = _make_demo_activity(tmp_path)
    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setenv("FEISHU_VERIFICATION_TOKEN", "sec_tok_123")
    monkeypatch.setattr(app_mod, "audit", lambda *a, **k: None)

    fake_user = {
        "id": 1, "username": "admin", "real_name": "聂聃",
        "role": "admin", "projects": {"惠民演示": "write"}, "auth_type": "session",
    }

    class _FakeReq:
        client = type("C", (), {"host": "127.0.0.1"})()

    # 1. 错误 token 拒收 403
    with pytest.raises(HTTPException) as ei:
        feishu_routes.api_feishu_events(
            feishu_routes.FeishuEventCallbackBody(
                type="url_verification", challenge="abc", token="wrong"),
            conn=None,
        )
    assert ei.value.status_code == 403

    # 2. 正确 token 返回 challenge
    r_ok = feishu_routes.api_feishu_events(
        feishu_routes.FeishuEventCallbackBody(
            type="url_verification", challenge="abc", token="sec_tok_123"),
        conn=None,
    )
    assert r_ok == {"challenge": "abc"}

    # 3. 读写 field-notes 端点
    r_post = feishu_routes.api_add_field_note(
        "惠民演示", "01-社区剪纸",
        {"text": "居民反馈场地光线很好", "tag": "反馈"},
        request=_FakeReq(), user=fake_user, conn=None,
    )
    assert r_post["ok"] is True

    r_get = feishu_routes.api_list_field_notes("惠民演示", "01-社区剪纸", user=fake_user)
    assert r_get["total"] == 1
    assert "光线很好" in r_get["items"][0]["text"]

    # 4. 绑定/查询/解绑端点
    tok = ff.create_bind_token("ou_route_bind", tenant_key="t_demo")
    r_bind = feishu_routes.api_bind_feishu(
        _FakeReq(), user=fake_user, conn=None, body={"token": tok}
    )
    assert r_bind["ok"] is True and r_bind["binding"]["open_id"] == "ou_route_bind"
    assert any(b["open_id"] == "ou_route_bind" for b in feishu_routes.api_get_feishu_binding(user=fake_user, conn=None)["items"])
    r_unbind = feishu_routes.api_unbind_feishu(open_id="ou_route_bind", request=_FakeReq(), user=fake_user, conn=None)
    assert r_unbind["removed"] == 1
