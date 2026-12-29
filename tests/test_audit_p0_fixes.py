"""审计 P0/P1 安全与质量修复回归测试集。"""
from __future__ import annotations

import base64
import io
import json
import socket
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api import deps, settings as api_settings, state as api_state
from api.routes import (
    client_ops,
    kb,
    v7_assets,
    v7_calendar,
    v7_inbox_and_packs,
    v7_ppt,
    v7_projects,
    v7_units,
)
from engine import image_gen, suites, url_guard
from engine.v7 import blob_store, db as v7_db, ppt_jobs, repo

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _make_v7_app(conn, user_box: dict):
    app = FastAPI()
    for r in (
        v7_projects.router,
        v7_units.router,
        v7_assets.router,
        v7_inbox_and_packs.router,
        v7_ppt.router,
        v7_calendar.router,
        kb.router,
    ):
        app.include_router(r)
    app.dependency_overrides[deps.current_user] = lambda: user_box
    app.dependency_overrides[deps.db] = lambda: conn
    return TestClient(app)


def test_confidential_case_isolation_across_endpoints(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setattr(v7_projects, "_EXPORT_JOBS_DIR", tmp_path / "export-jobs")
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)

    proj = repo.create_project(conn, slug="CASEP", name="个案隔离测试项目")
    act = repo.create_unit(conn, project_id=proj["id"], title="公开社区活动", unit_kind="activity")
    case = repo.create_unit(
        conn,
        project_id=proj["id"],
        title="隐私个案档案",
        unit_kind="case",
        case_owner_id=101,
        case_pseudonym="案主A",
    )
    repo.add_unit_expense(conn, case["id"], "保密帮扶支出", amount=88.0)
    asset = blob_store.put_blob(
        conn,
        b"secret-case-content",
        orig_filename="case-plan.docx",
        project_id=proj["id"],
        unit_id=case["id"],
        blobs_root=tmp_path / "blobs",
    )
    repo.upsert_deliverable(
        conn,
        project_id=proj["id"],
        unit_id=case["id"],
        deliverable_key="case_intake",
        current_asset_id=asset["id"],
    )

    # 同项目非责任社工（editor id=202）
    other_editor = {
        "id": 202,
        "username": "editor2",
        "role": "editor",
        "projects": {proj["slug"]: "write"},
    }
    client = _make_v7_app(conn, other_editor)

    # 列表与聚合均过滤掉他人保密个案
    r_list = client.get(f"/api/v7/projects/{proj['id']}/units")
    assert r_list.status_code == 200
    assert [u["id"] for u in r_list.json()["items"]] == [act["id"]]

    r_dash = client.get("/api/v7/dashboard")
    assert r_dash.status_code == 200
    assert all("隐私个案" not in t["title"] for t in r_dash.json()["todos"])
    assert all(u["id"] != case["id"] for u in r_dash.json()["recent_units"])

    r_proj = client.get(f"/api/v7/projects/{proj['id']}")
    assert r_proj.status_code == 200
    assert [u["id"] for u in r_proj.json()["units"]] == [act["id"]]

    r_exp = client.get(f"/api/v7/projects/{proj['id']}/expenses")
    assert r_exp.status_code == 200
    assert all(it.get("unit_id") != case["id"] for it in r_exp.json()["items"])

    # 直接访问 / 修改 / 下载 / 导出 / 沉淀到公共知识库均返回 403
    assert client.get(f"/api/v7/units/{case['id']}").status_code == 403
    assert client.patch(f"/api/v7/units/{case['id']}/facts", json={"location": "x"}).status_code == 403
    assert client.get(f"/api/v7/assets/{asset['id']}/download").status_code == 403
    assert client.post(
        "/api/kb/public/from-deliverable",
        json={"unit_id": case["id"], "deliverable_key": "case_intake"},
    ).status_code == 403
    assert client.post(
        f"/api/v7/projects/{proj['id']}/export-pack/jobs",
        json={"unit_ids": [case["id"]]},
    ).status_code == 403

    # 责任社工本人仍可访问，但仍禁止发布个案到公共知识库
    owner_user = {
        "id": 101,
        "username": "owner1",
        "role": "editor",
        "projects": {proj["slug"]: "write"},
    }
    owner_client = _make_v7_app(conn, owner_user)
    assert owner_client.get(f"/api/v7/units/{case['id']}").status_code == 200
    assert owner_client.post(
        "/api/kb/public/from-deliverable",
        json={"unit_id": case["id"], "deliverable_key": "case_intake"},
    ).status_code == 403


