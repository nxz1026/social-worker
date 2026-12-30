"""E2E 实测审计问题全量回归测试（P1-1~3 / P2-1~3 / P3-2~4）。"""
from __future__ import annotations

import asyncio
import json as _json
import os
import sqlite3
import urllib.parse
from io import BytesIO
from pathlib import Path

os.environ.setdefault("SOCIALWORK_DB_DSN", "postgresql://localhost/test")

import pytest
from docx import Document

from api import deps, state as api_state
from api.app import app
from api.routes import kb as kb_routes, people as people_routes, v7_common
from engine import project_fields
from engine.v7 import blob_store, db as v7_db, inbox_pipeline, ledger, repo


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

    def request(self, method: str, path: str, params=None, json=None):
        headers = [(b"host", b"testserver")]
        body = b""
        if json is not None:
            body = _json.dumps(json, ensure_ascii=False).encode("utf-8")
            headers.append((b"content-type", b"application/json"))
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

            async def _receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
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

    def delete(self, path: str, **kw):
        return self.request("DELETE", path, **kw)


def _docx_bytes(lines: list[str]) -> bytes:
    doc = Document()
    for ln in lines:
        doc.add_paragraph(ln)
    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------------------
# P1-1: 申报书预算科目解析（含 8 列合并偏移行）+ 活账本科目超预算 warnings
# ---------------------------------------------------------------------------

def test_extract_budget_lines_and_ledger_over_budget_warnings():
    md_7col = """
| 项目名称 | 测试社区项目 |
| 立项社区保障资金（发包金额） | 50000元 |
| 实际社区保障资金（报价金额） | 49000元 |
| 活动 | 费用类别 | 标准 | 数量 | 金额（元） | 合计(元) | 明细说明 |
| --- | --- | --- | --- | --- | --- | --- |
| （1）业务活动支出 | | | | | | |
| 启动仪式 | 广告物资费 | 1000元/次 | 1次 | 1000 | 3000 | 横幅 |
| 启动仪式 | 活动物资费 | 2000元/次 | 1次 | 2000 | 3000 | 茶歇 |
| 网格培训 | 主题课程 | 广告物资 | 100元/次 | 3次 | 300 | 3000 | 宣传 |
| 网格培训 | 主题课程 | 物料费 | 600元/次 | 3次 | 1800 | 3000 | 物资 |
| 网格培训 | 主题课程 | 教练劳务费 | 300元/次 | 3次 | 900 | 3000 | 讲师 |
| （2）人员劳务支出 | | | | | | |
| 人员劳务费用 | 项目负责人 | 5000元/月 | 8月 | 40000 | 40000 | 工资 |
| （3）管理费及税费 | | | | | | |
| 管理费 | / | / | -- | -- | 2400 | 管理成本 |
| 税费 | / | / | -- | -- | 600 | 税费 |
| 预算合计 | 49000 元 | | | | | |
"""
    parsed, _warns = project_fields.markdown_to_project(md_7col)
    blines = parsed["budget_lines"]
    by_cat = {b["category"]: b["planned_amount"] for b in blines}
    assert by_cat == {
        "广告宣传费": 1300.0,
        "活动物资费": 3800.0,
        "劳务费": 900.0,
        "人员薪酬": 40000.0,
        "管理费": 2400.0,
        "税费": 600.0,
    }
    assert sum(by_cat.values()) == 49000.0

    # 活账本：有预算超支 & 无预算支出都要进 warnings
    conn = sqlite3.connect(":memory:")
    v7_db.init_sqlite_v7(conn)
    proj = repo.create_project(conn, slug="P_LED", name="活账本告警测试", total_budget=10000.0)
    repo.replace_budget_lines(conn, proj["id"], [{"category": "广告宣传费", "planned_amount": 500.0}])
    unit = repo.create_unit(conn, project_id=proj["id"], title="测试活动", seq_no=1)
    repo.add_unit_expense(conn, unit["id"], "横幅", budget_category="广告宣传费", amount=800.0)
    repo.add_unit_expense(conn, unit["id"], "矿泉水", budget_category="活动物资费", amount=200.0)
    led = ledger.project_ledger(conn, proj["id"])
    assert any("广告宣传费" in w and "超出科目预算" in w for w in led["warnings"])
    assert any("活动物资费" in w and "尚未登记科目预算" in w for w in led["warnings"])
    conn.close()


# ---------------------------------------------------------------------------
# P1-2: POST /api/materials/ai-tone/rewrite-docx 不再 500 + WPS 精修锁
# ---------------------------------------------------------------------------

