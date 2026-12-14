"""客户端审计反馈 5 项修复的回归测试（P1 feishu/bind 鉴权顺序、P2 tidy 校验 & /api/generate 模板、P3 OpenAPI security & Pydantic schemas）。"""
from __future__ import annotations

import os
from pathlib import Path

os.environ.setdefault("SOCIALWORK_DB_DSN", "postgresql://test:test@127.0.0.1:5432/test")

import pytest
from fastapi import HTTPException

from api.app import app
from api.deps import require_web_session
from api.routes import assets as _assets_route
from api.routes import misc as _misc_route
from api.state import REPO_ROOT, TYPE_MAP
from engine import tidy as _tidy


def test_p1_require_web_session_blocks_api_key_before_body() -> None:
    with pytest.raises(HTTPException) as exc:
        require_web_session({"id": 1, "role": "admin", "auth_type": "api_key"})
    assert exc.value.status_code == 403

    ok_user = require_web_session({"id": 1, "role": "editor", "auth_type": "session"})
    assert ok_user["auth_type"] == "session"


def test_p2_tidy_rejects_invalid_actions_with_400(tmp_path: Path, monkeypatch) -> None:
    act_dir = tmp_path / "act"
    act_dir.mkdir()
    monkeypatch.setattr(
        _assets_route,
        "activity_meta_or_404",
        lambda name, dirname, user, write=False: (act_dir, {"name": name}),
    )
    user = {"id": 1, "role": "admin", "auth_type": "session"}

    class _Req:
        class client:
            host = "127.0.0.1"

    with pytest.raises(HTTPException) as exc1:
        _assets_route.api_activity_tidy_apply(
            "惠民项目", "01-活动", _Req(), body={"actions": ["__invalid__"]}, user=user, conn=None
        )
    assert exc1.value.status_code == 400

    with pytest.raises(HTTPException) as exc2:
        _assets_route.api_activity_tidy_apply(
            "惠民项目", "01-活动", _Req(), body={"actions": [{"from": "../secret.txt", "to": "a.txt"}]}, user=user, conn=None
        )
    assert exc2.value.status_code == 400

    with pytest.raises(ValueError):
        _tidy.apply(act_dir, ["__invalid__"])  # type: ignore[list-item]


def test_p2_generate_md_templates_present_and_missing_returns_404_without_path(tmp_path: Path, monkeypatch) -> None:
    tpl_root = REPO_ROOT / "config" / "md_templates"
    for doc_type, tpl_key in TYPE_MAP.items():
        p = tpl_root / f"{tpl_key}.md"
        assert p.is_file(), f"缺少文书模板 {doc_type} -> {p}"
        assert len(p.read_text(encoding="utf-8").strip()) > 30

    # 当外部 TEMPLATES_DIR 不存在且仓库内也缺失时，返回 404 且不回显宿主机绝对路径
    monkeypatch.setattr(_misc_route, "TEMPLATES_DIR", tmp_path / "missing_ext")
    monkeypatch.setattr("api.state.REPO_ROOT", tmp_path / "missing_repo")
    monkeypatch.setattr(_misc_route, "scopes_of", lambda user, project: ["惠民"])
    monkeypatch.setattr(_misc_route, "ensure_write", lambda user, project: None)

    class _Req:
        class client:
            host = "127.0.0.1"

    with pytest.raises(HTTPException) as exc:
        _misc_route.generate(
            {"type": "活动方案", "project": "惠民", "context": "测试"},
            _Req(),
            user={"id": 1, "role": "admin"},
            conn=None,
        )
    assert exc.value.status_code == 404
    assert "/" not in str(exc.value.detail)


def test_p3_openapi_security_and_pydantic_schemas() -> None:
    app.openapi_schema = None  # 强制重建
    schema = app.openapi()

    schemes = schema.get("components", {}).get("securitySchemes", {})
    assert {"BearerAuth", "ApiKeyHeader", "WebSessionToken", "FeishuCallbackToken"} <= set(schemes)

    paths = schema["paths"]
    total_ops = 0
    missing_sec = 0
    for path, methods in paths.items():
        for method, op in methods.items():
            if method.lower() not in {"get", "post", "put", "patch", "delete", "options", "head"}:
                continue
            total_ops += 1
            if "security" not in op:
                missing_sec += 1
    assert total_ops >= 130
    assert missing_sec == 0

    assert paths["/api/feishu/bind"]["post"]["security"] == [{"WebSessionToken": []}]
    assert paths["/api/feishu/binding"]["delete"]["security"] == [{"WebSessionToken": []}]
    assert paths["/api/admin/llm-metrics"]["get"]["security"] == [{"WebSessionToken": []}]
    assert paths["/api/feishu/events"]["post"]["security"] == [{"FeishuCallbackToken": []}]
    assert paths["/api/feishu/card"]["post"]["security"] == [{"FeishuCallbackToken": []}]

    # 5 个新增写端点均使用具名 Pydantic schema，不再是泛型 additionalProperties: true
    comp_schemas = schema.get("components", {}).get("schemas", {})
    for path, expected_fields in [
        ("/api/projects/{name}/activities/{dirname}/field-notes", {"text", "source", "tag"}),
        ("/api/projects/{name}/activities/{dirname}/workflow", {"action", "comment", "ai_precheck"}),
        ("/api/feishu/bind", {"token", "open_id", "tenant_key"}),
        ("/api/feishu/events", {"type", "challenge", "header", "event"}),
        ("/api/feishu/card", {"type", "challenge", "action", "open_id"}),
        ("/api/projects/{name}/activities/{dirname}/tidy", {"actions"}),
    ]:
        rb = paths[path]["post"]["requestBody"]["content"]["application/json"]["schema"]
        ref = rb.get("$ref")
        if not ref and "anyOf" in rb:
            ref = next((x.get("$ref") for x in rb["anyOf"] if "$ref" in x), None)
        assert ref, f"{path} 缺少 Pydantic $ref schema: {rb}"
        model_name = ref.split("/")[-1]
        props = set(comp_schemas[model_name].get("properties", {}).keys())
        assert expected_fields <= props, f"{path} ({model_name}) 缺少字段：{expected_fields - props}"

    # tidy GET / POST 200 响应体与 TidyActionItem 必填字段 from/to
    tidy_path = "/api/projects/{name}/activities/{dirname}/tidy"
    get_resp = paths[tidy_path]["get"]["responses"]["200"]["content"]["application/json"]["schema"]
    post_resp = paths[tidy_path]["post"]["responses"]["200"]["content"]["application/json"]["schema"]
    assert get_resp.get("$ref", "").endswith("/TidyPlanResponse")
    assert post_resp.get("$ref", "").endswith("/TidyApplyResponse")
    action_schema = comp_schemas["TidyActionItem"]
    assert {"from", "to"} <= set(action_schema.get("required") or [])
    assert action_schema["properties"]["from"]["type"] == "string"
    assert action_schema["properties"]["to"]["type"] == "string"
