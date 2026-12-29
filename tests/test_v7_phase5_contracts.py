"""v7 Phase 5 契约与可靠性测试：覆盖 P0-1 至 P3-7 全部 7 项改进。"""
from __future__ import annotations

import asyncio
import json as _json
import sqlite3
import time
import urllib.parse
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document

from api import deps, state as api_state
from api.app import app
from api.routes import v7_common, v7_projects
from engine.v7 import blob_store, db as v7_db, repo


class _Resp:
    def __init__(self, status: int, headers: list[tuple[bytes, bytes]], body: bytes):
        self.status_code = status
        self.headers = {k.decode("latin1").lower(): v.decode("latin1") for k, v in headers}
        self.content = body

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", "replace")

    def json(self):
        return _json.loads(self.text)


class _AsgiClient:
    def __init__(self, asgi_app):
        self.app = asgi_app

    def request(self, method: str, path: str, params=None, json=None, files=None, data=None):
        headers = [(b"host", b"testserver")]
        body = b""
        if json is not None:
            body = _json.dumps(json, ensure_ascii=False).encode("utf-8")
            headers.append((b"content-type", b"application/json"))
        elif files is not None or data is not None:
            boundary = "----swv7p5"
            parts: list[bytes] = []
            for k, v in (data or {}).items():
                parts.append(
                    f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode("utf-8")
                )
            file_items = files.items() if isinstance(files, dict) else (files or [])
            for k, val in file_items:
                fname, fcontent, ctype = val
                raw_b = fcontent.read() if hasattr(fcontent, "read") else bytes(fcontent)
                parts.append(
                    (
                        f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"; '
                        f'filename="{fname}"\r\nContent-Type: {ctype}\r\n\r\n'
                    ).encode("utf-8")
                    + raw_b
                    + b"\r\n"
                )
            parts.append(f"--{boundary}--\r\n".encode("utf-8"))
            body = b"".join(parts)
            headers.append((b"content-type", f"multipart/form-data; boundary={boundary}".encode("latin1")))

        qs = urllib.parse.urlencode(params or {})
        raw_path = urllib.parse.quote(path, safe="/:")
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": method.upper(),
            "scheme": "http",
            "path": path,
            "raw_path": raw_path.encode("latin1"),
            "query_string": qs.encode("latin1"),
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 5000),
            "server": ("testserver", 80),
        }
        out = {"status": 0, "headers": [], "body": b""}

        async def _run():
            sent = False
            hold = asyncio.Event()

            async def _receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                await hold.wait()
                return {"type": "http.disconnect"}

            async def _send(msg):
                if msg["type"] == "http.response.start":
                    out["status"] = msg["status"]
                    out["headers"] = msg["headers"]
                elif msg["type"] == "http.response.body":
                    out["body"] += msg.get("body", b"")

            await self.app(scope, _receive, _send)

        asyncio.run(_run())
        return _Resp(out["status"], out["headers"], out["body"])

    def get(self, path: str, **kw):
        return self.request("GET", path, **kw)

    def post(self, path: str, **kw):
        return self.request("POST", path, **kw)

    def patch(self, path: str, **kw):
        return self.request("PATCH", path, **kw)

    def put(self, path: str, **kw):
        return self.request("PUT", path, **kw)


def _docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


