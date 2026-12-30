"""v7 活动目录（15 项归档清单《活动目录.docx》）生成、下载与导出包集成测试。"""
from __future__ import annotations

import asyncio
import json as _json
import sqlite3
import urllib.parse
import zipfile
from io import BytesIO
from pathlib import Path

import pytest
from docx import Document

from api import deps, state as api_state
from api.app import app
from engine.v7 import blob_store, catalog, db as v7_db, exporter, repo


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
            boundary = "----swv7cat"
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


def _extract_docx(raw: bytes) -> tuple[str, list[list[str]]]:
    doc = Document(BytesIO(raw))
    texts = [p.text for p in doc.paragraphs]
    for sec in doc.sections:
        texts.extend(p.text for p in sec.header.paragraphs)
    rows: list[list[str]] = []
    if doc.tables:
        for row in doc.tables[0].rows:
            rows.append([c.text.strip() for c in row.cells])
            texts.extend(c.text for c in row.cells)
    return "\n".join(texts), rows


def _make_catalog_template(path: Path) -> Path:
    doc = Document()
    doc.sections[0].header.paragraphs[0].text = "{{项目名称}}"
    doc.add_paragraph("{{活动名称}}管理")
    doc.add_paragraph("归档目录")
    doc.add_paragraph("项目编号：{{项目编号}}")
    tbl = doc.add_table(rows=16, cols=4)
    for ci, h in enumerate(["序号", "文档内容", "归档人", "备注"]):
        tbl.rows[0].cells[ci].text = h
    for it in catalog.CATALOG_ITEMS:
        r = tbl.rows[it["seq"]]
        r.cells[0].text = str(it["seq"])
        r.cells[1].text = it["name"]
        r.cells[2].text = "{{归档人}}"
        r.cells[3].text = it["default_remark"]
    doc.add_paragraph("项目社工：{{项目社工}}  项目负责人：{{项目负责人}}")
    doc.add_paragraph("{{年月日}}")
    doc.save(str(path))
    return path


