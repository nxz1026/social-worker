"""人员通讯录 HTTP 层测试：权限矩阵、脱敏、审计不泄露、导入导出。

同 test_people.py，需要 SW_TEST_PG_DSN。
"""
from __future__ import annotations

import io
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
DSN = os.environ.get("SW_TEST_PG_DSN", "")
os.environ.setdefault("SOCIALWORK_DB_DSN", DSN or "host=127.0.0.1 port=5432 dbname=test user=test password=x")
pytestmark = pytest.mark.skipif(not DSN, reason="需要 SW_TEST_PG_DSN")

if DSN:
    import psycopg
    from fastapi import FastAPI

    from api import deps
    from api.routes import people as R
    sys.path.insert(0, str(REPO / "tests"))
    from test_people import BASE_SCHEMA


class _Resp:
    def __init__(self, status, headers, body):
        self.status_code = status
        self.headers = {k.decode().lower(): v.decode() for k, v in headers}
        self.content = body
        self.text = body.decode("utf-8", "replace")

    def json(self):
        import json
        return json.loads(self.text)


class MiniClient:
    """零依赖 ASGI 客户端（环境里没有 httpx，仓库其它测试也不用 TestClient）。"""

    def __init__(self, app):
        self.app = app

    def request(self, method, path, params=None, json=None, files=None, data=None):
        import asyncio
        import json as _json
        from urllib.parse import urlencode
        headers = [(b"host", b"testserver")]
        body = b""
        if json is not None:
            body = _json.dumps(json).encode()
            headers.append((b"content-type", b"application/json"))
        elif files is not None or data is not None:
            boundary = "----swtest"
            parts = []
            for k, v in (data or {}).items():
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
            for k, (fname, fh, ctype) in (files or {}).items():
                parts.append((f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; '
                              f'filename="{fname}"\r\nContent-Type: {ctype}\r\n\r\n').encode()
                             + fh.read() + b"\r\n")
            parts.append(f"--{boundary}--\r\n".encode())
            body = b"".join(parts)
            headers.append((b"content-type", f"multipart/form-data; boundary={boundary}".encode()))
        qs = urlencode(params or {})
        if "?" in path:
            path, extra = path.split("?", 1)
            qs = extra + ("&" + qs if qs else "")
        scope = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                 "method": method.upper(), "scheme": "http", "path": path,
                 "raw_path": path.encode(), "query_string": qs.encode(), "root_path": "",
                 "headers": headers, "client": ("127.0.0.1", 5000), "server": ("testserver", 80)}
        out = {"status": 0, "headers": [], "body": b""}

        async def run():
            sent = False

            async def receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return {"type": "http.disconnect"}

            async def send(msg):
                if msg["type"] == "http.response.start":
                    out["status"], out["headers"] = msg["status"], msg["headers"]
                elif msg["type"] == "http.response.body":
                    out["body"] += msg.get("body", b"")

            await self.app(scope, receive, send)

        asyncio.run(run())
        return _Resp(out["status"], out["headers"], out["body"])

    def get(self, path, **kw):
        return self.request("GET", path, **kw)

    def post(self, path, **kw):
        return self.request("POST", path, **kw)

    def patch(self, path, **kw):
        return self.request("PATCH", path, **kw)

    def delete(self, path, **kw):
        return self.request("DELETE", path, **kw)


USERS = {
    "admin": {"id": 1, "username": "admin", "role": "admin", "projects": {}, "auth_type": "session"},
    "ed": {"id": 2, "username": "ed", "role": "editor", "auth_type": "session",
           "projects": {"A": "write"}},
    "ed2": {"id": 3, "username": "ed2", "role": "editor", "auth_type": "session",
            "projects": {"B": "write"}},
    "vw": {"id": 4, "username": "vw", "role": "viewer", "auth_type": "session",
           "projects": {"A": "readonly"}},
    "ed_key": {"id": 2, "username": "ed", "role": "editor", "auth_type": "api_key",
               "projects": {"A": "write"}},
}


