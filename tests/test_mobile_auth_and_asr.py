"""移动端 30 天长效会话与服务端语音转写兜底接口测试。"""
from __future__ import annotations

import io
from datetime import datetime, timedelta

import pytest
from starlette.datastructures import UploadFile

from api import auth
from api.errors import ApiError
from api.routes import agent as agent_routes
from engine import asr


class _FakeCursor:
    def __init__(self, store):
        self.store = store
        self.last_row = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql, params=()):
        if "INSERT INTO sessions" in sql:
            uid, token, exp, ip, ua = params
            self.store["sessions"][token] = {
                "user_id": uid, "expires_at": exp, "ip": ip, "ua": ua
            }
        elif "SELECT u.id, u.username" in sql:
            tok = params[0]
            s = self.store["sessions"].get(tok)
            if not s:
                self.last_row = None
            else:
                self.last_row = (1, "tester", "editor", True, s["expires_at"], "测试社工", s["ua"])
        elif "UPDATE sessions SET expires_at" in sql:
            new_exp, tok = params
            if tok in self.store["sessions"]:
                self.store["sessions"][tok]["expires_at"] = new_exp
                self.store["renewed"] = new_exp
        elif "SELECT id, password_hash" in sql:
            self.last_row = (1, "hashed", "editor", True)

    def fetchone(self):
        return self.last_row


class _FakeConn:
    def __init__(self):
        self.store = {"sessions": {}, "renewed": None}

    def cursor(self):
        return _FakeCursor(self.store)

    def commit(self):
        pass

    def rollback(self):
        pass


class _FakeReq:
    client = type("C", (), {"host": "127.0.0.1"})()
    headers = {"user-agent": "HarmonyOS-App/1.0"}


def test_harmony_login_gets_30_day_session_and_sliding_renew(monkeypatch):
    conn = _FakeConn()
    monkeypatch.setattr(auth, "verify_pw", lambda pw, h: True)
    monkeypatch.setattr(auth, "audit", lambda *a, **kw: None)

    res = auth.api_login(
        _FakeReq(),
        {"username": "tester", "password": "pw", "client_type": "harmony", "device_id": "hm-01"},
        conn=conn,
    )
    assert res["client_type"] == "harmony"
    assert res["ttl_hours"] == auth.MOBILE_TOKEN_TTL_HOURS
    tok = res["token"]
    sess = conn.store["sessions"][tok]
    assert sess["ua"].startswith("[harmony]")
    remaining = sess["expires_at"] - datetime.now(auth.TZ)
    assert timedelta(days=29, hours=23) < remaining <= timedelta(days=30, minutes=1)

    # 模拟剩 10 天时访问，应按 30 天滑动续期
    sess["expires_at"] = datetime.now(auth.TZ) + timedelta(days=10)
    u = auth.get_user(conn, tok)
    assert u is not None and u["username"] == "tester"
    assert conn.store["renewed"] is not None
    assert (conn.store["renewed"] - datetime.now(auth.TZ)) > timedelta(days=29)

    # Web 登录保持默认 TOKEN_TTL_HOURS（未受影响）
    res_web = auth.api_login(
        _FakeReq(),
        {"username": "tester", "password": "pw"},
        conn=conn,
    )
    assert res_web["client_type"] == "web"
    assert res_web["ttl_hours"] == auth.TOKEN_TTL_HOURS


def test_transcribe_endpoint_validation_and_mock(monkeypatch):
    # 空文件 -> 400
    empty = UploadFile(filename="e.m4a", file=io.BytesIO(b""))
    with pytest.raises(ApiError) as ei:
        agent_routes.api_sw_transcribe(file=empty, language="zh", _user={"id": 1})
    assert ei.value.status_code == 400

    # 超限 -> 413
    monkeypatch.setattr(asr, "MAX_AUDIO_BYTES", 10)
    big = UploadFile(filename="b.m4a", file=io.BytesIO(b"x" * 20))
    with pytest.raises(ApiError) as ei2:
        agent_routes.api_sw_transcribe(file=big, language="zh", _user={"id": 1})
    assert ei2.value.status_code == 413

    # 无引擎 -> 503
    monkeypatch.setattr(asr, "MAX_AUDIO_BYTES", 1024)
    monkeypatch.setattr(asr, "_run_in_process", lambda *a, **k: None)
    monkeypatch.setattr(asr, "_find_asr_python", lambda: None)
    ok_f = UploadFile(filename="a.m4a", file=io.BytesIO(b"fake-audio"))
    with pytest.raises(ApiError) as ei3:
        agent_routes.api_sw_transcribe(file=ok_f, language="zh", _user={"id": 1})
    assert ei3.value.status_code == 503

    # 正常转写
    monkeypatch.setattr(
        asr,
        "transcribe_audio_bytes",
        lambda data, **kw: {"ok": True, "text": "今天来了三十位老人", "language": "zh", "engine": "faster-whisper"},
    )
    ok_f2 = UploadFile(filename="a.m4a", file=io.BytesIO(b"fake-audio"))
    out = agent_routes.api_sw_transcribe(file=ok_f2, language="zh", _user={"id": 1})
    assert out["ok"] is True
    assert out["text"] == "今天来了三十位老人"