@pytest.fixture()
def v7_client(tmp_path: Path, monkeypatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    monkeypatch.setattr(api_state, "ROOT", tmp_path)

    active_user = {
        "id": 1,
        "username": "admin_user",
        "real_name": "张管理员",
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
        conn.close()


def test_catalog_fallback_renders_15_items_and_na(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    v7_db.init_sqlite_v7(conn)
    broot = tmp_path / "blobs"
    proj = repo.create_project(
        conn,
        slug="P_CAT",
        name="社区治理测试项目",
        leader_name="李主任",
        worker_names="王社工",
        code_prefix="DEMO2026",
    )
    unit = repo.create_unit(
        conn,
        project_id=proj["id"],
        title="端午邻里茶话会",
        seq_no=1,
        code="DEMO2026-C-0001",
        na_deliverables=["reimbursement", "invoices"],
        initial_facts={"occurred_date": "2026-06-18"},
    )
    a_brief = blob_store.put_blob(
        conn, b"PK\x03\x04brief", orig_filename="07-简报.docx", project_id=proj["id"], unit_id=unit["id"], blobs_root=broot
    )
    repo.upsert_deliverable(conn, project_id=proj["id"], unit_id=unit["id"], deliverable_key="brief", current_asset_id=a_brief["id"])
    # 集合照片
    blob_store.put_blob(
        conn, b"\xff\xd8\xff\xe0photo", orig_filename="现场.jpg", project_id=proj["id"], unit_id=unit["id"], media_kind="photo", blobs_root=broot
    )

    raw, ctx = catalog.render_unit_catalog_docx(
        conn, unit["id"], template_resolver=lambda _s, _t: tmp_path / "missing.docx"
    )
    assert ctx["item_count"] == 15
    assert ctx["archived_count"] == 2  # brief + photos_activity
    text, rows = _extract_docx(raw)
    assert "端午邻里茶话会管理" in text
    assert "归档目录" in text
    assert "DEMO2026-C-0001" in text
    assert "王社工" in text and "李主任" in text
    assert "2026年6月18日" in text
    assert len(rows) == 16  # 1 表头 + 15 条目
    assert rows[10][3] == "电子档案"
    assert rows[11][3] == "电子档案"
    assert rows[12][3] == "电子档案（不适用）"
    assert rows[9][3] == "不适用"
    assert rows[15][1] == "其他"
    assert "{{" not in text
    conn.close()


def test_catalog_template_render_no_leftover_placeholders(tmp_path: Path):
    conn = sqlite3.connect(":memory:")
    v7_db.init_sqlite_v7(conn)
    proj = repo.create_project(conn, slug="P_TPL", name="模板项目", leader_name="陈督导", worker_names="赵社工")
    unit = repo.create_unit(
        conn,
        project_id=proj["id"],
        title="银龄手机课堂",
        seq_no=2,
        code="TPL-002",
        na_deliverables=["supervision"],
        initial_facts={"occurred_date": "2026-08-05"},
    )
    tpl_path = _make_catalog_template(tmp_path / "活动目录.docx")
    raw, ctx = catalog.render_unit_catalog_docx(
        conn, unit["id"], template_resolver=lambda _s, _t: tpl_path
    )
    text, rows = _extract_docx(raw)
    assert "{{" not in text and "}}" not in text
    assert "模板项目" in text
    assert "银龄手机课堂管理" in text
    assert "TPL-002" in text
    assert "赵社工" in text and "陈督导" in text
    assert "2026年8月5日" in text
    assert len(rows) == 16
    assert rows[8][3] == "不适用"
    assert ctx["item_count"] == 15
    conn.close()


def test_catalog_api_generate_download_rbac_and_wps_lock(v7_client):
    client, conn, active_user, tmp_path = v7_client
    broot = tmp_path / "blobs"
    proj = repo.create_project(
        conn,
        slug="P_API",
        name="接口测试项目",
        leader_name="周主任",
        worker_names="吴社工",
    )
    unit = repo.create_unit(
        conn,
        project_id=proj["id"],
        title="社区义诊日",
        seq_no=1,
        code="API-001",
        initial_facts={"occurred_date": "2026-09-10"},
    )
    uid = unit["id"]

    # 1. 未预先生成时 GET 直接只读返回有效 15 项 docx 且不写库
    r_get0 = client.get(f"/api/v7/units/{uid}/catalog")
    assert r_get0.status_code == 200
    assert "application/vnd.openxmlformats-officedocument.wordprocessingml.document" in r_get0.headers.get("content-type", "")
    assert "filename*=UTF-8''" in r_get0.headers.get("content-disposition", "")
    text0, rows0 = _extract_docx(r_get0.content)
    assert "社区义诊日管理" in text0 and "API-001" in text0 and len(rows0) == 16
    assert repo.get_deliverable(conn, proj["id"], "catalog", unit_id=uid) is None

    # 2. viewer 可 GET 下载，但 POST 返回 403
    active_user.update({"id": 2, "username": "viewer1", "role": "viewer", "projects": {proj["id"]: "read"}})
    assert client.get(f"/api/v7/units/{uid}/catalog").status_code == 200
    assert client.post(f"/api/v7/units/{uid}/catalog", json={}).status_code == 403

    # 3. 保密个案：未授权用户 GET/POST 均返 403
    case_unit = repo.create_unit(
        conn, project_id=proj["id"], title="保密个案A", unit_kind="case", case_owner_id=99
    )
    active_user.update({"id": 3, "username": "other_ed", "role": "editor", "projects": {proj["id"]: "write"}})
    assert client.get(f"/api/v7/units/{case_unit['id']}/catalog").status_code == 403
    assert client.post(f"/api/v7/units/{case_unit['id']}/catalog", json={}).status_code == 403

    # 4. 恢复 admin，测试 POST extra=forbid -> 422 与覆写参数
    active_user.update({"id": 1, "username": "admin_user", "role": "admin", "projects": {}})
    assert client.post(f"/api/v7/units/{uid}/catalog", json={"bad_field": 1}).status_code == 422

    r_gen = client.post(
        f"/api/v7/units/{uid}/catalog",
        json={
            "title": "重阳暖心义诊",
            "project_code": "OV-2026-99",
            "worker_names": "钱社工",
            "leader_name": "孙负责人",
            "archiver": "孙归档",
            "archive_date": "2026-10-20",
        },
    )
    assert r_gen.status_code == 200
    payload = r_gen.json()
    assert payload["ok"] is True and payload["filename"] == "活动目录.docx"
    assert payload["meta"]["item_count"] == 15
    assert payload["meta"]["archiver"] == "孙归档"
    assert payload["asset"] is not None

    # 5. GET 支持 ?refresh=true / ?archive_date=... / ?archiver=...
    r_ref = client.get(f"/api/v7/units/{uid}/catalog", params={"refresh": "true", "archive_date": "2026-12-01", "archiver": "临时归档人"})
    assert r_ref.status_code == 200
    ref_text, ref_rows = _extract_docx(r_ref.content)
    assert "2026年12月1日" in ref_text and ref_rows[1][2] == "临时归档人"

    # 6. WPS 精修保护锁：默认 409 WPS_LOCK_CONFLICT，force=true 可覆盖并留历史
    wps_bytes = b"PK\x03\x04wps-custom-catalog-docx"
    wps_asset = blob_store.put_blob(
        conn, wps_bytes, orig_filename="活动目录.docx", project_id=proj["id"], unit_id=uid, blobs_root=broot
    )
    repo.upsert_deliverable(
        conn, project_id=proj["id"], unit_id=uid, deliverable_key="catalog", current_asset_id=wps_asset["id"], source="wps_edited"
    )
    # GET 默认返回人工精修稿
    r_wps_get = client.get(f"/api/v7/units/{uid}/catalog")
    assert r_wps_get.status_code == 200 and r_wps_get.content == wps_bytes

    r_lock = client.post(f"/api/v7/units/{uid}/catalog", json={})
    assert r_lock.status_code == 409
    assert r_lock.json()["detail"]["code"] == "WPS_LOCK_CONFLICT"

    r_force = client.post(f"/api/v7/units/{uid}/catalog", json={"force": True})
    assert r_force.status_code == 200
    dlv = repo.get_deliverable(conn, proj["id"], "catalog", unit_id=uid)
    assert dlv["current_asset_id"] != wps_asset["id"]
    assert wps_asset["id"] in (dlv.get("history_asset_ids") or [])


def test_catalog_included_in_unit_and_project_export_zips(v7_client):
    client, conn, _user, tmp_path = v7_client
    broot = tmp_path / "blobs"
    proj = repo.create_project(conn, slug="P_ZIP", name="导出包测试项目", leader_name="冯主任", worker_names="蒋社工")
    u_auto = repo.create_unit(conn, project_id=proj["id"], title="自动目录活动", seq_no=1, code="ZIP-001", initial_facts={"occurred_date": "2026-05-01"})
    u_wps = repo.create_unit(conn, project_id=proj["id"], title="精修目录活动", seq_no=2, code="ZIP-002", initial_facts={"occurred_date": "2026-05-02"})
    u_na = repo.create_unit(conn, project_id=proj["id"], title="无目录活动", seq_no=3, na_deliverables=["catalog"], initial_facts={"occurred_date": "2026-05-03"})
    u_case = repo.create_unit(conn, project_id=proj["id"], title="个案单元", unit_kind="case", seq_no=4)

    wps_raw = b"PK\x03\x04custom-wps-catalog"
    a_wps = blob_store.put_blob(conn, wps_raw, orig_filename="活动目录.docx", project_id=proj["id"], unit_id=u_wps["id"], blobs_root=broot)
    repo.upsert_deliverable(conn, project_id=proj["id"], unit_id=u_wps["id"], deliverable_key="catalog", current_asset_id=a_wps["id"], source="wps_edited")

    # 单元 ZIP API：自动附带 活动目录.docx
    r_zip1 = client.get(f"/api/v7/units/{u_auto['id']}/export-zip")
    assert r_zip1.status_code == 200
    with zipfile.ZipFile(BytesIO(r_zip1.content)) as zf:
        cat_members = [n for n in zf.namelist() if n.endswith("/活动目录.docx")]
        assert len(cat_members) == 1
        cat_text, cat_rows = _extract_docx(zf.read(cat_members[0]))
        assert "自动目录活动管理" in cat_text and len(cat_rows) == 16

    # 已 WPS 精修：保留精修稿且不重复
    buf_wps = BytesIO()
    exporter.export_unit_zip(conn, u_wps["id"], buf_wps, blobs_root=broot)
    buf_wps.seek(0)
    with zipfile.ZipFile(buf_wps) as zf:
        cat_members = [n for n in zf.namelist() if n.endswith("/活动目录.docx")]
        assert len(cat_members) == 1
        assert zf.read(cat_members[0]) == wps_raw

    # 标记 na：跳过自动生成
    buf_na = BytesIO()
    exporter.export_unit_zip(conn, u_na["id"], buf_na, blobs_root=broot)
    buf_na.seek(0)
    with zipfile.ZipFile(buf_na) as zf:
        assert not [n for n in zf.namelist() if n.endswith("/活动目录.docx")]

    # 项目 ZIP：活动单元带目录，精修保留原稿，na 与个案不带目录
    buf_proj = BytesIO()
    exporter.export_project_zip(conn, proj["id"], buf_proj, blobs_root=broot)
    buf_proj.seek(0)
    with zipfile.ZipFile(buf_proj) as zf:
        names = zf.namelist()
        assert "活动/01-自动目录活动/活动目录.docx" in names
        assert "活动/02-精修目录活动/活动目录.docx" in names
        assert zf.read("活动/02-精修目录活动/活动目录.docx") == wps_raw
        assert "活动/03-无目录活动/活动目录.docx" not in names
        assert not any("个案单元" in n and n.endswith("活动目录.docx") for n in names)