@pytest.fixture()
def env(monkeypatch):
    from api.db import run_migrations
    c = psycopg.connect(DSN)
    with c.cursor() as cur:
        cur.execute(BASE_SCHEMA)
    c.commit()
    run_migrations(DSN)
    monkeypatch.setattr(R, "_canon_project", lambda n, *_a, **_kw: str(n).strip())
    app = FastAPI()
    app.include_router(R.router)
    who = {"u": "ed"}
    app.dependency_overrides[deps.current_user] = lambda: dict(USERS[who["u"]])
    app.dependency_overrides[deps.db] = lambda: c
    client = MiniClient(app)

    def as_(name):
        who["u"] = name
        return client
    yield as_
    c.close()


def make(as_, who="ed", **kw):
    body = {"name": "王建国", "phone": "13812345678", "address_building": "3栋502",
            "projects": ["A"], **kw}
    r = as_(who).post("/api/people", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_create_list_detail_mask(env):
    p = make(env)
    r = env("ed").get("/api/people", params={"q": "王"})
    assert r.json()["total"] == 1
    assert "13812345678" not in r.text
    assert "13812345678" not in env("ed").get(f"/api/people/{p['id']}").text


def test_duplicate_returns_409_with_candidates_then_force(env):
    make(env)
    r = env("ed").post("/api/people", json={"name": "王建国", "phone": "13812345678",
                                            "projects": ["A"]})
    assert r.status_code == 409 and r.json()["code"] == "DUPLICATE"
    assert r.json()["duplicates"][0]["name"] == "王建国"
    r = env("ed").post("/api/people", json={"name": "王建国", "phone": "13812345678",
                                            "projects": ["A"], "force": True})
    assert r.status_code == 200


def test_reveal_requires_web_session_and_is_audited_without_phone(env):
    p = make(env)
    assert env("vw").post(f"/api/people/{p['id']}/reveal").status_code == 403
    assert env("ed_key").post(f"/api/people/{p['id']}/reveal").status_code == 403   # API Key 不行
    r = env("ed").post(f"/api/people/{p['id']}/reveal")
    assert r.status_code == 200 and r.json()["phone"] == "13812345678"
    assert r.headers["cache-control"] == "no-store"
    c = psycopg.connect(DSN)
    with c.cursor() as cur:
        cur.execute("SELECT action, target, detail::text FROM audit_log ORDER BY id")
        rows = cur.fetchall()
    c.close()
    assert ("people_reveal", str(p["id"]), None) in rows
    assert "13812345678" not in str(rows) and "3栋502" not in str(rows)


def test_cross_project_isolation_over_http(env):
    p = make(env)
    assert env("ed2").get(f"/api/people/{p['id']}").status_code == 404
    assert env("ed2").patch(f"/api/people/{p['id']}", json={"org": "x"}).status_code == 404
    assert env("ed2").post(f"/api/people/{p['id']}/notes", json={"content": "x"}).status_code == 404
    assert env("ed2").get("/api/people").json()["total"] == 0


def test_viewer_matrix(env):
    p = make(env)
    v = env("vw")
    assert v.get("/api/people").json()["total"] == 1
    assert v.get(f"/api/people/{p['id']}").json()["name"] == "王建国"
    assert "traits" not in v.get(f"/api/people/{p['id']}").json()
    assert v.post("/api/people", json={"name": "新", "projects": ["A"]}).status_code == 403
    assert v.patch(f"/api/people/{p['id']}", json={"org": "x"}).status_code == 403
    assert v.post(f"/api/people/{p['id']}/notes", json={"content": "x"}).status_code == 403
    assert v.get(f"/api/people/{p['id']}/notes").status_code == 403
    assert v.post(f"/api/people/{p['id']}/status", json={"status": "left"}).status_code == 403
    assert v.get("/api/people/export").status_code == 403


def test_readonly_api_key_cannot_write(env, monkeypatch):
    from api import apikey
    monkeypatch.setattr(apikey, "is_readonly_key", lambda u: u.get("auth_type") == "api_key")
    p = make(env)
    r = env("ed_key").patch(f"/api/people/{p['id']}", json={"org": "x"})
    assert r.status_code == 403
    assert env("ed_key").get("/api/people").json()["total"] == 1       # 读仍可
    assert env("ed_key").post("/api/people", json={"name": "z", "projects": ["A"]}).status_code == 403


def test_export_and_delete_admin_session_only(env):
    p = make(env)
    assert env("ed").get("/api/people/export").status_code == 403
    r = env("admin").get("/api/people/export")
    assert r.status_code == 200 and "13812345678" in r.text and "no-store" in r.headers["cache-control"]
    assert env("ed").delete(f"/api/people/{p['id']}?confirm=yes").status_code == 403
    assert env("admin").delete(f"/api/people/{p['id']}").status_code == 400      # 缺确认
    assert env("admin").delete(f"/api/people/{p['id']}?confirm=yes").status_code == 200
    assert env("admin").get(f"/api/people/{p['id']}").status_code == 404


def test_note_flow_and_status_flow(env):
    p = make(env)
    pid = p["id"]
    r = env("ed").post(f"/api/people/{pid}/notes",
                       json={"content": "上门送药", "noted_at": "2026-12-20",
                             "next_follow_at": "2027-01-10"})
    assert r.status_code == 200
    d = env("ed").get(f"/api/people/{pid}").json()
    assert d["last_contact_at"] == "2026-12-20" and d["notes"][0]["author_name"] == "小李"
    # 审计里没有互动内容
    c = psycopg.connect(DSN)
    with c.cursor() as cur:
        cur.execute("SELECT detail::text FROM audit_log WHERE action='people_note_add'")
        assert "上门送药" not in str(cur.fetchall())
    c.close()
    assert env("ed").post(f"/api/people/{pid}/status",
                          json={"status": "moved", "reason": "搬走"}).json()["status"] == "moved"
    assert env("ed").get("/api/people").json()["total"] == 0
    assert env("ed").get("/api/people", params={"status": "moved"}).json()["total"] == 1
    assert env("ed").post(f"/api/people/{pid}/status", json={"status": "bogus"}).status_code == 400


def test_import_upload_preview_and_commit(env):
    csv_bytes = "姓名,手机,楼栋\n赵阿姨,13811112222,1栋101\n钱大爷,13633334444,2栋202\n".encode()
    files = lambda: {"file": ("名单.csv", io.BytesIO(csv_bytes), "text/csv")}      # noqa: E731
    r = env("ed").post("/api/people/import", files=files(), data={"projects": "A"})
    assert r.status_code == 200 and r.json()["dry_run"] is True and r.json()["created"] == 2
    assert env("ed").get("/api/people").json()["total"] == 0
    r = env("ed").post("/api/people/import", files=files(),
                       data={"projects": "A", "dry_run": "false"})
    assert r.json()["created"] == 2
    assert env("ed").get("/api/people").json()["total"] == 2
    # API Key 不能导入
    assert env("ed_key").post("/api/people/import", files=files(),
                              data={"projects": "A", "dry_run": "false"}).status_code == 403
    # viewer 导入被挡
    r = env("vw").post("/api/people/import", files=files(), data={"projects": "A"})
    assert r.status_code == 403


def test_by_activity_and_stats(env):
    p = make(env)
    assert env("ed").post(f"/api/people/{p['id']}/activities",
                          json={"project": "A", "activity_dir": "01-义诊"}).status_code == 200
    r = env("vw").get("/api/people/by-activity", params={"project": "A", "activity": "01-义诊"})
    assert r.status_code == 200 and r.json()["items"][0]["name"] == "王建国"
    assert env("ed2").get("/api/people/by-activity",
                          params={"project": "A", "activity": "01-义诊"}).status_code == 403
    st = env("ed").get("/api/people/stats").json()
    assert st["active_total"] == 1 and st["by_category"]["resident"] == 1


def test_bad_project_rejected(env, monkeypatch):
    monkeypatch.undo()          # 还原真实 _canon_project
    r = env("admin").post("/api/people", json={"name": "新", "projects": ["不存在的项目xyz"]})
    assert r.status_code == 400
