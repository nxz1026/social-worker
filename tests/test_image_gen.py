"""文生图引擎与 /api/v7/units/{id}/ai-image 路由测试（零硬编码地址/密钥）。"""
from __future__ import annotations

import base64
import io
import json
import sqlite3
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import deps, state as api_state
from api.app import api_features
from api.routes import v7_inbox_and_packs
from api.settings import SETTINGS
from engine import feature_flags, image_gen
from engine.v7 import db as v7_db, repo

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _clear_image_env(monkeypatch):
    for k in (
        "IMAGE_GEN_BASE_URL",
        "IMAGE_GEN_MODEL",
        "IMAGE_GEN_API_KEY",
        "IMAGE_GEN_SIZE",
        "IMAGE_GEN_TIMEOUT",
        "LLM_BASE_URL",
        "LLM_API_KEY",
        "SW_ENABLE_IMAGE_GEN",
    ):
        monkeypatch.delenv(k, raising=False)


def test_no_hardcoded_gateway_or_secret_in_code():
    repo_root = Path(__file__).resolve().parent.parent
    src = (repo_root / "engine" / "image_gen.py").read_text(encoding="utf-8")
    assert "4001" not in src
    assert "sk-" not in src
    settings_src = (repo_root / "api" / "settings.py").read_text(encoding="utf-8")
    assert '"image_gen"' in settings_src
    assert "4001" not in settings_src.split('"image_gen"')[1].split("}")[0]


def test_config_priority_and_disabled_when_empty(monkeypatch):
    _clear_image_env(monkeypatch)
    monkeypatch.setattr(SETTINGS, "image_gen", {"base_url": "", "model_id": "", "api_key": ""})
    assert image_gen.is_configured() is False
    assert feature_flags.is_image_gen_enabled() is False

    monkeypatch.setenv("IMAGE_GEN_BASE_URL", "http://127.0.0.1:19999/v1")
    monkeypatch.setenv("IMAGE_GEN_MODEL", "img-model-a")
    monkeypatch.setenv("IMAGE_GEN_API_KEY", "unit-test-key")
    assert image_gen.is_configured() is True
    assert feature_flags.is_image_gen_enabled() is True

    monkeypatch.setenv("SW_ENABLE_IMAGE_GEN", "0")
    assert feature_flags.is_image_gen_enabled() is False


def test_generate_image_b64_and_url_modes(monkeypatch):
    _clear_image_env(monkeypatch)
    monkeypatch.setenv("IMAGE_GEN_BASE_URL", "http://127.0.0.1:19999/v1")
    monkeypatch.setenv("IMAGE_GEN_MODEL", "img-model-test")
    monkeypatch.setenv("IMAGE_GEN_API_KEY", "unit-test-key")

    class _FakeResp:
        def __init__(self, raw: bytes):
            self._buf = io.BytesIO(raw)

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    # 1) b64_json 返回
    def fake_urlopen_b64(req, timeout=0, allow_local=False):
        return _FakeResp(
            json.dumps({
                "data": [{"b64_json": base64.b64encode(_PNG_1X1).decode(), "revised_prompt": "revised"}]
            }).encode("utf-8")
        )

    monkeypatch.setattr(image_gen, "safe_urlopen", fake_urlopen_b64)
    res = image_gen.generate_image("社区活动海报", size="1024x1536")
    assert res["bytes"] == _PNG_1X1
    assert res["mime_type"] == "image/png"
    assert res["ext"] == ".png"
    assert res["size"] == "1024x1536"
    assert res["revised_prompt"] == "revised"

    # 2) url 返回：外网 HTTPS URL 正常下载
    calls = []

    def fake_urlopen_url(req, timeout=0, allow_local=False):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        calls.append(url)
        if url.endswith("/images/generations"):
            return _FakeResp(
                json.dumps({"data": [{"url": "https://cdn.example.com/gen/a.png"}]}).encode("utf-8")
            )
        return _FakeResp(_PNG_1X1)

    monkeypatch.setattr(image_gen, "safe_urlopen", fake_urlopen_url)
    monkeypatch.setattr(image_gen, "validate_outbound_url", lambda url, allow_local=False: url)
    res2 = image_gen.generate_image("活动插画")
    assert res2["bytes"] == _PNG_1X1
    assert len(calls) == 2

    # 3) SSRF 拦截非同源内网 URL
    def fake_urlopen_ssrf(req, timeout=0, allow_local=False):
        return _FakeResp(json.dumps({"data": [{"url": "http://169.254.169.254/latest/meta-data/"}]}).encode("utf-8"))

    monkeypatch.setattr(image_gen, "safe_urlopen", fake_urlopen_ssrf)
    monkeypatch.setattr(
        image_gen,
        "validate_outbound_url",
        lambda url, allow_local=False: (_ for _ in ()).throw(ValueError("blocked ssrf")),
    )
    with pytest.raises(image_gen.ImageGenError, match="blocked ssrf"):
        image_gen.generate_image("测试拦截")