def test_ppt_deck_spec_idor_slide_cap_and_readonly_ai(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setenv("SW_ENABLE_PPT", "1")
    monkeypatch.setattr(ppt_jobs, "submit_ppt_job", lambda **kw: {"job_id": "ok_job", "status": "running"})

    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    p1 = repo.create_project(conn, slug="P1", name="项目1")
    p2 = repo.create_project(conn, slug="P2", name="项目2")
    a2 = blob_store.put_blob(
        conn, _PNG_1X1, orig_filename="secret.png", project_id=p2["id"], blobs_root=tmp_path / "blobs"
    )

    user = {"id": 10, "username": "u1", "role": "editor", "projects": {"P1": "write"}}
    client = _make_v7_app(conn, user)

    # 跨项目 blob_rel_path IDOR -> 403
    r_idor = client.post(
        f"/api/v7/projects/{p1['id']}/ppt/jobs",
        json={"deck_spec": {"title": "t", "slides": [{"layout": "cover", "photo": {"blob_rel_path": a2["blob_rel_path"]}}]}},
    )
    assert r_idor.status_code == 403

    # docx_member 路径穿越 -> 400
    r_trav = client.post(
        f"/api/v7/projects/{p1['id']}/ppt/jobs",
        json={"deck_spec": {"title": "t", "slides": [{"layout": "cover", "docx_member": "../secret.xml"}]}},
    )
    assert r_trav.status_code == 400

    # 超过 60 页 -> 400
    r_cap = client.post(
        f"/api/v7/projects/{p1['id']}/ppt/jobs",
        json={"deck_spec": {"title": "t", "slides": [{"layout": "cover"} for _ in range(61)]}},
    )
    assert r_cap.status_code == 400

    # 只读 Key 禁止调用 use_llm / ai_cover_image -> 403
    ro_user = {
        "id": 10,
        "username": "u1",
        "role": "editor",
        "projects": {"P1": "write"},
        "auth_type": "api_key",
        "scopes": ["readonly"],
    }
    ro_client = _make_v7_app(conn, ro_user)
    assert ro_client.post(f"/api/v7/projects/{p1['id']}/ppt/jobs", json={"use_llm": True}).status_code == 403
    assert ro_client.post(f"/api/v7/projects/{p1['id']}/ppt/jobs", json={"ai_cover_image": True}).status_code == 403


def test_calendar_people_scoping_and_ics_no_store(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    conn.executescript(
        """
        DROP TABLE IF EXISTS people;
        CREATE TABLE people (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'active',
            next_follow_at TEXT
        );
        CREATE TABLE person_projects (
            person_id INTEGER NOT NULL,
            project TEXT NOT NULL
        );
        CREATE TABLE users (
            id INTEGER PRIMARY KEY,
            username TEXT NOT NULL,
            role TEXT NOT NULL,
            enabled INTEGER NOT NULL DEFAULT 1
        );
        INSERT INTO users (id, username, role, enabled) VALUES (2, 'ed', 'editor', 1);
        INSERT INTO people (id, name, status, next_follow_at) VALUES
            (1, '公共库居民', 'active', '2026-12-20'),
            (2, '授权项目居民', 'active', '2026-12-21'),
            (3, '其他项目居民', 'active', '2026-12-22'),
            (4, '已搬离居民', 'moved', '2026-12-23');
        INSERT INTO person_projects (person_id, project) VALUES (2, 'ALLOWP'), (3, 'OTHERP');
        """
    )
    repo.create_project(conn, slug="ALLOWP", name="允许项目")
    user = {"id": 2, "username": "ed", "role": "editor", "projects": {"ALLOWP": "read"}}
    client = _make_v7_app(conn, user)

    res = client.get("/api/v7/calendar?date_start=2026-12-01&date_end=2026-12-31")
    assert res.status_code == 200
    titles = [it["title"] for it in res.json()["items"]]
    assert "回访：公共库居民" in titles
    assert "回访：授权项目居民" in titles
    assert "回访：其他项目居民" not in titles
    assert "回访：已搬离居民" not in titles

    tok = v7_calendar._sign_ics_token(2)
    monkeypatch.setattr(v7_calendar._auth_mod, "user_projects", lambda _c, _uid, _role: {"ALLOWP": "read"})
    ics_resp = client.get(f"/api/v7/calendar/{tok}.ics")
    assert ics_resp.status_code == 200
    assert ics_resp.headers.get("cache-control") == "private, no-store"
    assert "其他项目居民" not in ics_resp.text


def test_url_guard_and_image_gen_ssrf_port_and_redirect(monkeypatch):
    # 直接 IP 或 DNS 解析到 link-local 元数据地址，即使 allow_local=True 也必须拦截
    with pytest.raises(url_guard.UnsafeUrlError):
        url_guard.validate_outbound_url("http://169.254.169.254/latest/meta-data/", allow_local=True)

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, type=0: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("169.254.169.254", 80))],
    )
    with pytest.raises(url_guard.UnsafeUrlError):
        url_guard.validate_outbound_url("http://meta.internal/latest", allow_local=True)

    # _origin_of 严格区分端口（不同端口不算同源）
    assert image_gen._origin_of("http://127.0.0.1:4001/v1") != image_gen._origin_of("http://127.0.0.1:9000/v1")
    assert image_gen._origin_of("https://example.com/v1") == image_gen._origin_of("https://example.com:443/v1")

    # 302 重定向必须被 safe_urlopen 拒绝
    monkeypatch.setenv("IMAGE_GEN_BASE_URL", "http://127.0.0.1:19999/v1")
    monkeypatch.setenv("IMAGE_GEN_MODEL", "m")
    monkeypatch.setenv("IMAGE_GEN_API_KEY", "k")

    def _raise_redirect(req, timeout=0, allow_local=False):
        raise urllib.error.HTTPError(req.full_url, 302, "已禁止外部模型接口重定向", None, io.BytesIO(b"redir"))

    monkeypatch.setattr(image_gen, "safe_urlopen", _raise_redirect)
    with pytest.raises(image_gen.ImageGenError, match="302"):
        image_gen.generate_image("测试重定向拦截")


