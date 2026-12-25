"""桌面客户端自动日志、安全白名单远程调试与自建 Tauri 更新源单元测试。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from api import state as api_state
from api.routes import client_ops


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.setattr(api_state, "PG_DSN", "sqlite:///:memory:")
    client_ops.reset_memory_store()
    yield
    client_ops.reset_memory_store()


def test_client_logs_upload_sanitization_and_admin_read():
    editor = {"id": 2, "role": "editor", "username": "ed"}
    admin = {"id": 1, "role": "admin", "username": "adm"}

    res = client_ops.api_client_logs_upload(
        client_ops.ClientLogsUploadBody(
            client_id="win-test01",
            app_version="0.2.0",
            os_info="windows-x86_64",
            entries=[
                client_ops.LogEntryBody(
                    level="error",
                    category="office",
                    message="打开失败: sk-sw-secret123456",
                    detail={"token": "abc", "filename": "01-计划书.docx"},
                ),
                client_ops.LogEntryBody(
                    level="info",
                    category="auth",
                    message="header x-token=supersecret",
                ),
            ],
        ),
        user=editor,
    )
    assert res == {"ok": True, "accepted": 2}

    # 普通用户禁止检索全局日志
    with pytest.raises(HTTPException) as ei:
        client_ops.api_sw_client_logs(user=editor)
    assert ei.value.status_code == 403

    logs = client_ops.api_sw_client_logs(client_id="win-test01", user=admin)
    assert logs["total"] == 2
    msgs = [it["message"] for it in logs["items"]]
    assert all("sk-sw-secret" not in m and "supersecret" not in m for m in msgs)
    err_item = [it for it in logs["items"] if it["level"] == "error"][0]
    assert err_item["detail"]["token"] == "[REDACTED]"
    assert err_item["detail"]["filename"] == "01-计划书.docx"


def test_desktop_updater_endpoints(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(client_ops, "ROOT", tmp_path)

    # 无发布清单时返回 204（Tauri Updater 标准语义）
    r_empty = client_ops.api_public_desktop_latest()
    assert r_empty.status_code == 204

    rel = tmp_path / "state" / "desktop-releases"
    rel.mkdir(parents=True)
    exe = rel / "sw_0.2.0_x64-setup.exe"
    exe.write_bytes(b"MZfake")
    manifest = {
        "version": "0.2.0",
        "notes": "test",
        "pub_date": "2026-12-24T12:00:00Z",
        "platforms": {"windows-x86_64": {"signature": "sig", "url": "https://shegong.me/test"}},
    }
    (rel / "latest.json").write_text(json.dumps(manifest), encoding="utf-8")

    r_ok = client_ops.api_public_desktop_latest()
    assert r_ok.status_code == 200
    assert json.loads(r_ok.body.decode("utf-8"))["version"] == "0.2.0"

    # 正常下载
    fresp = client_ops.api_public_desktop_download("sw_0.2.0_x64-setup.exe")
    assert Path(fresp.path).resolve() == exe.resolve()

    # 路径穿越与非法扩展名拦截
    with pytest.raises(HTTPException) as ei1:
        client_ops.api_public_desktop_download("../secret.exe")
    assert ei1.value.status_code == 400

    with pytest.raises(HTTPException) as ei2:
        client_ops.api_public_desktop_download("bad.sh")
    assert ei2.value.status_code == 400
