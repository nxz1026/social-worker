"""会话滑动续期单元测试：剩余 ≥ 一半不写库，剩余 < 一半自动顺延至完整 TTL。"""
from __future__ import annotations

from datetime import datetime, timedelta

from api import auth as auth_mod
from api import state as state_mod


class _Cur:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        self.conn.queries.append((" ".join(sql.split()), params))

    def fetchone(self):
        return self.conn.row


class _Conn:
    def __init__(self, row):
        self.row = row
        self.queries = []
        self.commits = 0

    def cursor(self):
        return _Cur(self)

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass


def test_session_no_renew_when_above_half_ttl(monkeypatch):
    monkeypatch.setattr(state_mod, "TOKEN_TTL_HOURS", 168)
    exp = datetime.now(state_mod.TZ) + timedelta(hours=120)
    conn = _Conn((1, "alice", "editor", True, exp, "小李"))
    u = auth_mod.get_user(conn, "tok1")
    assert u == {"id": 1, "username": "alice", "role": "editor", "real_name": "小李"}
    assert conn.commits == 0
    assert not any("UPDATE sessions" in q for q, _ in conn.queries)


def test_session_renews_when_below_half_ttl(monkeypatch):
    monkeypatch.setattr(state_mod, "TOKEN_TTL_HOURS", 168)
    exp = datetime.now(state_mod.TZ) + timedelta(hours=40)
    conn = _Conn((1, "alice", "editor", True, exp, "小李"))
    u = auth_mod.get_user(conn, "tok2")
    assert u is not None and u["username"] == "alice"
    assert conn.commits == 1
    updates = [(q, p) for q, p in conn.queries if "UPDATE sessions" in q]
    assert len(updates) == 1
    new_exp, tok = updates[0][1]
    assert tok == "tok2"
    assert (new_exp - datetime.now(state_mod.TZ)) > timedelta(hours=167)


def test_expired_session_returns_none(monkeypatch):
    monkeypatch.setattr(state_mod, "TOKEN_TTL_HOURS", 168)
    exp = datetime.now(state_mod.TZ) - timedelta(minutes=1)
    conn = _Conn((1, "alice", "editor", True, exp, "小李"))
    assert auth_mod.get_user(conn, "tok3") is None
    assert conn.commits == 0
