"""Stage 2 飞书现场轻入口单元测试：现场速记、Prompt 注入、账号绑定与路由。"""
from __future__ import annotations

from pathlib import Path

import yaml

from api import app as app_mod
from api.routes import feishu_field as feishu_routes
from api.shared import feishu_field as ff
from engine import activity as eng_activity
from engine import field_notes
from engine import llm_prompts
from engine import projects as eng_projects


def _make_demo_activity(tmp_path: Path) -> tuple[Path, Path]:
    pdir = tmp_path / "A社区演示"
    adir = pdir / "活动" / "01-社区剪纸"
    adir.mkdir(parents=True)
    (pdir / "project.yaml").write_text(
        yaml.safe_dump({
            "project": {"name": "A社区演示", "short": "A社区演示"},
            "staff": {"leader": {"name": "社工A"}},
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

    n1 = field_notes.append_field_note(adir, "今天实到 32 位老人，居民A说剪纸很解压", author="社工A", source="feishu_voice")
    n2 = field_notes.append_field_note(adir, "共发放剪纸工具包 30 份", author="社工A", source="feishu_text")
    assert n1["id"] != n2["id"]

    items = field_notes.read_field_notes(adir)
    assert len(items) == 2

    data = eng_activity.build_data("A社区演示", "01-社区剪纸")
    assert "32 位老人" in data["现场速记"]
    assert "语音速记" in data["现场速记"]

    prompt = llm_prompts.build_prompt("brief", data, style="务实")
    assert "一线现场速记" in prompt
    assert "居民A说剪纸很解压" in prompt


def test_feishu_http_routes_binding_and_field_notes(tmp_path: Path, monkeypatch):
    _, adir = _make_demo_activity(tmp_path)
    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(app_mod, "audit", lambda *a, **k: None)

    fake_user = {
        "id": 1, "username": "admin", "real_name": "社工A",
        "role": "admin", "projects": {"A社区演示": "write"}, "auth_type": "session",
    }

    class _FakeReq:
        client = type("C", (), {"host": "127.0.0.1"})()

    # 1. 读写 field-notes 端点
    r_post = feishu_routes.api_add_field_note(
        "A社区演示", "01-社区剪纸",
        {"text": "居民反馈场地光线很好", "tag": "反馈"},
        request=_FakeReq(), user=fake_user, conn=None,
    )
    assert r_post["ok"] is True

    r_get = feishu_routes.api_list_field_notes("A社区演示", "01-社区剪纸", user=fake_user)
    assert r_get["total"] == 1
    assert "光线很好" in r_get["items"][0]["text"]

    # 2. 绑定/查询/解绑端点
    tok = ff.create_bind_token("ou_route_bind", tenant_key="t_demo")
    r_bind = feishu_routes.api_bind_feishu(
        _FakeReq(), user=fake_user, conn=None, body={"token": tok}
    )
    assert r_bind["ok"] is True and r_bind["binding"]["open_id"] == "ou_route_bind"
    assert any(b["open_id"] == "ou_route_bind" for b in feishu_routes.api_get_feishu_binding(user=fake_user, conn=None)["items"])
    r_unbind = feishu_routes.api_unbind_feishu(open_id="ou_route_bind", request=_FakeReq(), user=fake_user, conn=None)
    assert r_unbind["removed"] == 1