def test_ai_tone_rewrite_docx_succeeds_and_respects_wps_lock(tmp_path: Path, monkeypatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setenv("SW_ENABLE_AI_TONE", "1")
    broot = tmp_path / "blobs"

    proj = repo.create_project(conn, slug="P_AT", name="润色测试项目")
    unit = repo.create_unit(conn, project_id=proj["id"], title="测试活动", seq_no=1)
    raw = _docx_bytes(["赋能基层治理，全面提升居民获得感。"])
    asset = blob_store.put_blob(
        conn, raw, orig_filename="07-简报.docx", project_id=proj["id"], unit_id=unit["id"], blobs_root=broot
    )
    repo.upsert_deliverable(
        conn, project_id=proj["id"], unit_id=unit["id"], deliverable_key="brief", current_asset_id=asset["id"], source="generated"
    )

    from api.routes import ai_tone as ai_tone_route

    def _fake_rewrite_docx(path: Path, doc_type: str, backup: bool = False, enforce_facts: bool = True):
        path.write_bytes(_docx_bytes(["我们组织居民一起讨论了社区治理问题。"]))
        return {"ok": True, "changed": True, "rewritten_paragraphs": 1}

    monkeypatch.setattr(ai_tone_route._ai_tone, "rewrite_docx_in_place", _fake_rewrite_docx)

    active_user = {"id": 1, "username": "admin_user", "role": "admin", "auth_type": "session", "projects": {}}
    app.dependency_overrides[deps.db] = lambda: (yield conn)
    app.dependency_overrides[deps.current_user] = lambda: active_user
    try:
        client = _AsgiClient(app)
        r = client.post(
            "/api/materials/ai-tone/rewrite-docx",
            json={"unit_id": unit["id"], "deliverable_key": "brief", "doc_type": "brief"},
        )
        assert r.status_code == 200, r.text
        new_aid = r.json()["asset_id"]
        assert new_aid != asset["id"]
        dlv = repo.get_deliverable(conn, proj["id"], "brief", unit_id=unit["id"])
        assert dlv["current_asset_id"] == new_aid
        assert asset["id"] in dlv["history_asset_ids"]

        # WPS 精修锁默认 409，force=true 可覆盖
        repo.upsert_deliverable(
            conn, project_id=proj["id"], unit_id=unit["id"], deliverable_key="brief", current_asset_id=new_aid, source="wps_edited"
        )
        r_lock = client.post(
            "/api/materials/ai-tone/rewrite-docx",
            json={"unit_id": unit["id"], "deliverable_key": "brief", "doc_type": "brief"},
        )
        assert r_lock.status_code == 409
        assert r_lock.json()["detail"]["code"] == "WPS_LOCK_CONFLICT"
        r_force = client.post(
            "/api/materials/ai-tone/rewrite-docx",
            json={"unit_id": unit["id"], "deliverable_key": "brief", "doc_type": "brief", "force": True},
        )
        assert r_force.status_code == 200
    finally:
        app.dependency_overrides.clear()
        conn.close()


# ---------------------------------------------------------------------------
# P1-3 & P2-2: OpenAPI 200 响应 MIME 契约校验
# ---------------------------------------------------------------------------

def test_openapi_non_json_mime_types():
    schema = app.openapi()
    paths = schema["paths"]
    checks = {
        ("post", "/api/v7/projects/{project_id}/reports/generate"): (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        ),
        ("get", "/api/v7/projects/{project_id}/export-pack/jobs/{job_id}/download"): ("application/zip",),
        ("get", "/api/v7/units/{unit_id}/export-zip"): ("application/zip",),
        ("get", "/api/v7/units/{unit_id}/catalog"): (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ),
        ("get", "/api/v7/ppt/jobs/{job_id}/download"): (
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        ),
        ("get", "/api/v7/assets/{asset_id}/download"): ("application/octet-stream",),
        ("get", "/api/v7/assets/{asset_id}/preview"): ("application/pdf", "image/jpeg", "image/png"),
        ("get", "/api/v7/calendar/{token}.ics"): ("text/calendar",),
        ("get", "/api/public/api-doc.md"): ("text/markdown",),
        ("get", "/api/public/skill.md"): ("text/markdown",),
        ("get", "/api/sw/skill"): ("text/markdown",),
        ("get", "/api/public/desktop/download/{filename}"): ("application/octet-stream",),
        ("get", "/api/people/export"): ("text/csv",),
    }
    for (method, path), expected_mimes in checks.items():
        content = ((paths.get(path, {}).get(method, {}).get("responses", {}).get("200", {}).get("content", {})) or {})
        assert "application/json" not in content, f"{method.upper()} {path} still advertises application/json"
        for em in expected_mimes:
            assert em in content, f"{method.upper()} {path} missing {em}, got {list(content.keys())}"

    att = paths["/api/v7/units/{unit_id}/attendance-matrix"]["get"]["responses"]["200"]["content"]
    assert "application/json" in att
    assert "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" in att


# ---------------------------------------------------------------------------
# P2-1: KB 检索大小写不敏感 + 多词 + manifest 融合 + stats 合并 + reason
# ---------------------------------------------------------------------------

def test_kb_search_fusion_and_stats(tmp_path: Path, monkeypatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS kb_documents (
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            category TEXT NOT NULL DEFAULT '其他',
            source_kind TEXT NOT NULL DEFAULT 'shared',
            project_id TEXT,
            unit_id TEXT,
            asset_id TEXT,
            filename TEXT NOT NULL DEFAULT '',
            content_text TEXT NOT NULL DEFAULT '',
            summary TEXT NOT NULL DEFAULT '',
            uploaded_by TEXT NOT NULL DEFAULT '',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            updated_at TEXT DEFAULT CURRENT_TIMESTAMP
        )
        """
    )
    conn.execute(
        "INSERT INTO kb_documents (id, title, category, content_text, summary) VALUES (?, ?, ?, ?, ?)",
        ("kbd_1", "消防演练指引", "政策法规", "社区消防安全演练与灭火器操作规范 AlphaGuide", "消防演练规范"),
    )
    conn.commit()

    md_dir = tmp_path / "projects" / "共享参考资料" / "行业资讯"
    md_dir.mkdir(parents=True)
    md_file = md_dir / "old_doc.md"
    md_file.write_text("# 消防安全历史资料\n黄仁勋在大会谈到社区消防与 AI 结合。", encoding="utf-8")
    (tmp_path / "state").mkdir(parents=True, exist_ok=True)
    (tmp_path / "state" / "manifest.yaml").write_text(
        f"""
files:
  tok_old:
    project: 共享参考资料
    name: 历史共享资料
    category: 行业资讯
    md: {md_file.relative_to(tmp_path).as_posix()}
""".strip(),
        encoding="utf-8",
    )
    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setattr(kb_routes, "ROOT", tmp_path)

    user = {"id": 1, "username": "admin_user", "role": "admin", "auth_type": "session", "projects": {}}
    # 大小写不敏感 + 多词 + 融合 manifest
    res = kb_routes.kb_search("消防 alphaguide", limit=10, user=user, conn=conn)
    assert res["backend"] == "pg_index" and res["degraded"] is False and res["reason"] == ""
    titles = [it["title"] for it in res["items"]]
    assert "消防演练指引" in titles
    assert "历史共享资料" in titles

    # stats 合并 PG 与 manifest
    st = kb_routes.kb_stats(user=user, conn=conn)
    assert st["total"] == 2

    # 无命中时回退并透传 reason
    miss = kb_routes.kb_search("绝对不存在的关键词XYZ", limit=10, user=user, conn=conn)
    assert miss["items"] == []
    assert "reason" in miss and isinstance(miss["reason"], str) and len(miss["reason"]) > 0
    conn.close()


# ---------------------------------------------------------------------------
# P2-3: content_disposition ASCII 回退名可读
# ---------------------------------------------------------------------------

def test_content_disposition_ascii_fallback():
    h1 = v7_common.content_disposition("05-实操技能培训-第一期.zip")
    assert 'filename="download-05.zip"' in h1
    assert "filename*=UTF-8''" in h1

    h2 = v7_common.content_disposition("活动目录.docx")
    assert 'filename="download.docx"' in h2

    h3 = v7_common.content_disposition("report-v2.pdf", inline=True)
    assert h3.startswith('inline; filename="report-v2.pdf"')


# ---------------------------------------------------------------------------
# P3-2: 纯文本速记分类为 text_note
# ---------------------------------------------------------------------------

def test_inbox_plain_text_detected_as_text_note(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    v7_db.init_sqlite_v7(conn)
    proj = repo.create_project(conn, slug="P_TXT", name="速记测试")
    unit = repo.create_unit(conn, project_id=proj["id"], title="测试活动", seq_no=1)
    item = inbox_pipeline.ingest_inbox_item(
        conn, project_id=proj["id"], unit_id=unit["id"], raw_text="实到 22 人，现场秩序良好", blobs_root=tmp_path / "blobs"
    )
    assert item["detected_kind"] == "text_note"
    conn.close()


# ---------------------------------------------------------------------------
# P3-3: DELETE /api/people/{person_id}/notes/{note_id}
# ---------------------------------------------------------------------------

def test_people_note_delete_engine_and_route():
    from engine import people as _people

    class _FakeCursor:
        def __init__(self, row=None):
            self._row = row

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def execute(self, sql, params=()):
            self.sql = sql
            self.params = params

        def fetchone(self):
            return self._row

    class _FakeConn:
        def __init__(self, note_row):
            self.note_row = note_row
            self.deleted = []

        def cursor(self, *a, **kw):
            outer = self

            class _C(_FakeCursor):
                def execute(self, sql, params=()):
                    if "DELETE FROM person_notes" in sql:
                        outer.deleted.append(params)
                    super().execute(sql, params)

                def fetchone(self):
                    if "FROM person_notes" in self.sql:
                        return outer.note_row
                    return None

            return _C()

        def transaction(self):
            import contextlib

            return contextlib.nullcontext()

        def commit(self):
            pass

        def rollback(self):
            pass

    import engine.people.relations as rel_mod

    orig_get = rel_mod.get_person_row
    try:
        rel_mod.get_person_row = lambda conn, actor, pid: ({"id": pid, "status": "active"}, ["P1"])
        admin = _people.Actor(user_id=1, role="admin", read_projects={"P1"}, write_projects={"P1"})
        other = _people.Actor(user_id=2, role="editor", read_projects={"P1"}, write_projects={"P1"})

        # 正常删除（作者本人 / admin）
        c_ok = _FakeConn({"author_id": 2})
        out = _people.delete_note(c_ok, other, 9, 101)
        assert out == {"ok": True, "deleted": 101, "person_id": 9}
        assert c_ok.deleted == [(101, 9)]

        # 非作者普通用户 -> 403
        c_forbid = _FakeConn({"author_id": 99})
        with pytest.raises(_people.PeopleError) as exc:
            _people.delete_note(c_forbid, other, 9, 101)
        assert exc.value.status == 403

        # admin 可删他人
        c_adm = _FakeConn({"author_id": 99})
        assert _people.delete_note(c_adm, admin, 9, 101)["ok"] is True

        # 不存在 -> 404
        with pytest.raises(_people.PeopleError) as exc404:
            _people.delete_note(_FakeConn(None), admin, 9, 999)
        assert exc404.value.status == 404

        # 已合并 -> 409
        rel_mod.get_person_row = lambda conn, actor, pid: ({"id": pid, "status": "merged"}, ["P1"])
        with pytest.raises(_people.PeopleError) as exc409:
            _people.delete_note(_FakeConn({"author_id": 1}), admin, 9, 101)
        assert exc409.value.status == 409
    finally:
        rel_mod.get_person_row = orig_get

    # 确认路由已注册 DELETE 方法
    paths = app.openapi()["paths"]
    assert "delete" in paths.get("/api/people/{person_id}/notes/{note_id}", {})


# ---------------------------------------------------------------------------
# P3-4: 软删与恢复 group 单元级联派生 group_session 子单元
# ---------------------------------------------------------------------------

def test_group_soft_delete_and_restore_cascades_sessions():
    from engine.v7 import series_and_case

    conn = sqlite3.connect(":memory:")
    v7_db.init_sqlite_v7(conn)
    proj = repo.create_project(conn, slug="P_GRP", name="小组级联测试")
    created = series_and_case.create_group_with_sessions(conn, project_id=proj["id"], title="测试小组", session_count=3)
    gid = created["group"]["id"]
    sids = [s["id"] for s in created["sessions"]]
    assert len(repo.list_units(conn, proj["id"])) == 4

    # 先单独软删第 1 节，再软删父小组；恢复父小组时不得误恢复此前单独删除的第 1 节
    repo.soft_delete_unit(conn, sids[0])
    assert len(repo.list_units(conn, proj["id"])) == 3

    repo.soft_delete_unit(conn, gid)
    assert repo.list_units(conn, proj["id"]) == []

    repo.restore_unit(conn, gid)
    alive_ids = {u["id"] for u in repo.list_units(conn, proj["id"])}
    assert alive_ids == {gid, sids[1], sids[2]}
    assert sids[0] not in alive_ids
    conn.close()