def test_suites_prefix_strip_and_bool_int_rejection(tmp_path: Path):
    sdir = tmp_path / "suiteA"
    sdir.mkdir()
    (sdir / "01-简报.docx").write_bytes(b"docx")
    found = suites.find_template("简报", suite="suiteA", library_dir=tmp_path)
    assert found.name == "01-简报.docx"

    errs = suites.validate_suite_config({"version": True, "extended_plan_rows": {"01计划书": {"环节": True}}})
    assert len(errs) == 2

    # library_dir 不存在且无默认目录时不报 AttributeError
    assert suites.list_template_suites(tmp_path / "missing") == []


def test_ppt_jobs_cleanup_does_not_mutate_store_ttl(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("SW_PPT_JOBS_DIR", str(tmp_path))
    orig_ttl = ppt_jobs._STORE._ttl_sec
    ppt_jobs._cleanup_expired_jobs(max_age_days=1)
    assert ppt_jobs._STORE._ttl_sec == orig_ttl


def test_repo_dynamic_update_guards_and_upsert_preserves_wps_edited():
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    proj = repo.create_project(conn, slug="RP1", name="仓库守卫测试")
    unit = repo.create_unit(conn, project_id=proj["id"], title="测试活动")

    with pytest.raises(ValueError, match="不允许动态更新表"):
        repo._dynamic_update(conn, "users", {"id": 1}, ("name",), {"name": "x"})
    with pytest.raises(ValueError, match="where"):
        repo._dynamic_update(conn, "v7_projects", {}, ("name",), {"name": "x"})

    # partial update 不得覆盖 wps_edited / review_status
    repo.upsert_deliverable(
        conn,
        project_id=proj["id"],
        unit_id=unit["id"],
        deliverable_key="brief",
        source="wps_edited",
        review_status="approved",
    )
    updated = repo.upsert_deliverable(
        conn,
        project_id=proj["id"],
        unit_id=unit["id"],
        deliverable_key="brief",
        based_on_facts_rev=3,
    )
    assert updated["source"] == "wps_edited"
    assert updated["review_status"] == "approved"


def test_client_ops_events_table_ddl_has_read_at():
    executed: list[str] = []

    class _FakeCur:
        def execute(self, sql, params=None):
            executed.append(str(sql))

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class _FakeConn:
        def cursor(self):
            return _FakeCur()

        def commit(self):
            pass

    client_ops.reset_memory_store()
    client_ops._ensure_events_table(_FakeConn())
    joined = "\n".join(executed).lower()
    assert "read_at" in joined
    assert "alter table desktop_events add column if not exists read_at timestamptz" in joined


def test_settings_cors_empty_list_and_mixed_wildcard(tmp_path: Path, monkeypatch):
    cfg = tmp_path / "api.yaml"
    cfg.write_text(
        yaml.safe_dump({
            "db": {"dsn": "sqlite:///:memory:"},
            "server": {"cors_origins": []},
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("SOCIAL_WORK_ENV", "development")
    monkeypatch.delenv("SOCIAL_WORK_ALLOW_WILDCARD_CORS", raising=False)
    monkeypatch.delenv("SOCIALWORK_DB_DSN", raising=False)
    s = api_settings.load(cfg)
    assert s.cors_origins == []

    cfg.write_text(
        yaml.safe_dump({
            "db": {"dsn": "sqlite:///:memory:"},
            "server": {"cors_origins": ["*", "https://example.com"]},
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("SOCIAL_WORK_ENV", "production")
    with pytest.raises(RuntimeError, match="CORS"):
        api_settings.load(cfg)
