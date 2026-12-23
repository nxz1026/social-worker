"""单把 Key 明文查看端点：权限、旧 Key、解密失败与审计。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN",
    "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api import auth as auth_mod  # noqa: E402


class Req:
    class client:
        host = "127.0.0.1"


class Cur:
    def __init__(self, conn, sql, params):
        self.conn = conn
        self.row = None
        if "from api_keys where id" in sql.lower():
            self.row = conn.rows.get(params[0])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=()):
        if "from api_keys where id" in sql.lower():
            self.row = self.conn.rows.get(params[0])

    def fetchone(self):
        return self.row


class Conn:
    def __init__(self, rows):
        self.rows = rows

    def cursor(self):
        return _CursorCtx(self)


class _CursorCtx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return _Fixed(self.conn)

    def __exit__(self, *exc):
        return False


class _Fixed:
    def __init__(self, conn):
        self.conn = conn
        self.row = None

    def execute(self, sql, params=()):
        if "from api_keys where id" in sql.lower():
            self.row = self.conn.rows.get(params[0])

    def fetchone(self):
        return self.row


ADMIN = {"id": 4, "username": "admin", "role": "admin", "auth_type": "session"}
OWNER = {"id": 5, "username": "pyy", "role": "editor", "auth_type": "session"}
OTHER = {"id": 6, "username": "lj", "role": "editor", "auth_type": "session"}


@pytest.fixture
def audits(monkeypatch):
    seen = []
    monkeypatch.setattr(auth_mod, "audit",
                        lambda *a, **k: seen.append((a, k)))
    return seen


def test_admin_reveal_returns_plaintext(monkeypatch, audits):
    conn = Conn({2098: (6, "sk-sw-pnPz", "v1:token")})
    monkeypatch.setattr(auth_mod._keysafe, "decrypt",
                        lambda token, root: "sk-sw-plaintext")
    out = auth_mod.api_reveal_key(2098, Req(), conn=conn, user=ADMIN)
    assert out == {"id": 2098, "key": "sk-sw-plaintext", "prefix": "sk-sw-pnPz"}
    assert audits and audits[0][1]["detail"] == {"prefix": "sk-sw-pnPz"}


def test_owner_can_reveal_own_key(monkeypatch, audits):
    conn = Conn({2098: (5, "sk-sw-pnPz", "v1:token")})
    monkeypatch.setattr(auth_mod._keysafe, "decrypt",
                        lambda token, root: "sk-sw-plaintext")
    out = auth_mod.api_reveal_key(2098, Req(), conn=conn, user=OWNER)
    assert out["key"] == "sk-sw-plaintext"


def test_other_user_cannot_reveal(monkeypatch, audits):
    conn = Conn({2098: (5, "sk-sw-pnPz", "v1:token")})
    with pytest.raises(HTTPException) as ei:
        auth_mod.api_reveal_key(2098, Req(), conn=conn, user=OTHER)
    assert ei.value.status_code == 403


def test_api_key_auth_is_rejected(monkeypatch, audits):
    conn = Conn({2098: (6, "sk-sw-pnPz", "v1:token")})
    user = dict(ADMIN, auth_type="api_key")
    with pytest.raises(HTTPException) as ei:
        auth_mod.api_reveal_key(2098, Req(), conn=conn, user=user)
    assert ei.value.status_code == 403


def test_legacy_key_without_secret_enc(monkeypatch, audits):
    conn = Conn({7: (4, "sk-sw-oldkey", None)})
    with pytest.raises(auth_mod.ApiError) as ei:
        auth_mod.api_reveal_key(7, Req(), conn=conn, user=ADMIN)
    assert ei.value.status_code == 409
    assert ei.value.code == "LEGACY_KEY"


def test_undecryptable_secret(monkeypatch, audits):
    conn = Conn({2098: (6, "sk-sw-pnPz", "v1:broken")})
    monkeypatch.setattr(auth_mod._keysafe, "decrypt", lambda token, root: None)
    with pytest.raises(auth_mod.ApiError) as ei:
        auth_mod.api_reveal_key(2098, Req(), conn=conn, user=ADMIN)
    assert ei.value.code == "SECRET_UNREADABLE"


def test_missing_key_404(monkeypatch, audits):
    conn = Conn({})
    with pytest.raises(auth_mod.ApiError) as ei:
        auth_mod.api_reveal_key(9999, Req(), conn=conn, user=ADMIN)
    assert ei.value.status_code == 404