@pytest.fixture()
def v7_ctx(tmp_path: Path, monkeypatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setattr(v7_projects, "_EXPORT_JOBS_DIR", tmp_path / "export-jobs")
    v7_common.invalidate_v7_dashboard_cache()

    active_user = {
        "id": 1,
        "username": "admin_user",
        "role": "admin",
        "auth_type": "session",
        "projects": {},
    }

    def _override_db():
        yield conn

    def _override_user():
        return active_user

    app.dependency_overrides[deps.db] = _override_db
    app.dependency_overrides[deps.current_user] = _override_user
    try:
        yield _AsgiClient(app), conn, active_user, tmp_path
    finally:
        app.dependency_overrides.clear()
        v7_common.invalidate_v7_dashboard_cache()
        conn.close()


def test_p0_1_openapi_has_zero_untyped_v7_json_writes():
    spec = app.openapi()
    schemas = spec.get("components", {}).get("schemas", {})
    untyped: list[str] = []

    for path, methods in spec.get("paths", {}).items():
        if not path.startswith("/api/v7/"):
            continue
        for method, op in methods.items():
            if method.lower() not in ("post", "put", "patch"):
                continue
            rb = op.get("requestBody", {})
            json_ct = rb.get("content", {}).get("application/json")
            if not json_ct:
                continue
            sch = json_ct.get("schema", {})
            if "$ref" in sch:
                ref_name = sch["$ref"].rsplit("/", 1)[-1]
                sch = schemas.get(ref_name, {})
            if sch.get("type") == "object" and not sch.get("properties"):
                untyped.append(f"{method.upper()} {path}")
            elif sch.get("additionalProperties") is True:
                untyped.append(f"{method.upper()} {path} (additionalProperties:true)")

    assert untyped == [], f"仍存在未强类型化的 v7 JSON 写端点: {untyped}"


def test_p0_1_strict_validation_rejects_unknown_and_malformed_fields(v7_ctx):
    client, conn, _user, _tmp = v7_ctx

    # POST /projects 不允许静默忽略 occurred_date
    r_bad_proj = client.post("/api/v7/projects", json={"name": "测试项目", "occurred_date": "2026-06-01"})
    assert r_bad_proj.status_code == 422

    p = repo.create_project(conn, slug="P1", name="严格校验项目")
    u = repo.create_unit(conn, project_id=p["id"], title="活动一")
    uid = u["id"]

    # POST /inbox JSON 必须传 raw_text，传 text 返 422
    r_bad_inbox = client.post(f"/api/v7/units/{uid}/inbox", json={"text": "错误字段"})
    assert r_bad_inbox.status_code == 422

    # POST /notes 必须传 content，传旧字段 text 返 422
    r_bad_note = client.post(f"/api/v7/units/{uid}/notes", json={"text": "旧字段"})
    assert r_bad_note.status_code == 422

    # PUT /participants 空数组或缺少 person_id 返 422
    assert client.put(f"/api/v7/units/{uid}/participants", json={"items": []}).status_code == 422
    assert client.put(f"/api/v7/units/{uid}/participants", json={"items": [{"attended": True}]}).status_code == 422

    # 合法 payload 正常通过
    conn.execute("INSERT INTO people (id, name) VALUES (7, '赵阿姨')")
    conn.commit()
    r_ok_part = client.put(
        f"/api/v7/units/{uid}/participants",
        json={"items": [{"person_id": 7, "role": "participant", "attended": True, "note": "已签到"}]},
    )
    assert r_ok_part.status_code == 200
    assert len(r_ok_part.json()["participants"]) == 1


def test_p0_2_and_p1_3_pack_dry_run_and_selective_keys(v7_ctx, monkeypatch):
    client, conn, _user, tmp_path = v7_ctx
    p = repo.create_project(conn, slug="P2", name="预演测试项目", suite_id="益嘉仁")
    u = repo.create_unit(conn, project_id=p["id"], title="重阳茶话会", seq_no=1)
    uid = u["id"]

    # 先放一个 wps_edited 的 brief，验证 dry_run 能准确检出 lock_conflicts
    broot = tmp_path / "blobs"
    asset = blob_store.put_blob(
        conn,
        _docx_bytes(["人工精修简报"]),
        orig_filename="07-简报.docx",
        project_id=p["id"],
        unit_id=uid,
        blobs_root=broot,
    )
    repo.upsert_deliverable(
        conn,
        project_id=p["id"],
        unit_id=uid,
        deliverable_key="brief",
        current_asset_id=asset["id"],
        source="wps_edited",
    )

    llm_called = False

    def _boom_llm(*_a, **_kw):
        nonlocal llm_called
        llm_called = True
        raise AssertionError("dry_run 或 use_llm=False 不应调用 LLM")

    monkeypatch.setattr("engine.v7.pack_generator.default_llm_writer", _boom_llm)

    r_dry = client.post(
        f"/api/v7/units/{uid}/packs/post_pack",
        json={"dry_run": True, "keys": ["brief", "summary"], "use_llm": True},
    )
    assert r_dry.status_code == 200, r_dry.text
    d = r_dry.json()
    assert d["dry_run"] is True
    assert d["keys"] == ["brief", "summary"]
    assert "brief" in d["lock_conflicts"]
    assert "brief" not in d["llm_calls"]
    assert llm_called is False

    # 问题1：生成简报/总结前需有有效活动内容或活动照片
    repo.update_unit_facts(conn, uid, {"actual_count": 20})

    # 选择性生成 summary 且 use_llm=False -> 不调 LLM、不碰 brief
    r_run = client.post(
        f"/api/v7/units/{uid}/packs/post_pack",
        json={"keys": ["summary"], "use_llm": False, "de_ai": False},
    )
    assert r_run.status_code == 200, r_run.text
    assert llm_called is False
    gen_keys = [g["deliverable_key"] for g in r_run.json()["result"]["generated"]]
    assert set(gen_keys) <= {"summary"}
    assert repo.get_deliverable(conn, p["id"], "brief", unit_id=uid)["current_asset_id"] == asset["id"]


def test_p1_4_client_logs_rejects_api_key(v7_ctx):
    client, _conn, user_box, _tmp = v7_ctx
    user_box["auth_type"] = "api_key"
    r_key = client.get("/api/sw/client-logs")
    assert r_key.status_code == 403

    user_box["auth_type"] = "session"
    r_sess = client.get("/api/sw/client-logs")
    assert r_sess.status_code == 200


def test_p1_5_async_export_pack_job_lifecycle(v7_ctx, monkeypatch):
    client, conn, _user, tmp_path = v7_ctx
    p = repo.create_project(conn, slug="P5", name="异步导出项目")

    # 后台导出线程使用独立的临时 SQLite 文件连接
    job_db_path = tmp_path / "export_job.sqlite"
    job_conn = sqlite3.connect(str(job_db_path), check_same_thread=False)
    v7_db.init_sqlite_v7(job_conn)
    repo.create_project(
        job_conn,
        project_id=p["id"],
        slug=p["slug"],
        name=p["name"],
    )
    job_conn.commit()
    job_conn.close()

    def _fake_open_conn():
        c = sqlite3.connect(str(job_db_path), check_same_thread=False)
        return c, c.close

    monkeypatch.setattr(v7_projects, "_open_export_conn", _fake_open_conn)

    r_create = client.post(f"/api/v7/projects/{p['id']}/export-pack/jobs")
    assert r_create.status_code == 202, r_create.text
    job = r_create.json()
    jid = job["job_id"]

    status = ""
    for _ in range(50):
        r_poll = client.get(f"/api/v7/projects/{p['id']}/export-pack/jobs/{jid}")
        assert r_poll.status_code == 200
        status = r_poll.json()["status"]
        if status in ("ready", "failed"):
            break
        time.sleep(0.05)

    assert status == "ready", f"异步导出任务未完成: {r_poll.json()}"
    r_dl = client.get(f"/api/v7/projects/{p['id']}/export-pack/jobs/{jid}/download")
    assert r_dl.status_code == 200
    with zipfile.ZipFile(BytesIO(r_dl.content)) as zf:
        assert "00-项目材料完备度自评报告.md" in zf.namelist()


def test_p2_6_rollback_protects_wps_edited_and_audits(v7_ctx, monkeypatch):
    client, conn, _user, _tmp = v7_ctx
    p = repo.create_project(conn, slug="P6", name="回滚保护项目")
    u = repo.create_unit(conn, project_id=p["id"], title="中秋游园")
    uid = u["id"]

    audit_calls: list[dict] = []
    monkeypatch.setattr(
        "api.routes.v7_inbox_and_packs._audit_mod.audit",
        lambda _c, _uid, action, project="", target="", detail=None, **_kw: audit_calls.append(
            {"action": action, "project": project, "target": target, "detail": detail or {}}
        ),
    )

    r1 = client.post(
        f"/api/v7/units/{uid}/deliverables/brief/wps-sync",
        files={"file": ("07-简报.docx", _docx_bytes(["版本1"]), "application/octet-stream")},
    )
    assert r1.status_code == 200
    aid1 = r1.json()["asset"]["id"]
    sha1 = r1.json()["asset"]["sha256"]

    r2 = client.post(
        f"/api/v7/units/{uid}/deliverables/brief/wps-sync",
        files={"file": ("07-简报.docx", _docx_bytes(["版本2"]), "application/octet-stream")},
    )
    assert r2.status_code == 200
    sha2 = r2.json()["asset"]["sha256"]

    # 未传 force -> 409 WPS_LOCK_ROLLBACK 并带回当前 sha256
    r_block = client.post(f"/api/v7/units/{uid}/deliverables/brief/rollback")
    assert r_block.status_code == 409
    det = r_block.json()["detail"]
    assert det["code"] == "WPS_LOCK_ROLLBACK"
    assert det["current_sha256"] == sha2

    # 显式 force + reason -> 200 回滚并写入审计记录
    r_ok = client.post(
        f"/api/v7/units/{uid}/deliverables/brief/rollback",
        json={"force": True, "reason": "人工核对退回第一版"},
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["deliverable"]["current_asset_id"] == aid1
    assert r_ok.json()["rollback"]["from_sha256"] == sha2
    assert r_ok.json()["rollback"]["to_sha256"] == sha1
    rb_audits = [a for a in audit_calls if a["action"] == "v7_rollback_deliverable"]
    assert len(rb_audits) == 1
    assert rb_audits[0]["detail"]["reason"] == "人工核对退回第一版"
    assert rb_audits[0]["detail"]["from_sha256"] == sha2
    assert rb_audits[0]["detail"]["to_sha256"] == sha1


def test_p3_7_dashboard_cache_hit_and_invalidation(v7_ctx):
    client, _conn, _user, _tmp = v7_ctx

    d0 = client.get("/api/v7/dashboard")
    assert d0.status_code == 200
    assert d0.json()["summary"]["project_count"] == 0

    # 命中缓存（返回完全相同快照）
    d1 = client.get("/api/v7/dashboard")
    assert d1.status_code == 200
    assert d1.json()["summary"]["project_count"] == 0

    # 任意 v7 写操作立即失效缓存
    r_p = client.post("/api/v7/projects", json={"name": "缓存失效项目"})
    assert r_p.status_code == 200

    d2 = client.get("/api/v7/dashboard")
    assert d2.status_code == 200
    assert d2.json()["summary"]["project_count"] == 1


def test_put_aliases_for_harmony_facts_and_tags(v7_ctx):
    client, conn, _user, tmp = v7_ctx
    rp = client.post("/api/v7/projects", json={"name": "鸿蒙兼容项目"})
    assert rp.status_code == 200
    pid = rp.json()["id"]
    ru = client.post(f"/api/v7/projects/{pid}/units", json={"title": "现场测试活动", "unit_kind": "activity"})
    assert ru.status_code == 200
    uid = ru.json()["unit"]["id"]

    rf = client.put(f"/api/v7/units/{uid}/facts", json={"actual_count": 26, "location": "活动广场"})
    assert rf.status_code == 200
    assert rf.json()["facts"]["actual_count"] == 26
    assert rf.json()["facts"]["location"] == "活动广场"

    asset = blob_store.put_blob(
        conn, b"\xff\xd8\xff\xe0test", orig_filename="a.jpg", project_id=pid, unit_id=uid, blobs_root=tmp / "blobs"
    )
    rt = client.put(f"/api/v7/assets/{asset['id']}/tags", json={"matched_items": ["纯牛奶", "抽纸"]})
    assert rt.status_code == 200
    assert rt.json()["extracted_meta"]["matched_items"] == ["纯牛奶", "抽纸"]
