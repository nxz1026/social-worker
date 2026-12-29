"""v7 Phase 4 集成测试：/api/v7/* 全套路由、RBAC 隔离、WPS 冲突保护、督导流转与 Copilot 事实卡工具。"""
from __future__ import annotations

import asyncio
import json as _json
import sqlite3
import urllib.parse
import zipfile
from io import BytesIO
from pathlib import Path

import openpyxl
import pytest
from docx import Document

from api import deps, state as api_state
from api.app import app
from engine.copilot.tools import CopilotToolbox
from engine.v7 import db as v7_db, repo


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
    """零依赖 ASGI 客户端（兼容仓库无 httpx 环境）。"""

    def __init__(self, asgi_app):
        self.app = asgi_app

    def request(self, method: str, path: str, params=None, json=None, files=None, data=None):
        headers = [(b"host", b"testserver")]
        body = b""
        if json is not None:
            body = _json.dumps(json, ensure_ascii=False).encode("utf-8")
            headers.append((b"content-type", b"application/json"))
        elif files is not None or data is not None:
            boundary = "----swv7test"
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


def _reimburse_xlsx(total: float, upper: str) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["合计金额", total])
    ws.append(["人民币大写", upper])
    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


@pytest.fixture()
def v7_client(tmp_path: Path, monkeypatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    v7_db.init_sqlite_v7(conn)
    monkeypatch.setattr(api_state, "ROOT", tmp_path)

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
        conn.close()


def test_v7_projects_rbac_ledger_and_export(v7_client):
    client, conn, user_box, _tmp = v7_client

    # admin 建项目 + 预算 + 指标
    r = client.post(
        "/api/v7/projects",
        json={
            "slug": "A社区保障资金项目",
            "name": "A社区保障资金项目",
            "short_name": "A社区",
            "suite_id": "益嘉仁",
            "period_start": "2026-01-01",
            "period_end": "2026-12-31",
            "total_budget": 10000,
            "budget_lines": [{"category": "活动物资费", "planned_amount": 6000}],
            "indicators": [{"name": "老年小组", "unit_kind": "group", "target_units": 1, "target_people": 20}],
        },
    )
    assert r.status_code == 200, r.text
    pid = r.json()["id"]

    # 改名不断链，旧名可访问
    r_upd = client.patch(f"/api/v7/projects/{pid}", json={"slug": "A社区新名称", "short_name": "A新"})
    assert r_upd.status_code == 200
    assert client.get("/api/v7/projects/A社区保障资金项目").status_code == 200

    # 权限测试：editor（按旧名授权 write）可读写；跨项目 editor 403；viewer 写 403
    user_box.update({"id": 2, "username": "ed1", "role": "editor", "projects": {"A社区保障资金项目": "write"}})
    assert client.get(f"/api/v7/projects/{pid}").status_code == 200
    assert client.patch(f"/api/v7/projects/{pid}", json={"short_name": "A新2"}).status_code == 200

    user_box.update({"id": 3, "username": "ed_other", "role": "editor", "projects": {"无关项目": "write"}})
    assert client.get(f"/api/v7/projects/{pid}").status_code == 403
    assert client.get("/api/v7/projects").json()["total"] == 0

    user_box.update({"id": 4, "username": "vw", "role": "viewer", "projects": {pid: "read"}})
    assert client.get(f"/api/v7/projects/{pid}").status_code == 200
    assert client.patch(f"/api/v7/projects/{pid}", json={"short_name": "nope"}).status_code == 403
    assert client.post(f"/api/v7/projects/{pid}/units", json={"title": "x"}).status_code == 403

    # 切回 admin 测活账本与 ZIP 导出
    user_box.update({"id": 1, "username": "admin_user", "role": "admin", "projects": {}})
    led = client.get(f"/api/v7/projects/{pid}/ledger")
    assert led.status_code == 200
    assert led.json()["total_budget"] == 10000.0

    dash = client.get("/api/v7/dashboard")
    assert dash.status_code == 200
    assert dash.json()["summary"]["project_count"] == 1

    import time as _t
    from api.routes import v7_projects as _v7p
    from engine.v7 import exporter as _exporter
    buf = BytesIO()
    _exporter.export_project_zip(conn, pid, buf, blobs_root=_tmp / "blobs")
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf:
        assert "00-项目材料完备度自评报告.md" in zf.namelist()
    # 验证异步导出路由已挂载（创建任务返回 202）
    jresp = client.post(f"/api/v7/projects/{pid}/export-pack/jobs")
    assert jresp.status_code == 202


def test_v7_unit_workspace_inbox_wps_sync_audit_and_workflow(v7_client):
    client, conn, user_box, tmp_path = v7_client
    broot = tmp_path / "blobs"

    # 创建项目 + 5 节小组 + 1 场活动
    conn.execute("INSERT INTO people (id, name) VALUES (11, '王阿姨')")
    conn.commit()
    p = repo.create_project(conn, slug="A社区", name="A社区保障资金项目", period_start="2026-01-01", period_end="2026-12-31")
    r_grp = client.post(
        f"/api/v7/projects/{p['id']}/units",
        json={"title": "银龄互助小组", "unit_kind": "group", "session_count": 5, "member_person_ids": [11]},
    )
    assert r_grp.status_code == 200
    assert len(r_grp.json()["sessions"]) == 5

    r_act = client.post(
        f"/api/v7/projects/{p['id']}/units",
        json={"title": "端午香囊活动", "unit_kind": "activity", "initial_facts": {"occurred_date": "2026-06-05", "actual_count": 20}},
    )
    assert r_act.status_code == 200
    uid = r_act.json()["unit"]["id"]

    # 单请求首屏聚合
    ws = client.get(f"/api/v7/units/{uid}")
    assert ws.status_code == 200
    assert set(ws.json().keys()) >= {"project", "unit", "profile", "facts", "notes", "expenses", "photo_slots", "participants", "deliverables", "assets", "inbox_pending", "audit"}

    # 收件箱混合投喂（文本 + PDF 发票）
    r_inb = client.post(
        f"/api/v7/units/{uid}/inbox",
        data={"raw_text": "实到 26 位居民，李阿姨反馈很解压", "auto_apply": "true"},
        files=[("files", ("2026-06-06_电子发票_200元_超市_纯牛奶_26512000000000000123.pdf", b"%PDF-1.4 inv", "application/pdf"))],
    )
    assert r_inb.status_code == 200
    assert len(r_inb.json()["items"]) == 2
    assert client.get(f"/api/v7/units/{uid}").json()["facts"]["actual_count"] == 26

    # WPS 回传简报 + expected_sha256 冲突保护
    brief_v1 = _docx_bytes(["端午香囊活动简报", "实到26位居民参与。"])
    r_wps1 = client.post(
        f"/api/v7/units/{uid}/deliverables/brief/wps-sync",
        files={"file": ("07-简报.docx", brief_v1, "application/vnd.openxmlformats-officedocument.wordprocessingml.document")},
    )
    assert r_wps1.status_code == 200
    assert r_wps1.json()["deliverable"]["source"] == "wps_edited"
    cur_sha = r_wps1.json()["asset"]["sha256"]
    aid1 = r_wps1.json()["asset"]["id"]

    # 故意传错 expected_sha256 -> 409 冲突拦截
    r_conflict = client.post(
        f"/api/v7/units/{uid}/deliverables/brief/wps-sync",
        data={"expected_sha256": "0" * 64},
        files={"file": ("07-简报.docx", _docx_bytes(["冲突版"]), "application/octet-stream")},
    )
    assert r_conflict.status_code == 409

    # 传对 expected_sha256 -> 200 覆盖并留存历史；wps_edited 精修锁默认禁止误回滚（409），显式 force=true 可回滚
    r_wps2 = client.post(
        f"/api/v7/units/{uid}/deliverables/brief/wps-sync",
        data={"expected_sha256": cur_sha},
        files={"file": ("07-简报.docx", _docx_bytes(["端午香囊活动简报", "实到26人。"]), "application/octet-stream")},
    )
    assert r_wps2.status_code == 200
    r_rb_guard = client.post(f"/api/v7/units/{uid}/deliverables/brief/rollback")
    assert r_rb_guard.status_code == 409
    assert r_rb_guard.json()["detail"]["code"] == "WPS_LOCK_ROLLBACK"
    r_rb = client.post(
        f"/api/v7/units/{uid}/deliverables/brief/rollback",
        json={"force": True, "reason": "测试确认回滚"},
    )
    assert r_rb.status_code == 200
    assert r_rb.json()["deliverable"]["current_asset_id"] == aid1
    assert r_rb.json()["rollback"]["forced"] is True

    # 下载资产带 ETag + 标签更新
    r_dl = client.get(f"/api/v7/assets/{aid1}/download")
    assert r_dl.status_code == 200 and r_dl.headers.get("etag") == f"\"{cur_sha}\""
    r_tag = client.patch(f"/api/v7/assets/{aid1}/tags", json={"matched_items": ["纯牛奶"]})
    assert r_tag.status_code == 200 and "纯牛奶" in r_tag.json()["extracted_meta"]["matched_items"]

    # WPS 回传决算表（反向感知金额变化，制造红灯三表不平）
    r_set = client.post(
        f"/api/v7/units/{uid}/deliverables/settlement/wps-sync",
        data={"auto_sync_facts": "true"},
        files={"file": ("08-决算表.docx", _docx_bytes(["合计：999.00 元"]), "application/octet-stream")},
    )
    assert r_set.status_code == 200
    assert r_set.json()["detected_fact_updates"]["settled_amount"] == 999.0
    assert r_set.json()["facts_synced"] is True

    # 红灯存在时提交审阅 -> 422 阻断
    r_sub_bad = client.post(f"/api/v7/units/{uid}/workflow", json={"action": "submit"})
    assert r_sub_bad.status_code == 422

    # 修正决算金额与发票对齐（200 元）-> 仅剩黄灯（如纯牛奶）时提交审阅必须放行！
    r_set_ok = client.post(
        f"/api/v7/units/{uid}/deliverables/settlement/wps-sync",
        data={"auto_sync_facts": "true"},
        files={"file": ("08-决算表.docx", _docx_bytes(["合计：200.00 元"]), "application/octet-stream")},
    )
    assert r_set_ok.status_code == 200
    r_sub_ok = client.post(f"/api/v7/units/{uid}/workflow", json={"action": "submit", "comment": "请督导审阅"})
    assert r_sub_ok.status_code == 200
    assert r_sub_ok.json()["unit"]["workflow_stage"] == "submitted"

    # 管理员通过
    r_app = client.post(f"/api/v7/units/{uid}/workflow", json={"action": "approve", "comment": "同意归档"})
    assert r_app.status_code == 200
    assert r_app.json()["unit"]["workflow_stage"] == "approved"

    # 忽略黄灯 & 单包 ZIP 导出
    aud = client.get(f"/api/v7/units/{uid}/audit").json()
    if aud["amber_lights"]:
        w0 = aud["amber_lights"][0]
        rd = client.post(
            f"/api/v7/units/{uid}/audit/dismiss",
            json={"rule_code": w0["rule_code"], "fingerprint": w0["fingerprint"], "reason": "测试忽略"},
        )
        assert rd.status_code == 200
    assert client.get(f"/api/v7/units/{uid}/export-zip").status_code == 200


def test_copilot_v7_fact_card_tools_emit_ui_refresh(v7_client):
    _client, conn, user_box, _tmp = v7_client
    p = repo.create_project(conn, slug="A社区", name="A社区保障资金项目")
    u = repo.create_unit(conn, project_id=p["id"], title="重阳茶话会", seq_no=1, initial_facts={"actual_count": 18})

    emitted: list[dict] = []
    session = {"id": "cp_test", "active_project": "", "active_activity": "", "context": {}}
    tb = CopilotToolbox(user=user_box, conn=conn, session=session, emit_card=emitted.append)

    r_res = tb.execute("v7_resolve_unit", {"query": "重阳茶话"})
    assert r_res["ok"] is True and r_res["status"] == "matched"
    assert r_res["unit"]["unit_id"] == u["id"]
    assert tb.active_unit_id == u["id"] and tb.context_dirty is True

    r_ins = tb.execute("v7_inspect_unit", {})
    assert r_ins["ok"] is True and r_ins["facts"]["actual_count"] == 18

    r_upd = tb.execute(
        "v7_update_unit_facts",
        {"facts_patch": {"actual_count": 32, "location": "党群服务中心"}, "note": "实到 32 人，反响热烈"},
    )
    assert r_upd["ok"] is True
    assert r_upd["changed"] is True
    assert r_upd["facts"]["facts_rev"] == 2
    assert r_upd["facts"]["actual_count"] == 32
    assert any(c["type"] == "ui_refresh" and c["unit_id"] == u["id"] for c in emitted)
