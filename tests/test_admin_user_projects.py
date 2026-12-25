#!/usr/bin/env python3
"""用户管理的项目授权入参（api/admin._projects_payload）。

钉住：授权只认项目根目录里真实存在的名字（目录名或 short），
老英文键 / 拼错的名字必须 400，不能落进 user_projects。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
sys.path.insert(0, str(REPO))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api import admin  # noqa: E402

HUIMIN = "A社区保障资金项目"
FENSHUI = "C社区（自主实施）"


@pytest.fixture()
def projects(monkeypatch):
    items = [
        {"name": HUIMIN, "data": {"project": {"short": "A社区"}}},
        {"name": FENSHUI, "data": {"project": {"short": "C社区"}}},
    ]
    monkeypatch.setattr(admin._projects, "list_projects", lambda: items)
    return items


def test_accepts_full_name(projects):
    assert admin._projects_payload({HUIMIN: "write"}) == {HUIMIN: "write"}


def test_normalizes_short_to_full_name(projects):
    assert admin._projects_payload({"C社区": "readonly"}) == {FENSHUI: "readonly"}


def test_accepts_legacy_list_form(projects):
    assert admin._projects_payload([HUIMIN]) == {HUIMIN: "write"}


def test_rejects_unknown_project(projects):
    with pytest.raises(admin.HTTPException) as ei:
        admin._projects_payload({"community_a": "write"})
    assert ei.value.status_code == 400
    assert "未知项目" in ei.value.detail


def test_rejects_typo(projects):
    with pytest.raises(admin.HTTPException) as ei:
        admin._projects_payload({"A社区保障资金项": "write"})
    assert ei.value.status_code == 400


def test_rejects_bad_access(projects):
    with pytest.raises(admin.HTTPException) as ei:
        admin._projects_payload({HUIMIN: "owner"})
    assert ei.value.status_code == 400


def test_keeps_raw_when_no_projects_exist(monkeypatch):
    """全新安装（项目根还没建）无从判断，保持原样入库，不能拒收。"""
    monkeypatch.setattr(admin._projects, "list_projects", lambda: [])
    assert admin._projects_payload({"community_a": "write"}) == {"community_a": "write"}


class _FakeCur:
    def __init__(self, users: dict[int, dict], keys: dict[int, dict] | None = None):
        self.users = users
        self.keys = keys or {}
        self.executed: list[tuple[str, tuple]] = []
        self._one = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def execute(self, sql: str, params=()):
        s = " ".join(sql.split())
        self.executed.append((s, tuple(params or ())))
        self._one = None
        if s.startswith("SELECT id FROM users WHERE id = %s"):
            uid = int(params[0])
            self._one = (uid,) if uid in self.users else None
        elif s.startswith("SELECT id FROM users WHERE username = %s AND id != %s"):
            name, uid = str(params[0]), int(params[1])
            for k, v in self.users.items():
                if k != uid and v["username"] == name:
                    self._one = (k,)
                    break
        elif s.startswith("UPDATE users SET username=%s WHERE id=%s"):
            self.users[int(params[1])]["username"] = str(params[0])
        elif s.startswith("UPDATE users SET password_hash=%s WHERE id=%s"):
            self.users[int(params[1])]["password_hash"] = str(params[0])
        elif s.startswith("DELETE FROM sessions WHERE user_id=%s"):
            self.users[int(params[0])]["sessions_cleared"] = True
        elif s.startswith("SELECT user_id, key_prefix, secret_enc FROM api_keys WHERE id = %s"):
            row = self.keys.get(int(params[0]))
            self._one = (row["user_id"], row["prefix"], row["secret_enc"]) if row else None

    def fetchone(self):
        return self._one


class _FakeConn:
    def __init__(self, users: dict[int, dict], keys: dict[int, dict] | None = None):
        self.cur = _FakeCur(users, keys)
        self.committed = False

    def cursor(self):
        return self.cur

    def commit(self):
        self.committed = True


class _FakeReq:
    class client:
        host = "127.0.0.1"


def test_admin_update_user_username_and_password(monkeypatch):
    monkeypatch.setattr(admin, "audit", lambda *a, **kw: None)
    users = {
        1: {"username": "admin", "password_hash": "h1"},
        2: {"username": "alice", "password_hash": "h2"},
    }
    conn = _FakeConn(users)
    admin_user = {"id": 1, "username": "admin", "role": "admin", "auth_type": "session"}

    new_pw = os.environ.get("SOCIALWORK_TEST_PW") or ("pw-" + "case-42")
    res = admin.admin_update_user(
        2, {"username": "alice_new", "password": new_pw},
        _FakeReq(), conn=conn, user=admin_user,
    )
    assert res == {"ok": True}
    assert users[2]["username"] == "alice_new"
    assert users[2]["password_hash"] != "h2"
    assert users[2].get("sessions_cleared") is True

    # 空用户名 400
    with pytest.raises(admin.HTTPException) as ei:
        admin.admin_update_user(2, {"username": "   "}, _FakeReq(), conn=conn, user=admin_user)
    assert ei.value.status_code == 400

    # 重名 409
    with pytest.raises(admin.HTTPException) as ei:
        admin.admin_update_user(2, {"username": "admin"}, _FakeReq(), conn=conn, user=admin_user)
    assert ei.value.status_code == 409


def test_non_admin_rejected_and_key_reveal_roundtrip(tmp_path, monkeypatch):
    from api import auth as auth_mod, deps, keysafe, state as state_mod

    # 非 admin 会话不能进管理员守卫
    with pytest.raises(admin.HTTPException) as ei:
        deps.require_admin({"id": 2, "username": "editor", "role": "editor", "auth_type": "session"})
    assert ei.value.status_code == 403

    monkeypatch.setattr(state_mod, "ROOT", tmp_path)
    monkeypatch.setattr(auth_mod, "audit", lambda *a, **kw: None)
    secret_plain = "sw_test_plain_token_12345"
    enc = keysafe.encrypt(secret_plain, tmp_path)
    conn = _FakeConn({}, {7: {"user_id": 2, "prefix": "sw_test_", "secret_enc": enc}})

    # admin 可以查看任意用户的 Key 明文
    out = auth_mod.api_reveal_key(
        7, _FakeReq(), conn=conn,
        user={"id": 1, "username": "admin", "role": "admin", "auth_type": "session"},
    )
    assert out == {"id": 7, "key": secret_plain, "prefix": "sw_test_"}

    # 普通用户查看他人 Key → 403
    with pytest.raises(Exception) as ei:
        auth_mod.api_reveal_key(
            7, _FakeReq(), conn=conn,
            user={"id": 3, "username": "other", "role": "editor", "auth_type": "session"},
        )
    assert getattr(ei.value, "status_code", None) == 403