def test_ai_image_route_permissions_isolation_and_flags(tmp_path, monkeypatch):
    _clear_image_env(monkeypatch)
    monkeypatch.setattr(SETTINGS, "image_gen", {"base_url": "", "model_id": "", "api_key": ""})
    monkeypatch.setattr(api_state, "ROOT", tmp_path)

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    proj = repo.create_project(conn, slug="IMG1", name="配图测试项目")
    unit = repo.create_unit(conn, project_id=proj["id"], title="端午香囊制作", initial_facts={"target_audience": "社区长者"})

    user_box = {"id": 10, "username": "editor1", "role": "editor", "projects": {proj["slug"]: "write"}}

    app = FastAPI()
    app.add_api_route("/api/features", api_features, methods=["GET"])
    app.include_router(v7_inbox_and_packs.router)
    app.dependency_overrides[deps.current_user] = lambda: user_box
    app.dependency_overrides[deps.db] = lambda: conn
    client = TestClient(app)

    # 未配置时 /api/features 为 false 且接口返回 503
    assert client.get("/api/features").json()["image_gen_enabled"] is False
    r503 = client.post(f"/api/v7/units/{unit['id']}/ai-image", json={"scene": "poster"})
    assert r503.status_code == 503

    # 配置环境变量后启用
    monkeypatch.setenv("IMAGE_GEN_BASE_URL", "http://127.0.0.1:19999/v1")
    monkeypatch.setenv("IMAGE_GEN_MODEL", "img-model-test")
    monkeypatch.setenv("IMAGE_GEN_API_KEY", "unit-test-key")
    assert client.get("/api/features").json()["image_gen_enabled"] is True

    # extra="forbid" 未知字段返回 422
    assert client.post(f"/api/v7/units/{unit['id']}/ai-image", json={"bad_field": 1}).status_code == 422

    # viewer 无写权限返回 403
    user_box["role"] = "viewer"
    assert client.post(f"/api/v7/units/{unit['id']}/ai-image", json={"scene": "poster"}).status_code == 403

    # editor 正常生成并严格隔离至 extra_evidence + ai_generated=True
    user_box["role"] = "editor"
    monkeypatch.setattr(
        image_gen,
        "generate_image",
        lambda prompt, model="", size="": {
            "bytes": _PNG_1X1,
            "mime_type": "image/png",
            "ext": ".png",
            "model": "img-model-test",
            "size": size or "1024x1024",
            "revised_prompt": "ok",
        },
    )
    r_ok = client.post(f"/api/v7/units/{unit['id']}/ai-image", json={"scene": "poster", "style": "paper_cut", "size": "1024x1536"})
    assert r_ok.status_code == 200
    body = r_ok.json()
    asset = body["asset"]
    assert asset["extracted_meta"]["collection_key"] == "extra_evidence"
    assert asset["extracted_meta"]["ai_generated"] is True
    assert asset["orig_filename"].startswith("AI海报-")
    assert body["preview_url"] == f"/api/v7/assets/{asset['id']}/preview"
