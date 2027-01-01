"""2027-01-01 E2E 安全与一致性问题全量回归测试（P1 / P2 / P3-3 / P3-4）。"""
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
from PIL import Image

from api import deps, state as api_state
from api.app import app
from api.routes import v7_projects
from engine.v7 import audit_engine, blob_store, db as v7_db, inbox_pipeline, ppt_jobs, repo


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
            boundary = "----swv7e2esec"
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

    def delete(self, path: str, **kw):
        return self.request("DELETE", path, **kw)


def _make_png(color=(30, 120, 210), size=(64, 48)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def sec_env(tmp_path: Path, monkeypatch):
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    v7_db.init_sqlite_v7(conn)
    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setattr(v7_projects, "_EXPORT_JOBS_DIR", tmp_path / "var" / "export_jobs")
    monkeypatch.setenv("SW_PPT_JOBS_DIR", str(tmp_path / "var" / "ppt_jobs"))
    monkeypatch.setattr(inbox_pipeline._local_ocr, "recognize_image_bytes", lambda _b, filename="": "")
    monkeypatch.setattr(inbox_pipeline._asr, "transcribe_audio_bytes", lambda _b, filename="", language="zh": {"text": "口述测试"})

    admin = {"id": 1, "username": "admin", "real_name": "管理员", "role": "admin", "projects": {}}
    prev = dict(app.dependency_overrides)
    app.dependency_overrides[deps.current_user] = lambda: admin
    app.dependency_overrides[deps.db] = lambda: conn
    try:
        yield _AsgiClient(app), conn, tmp_path
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)
        conn.close()


def test_p1_upload_extension_whitelist_and_download_downgrade(sec_env):
    client, conn, tmp_path = sec_env
    broot = tmp_path / "blobs"
    proj = repo.create_project(conn, slug="p1_sec", name="P1安全测试")
    unit = repo.create_unit(conn, project_id=proj["id"], title="活动一")
    pid, uid = proj["id"], unit["id"]

    bad_samples = [
        ("evil.exe", b"MZ\x90\x00evil", "application/octet-stream"),
        ("payload.svg", b'<svg onload="alert(1)"></svg>', "image/svg+xml"),
        ("xss.html", b"<script>alert(1)</script>", "text/html"),
        ("noext", b"plain bytes", "application/octet-stream"),
    ]
    for fname, raw, ctype in bad_samples:
        r_unit = client.post(f"/api/v7/units/{uid}/deliverables/notice/upload", files={"file": (fname, raw, ctype)})
        assert r_unit.status_code == 400, f"unit upload should reject {fname}: {r_unit.status_code} {r_unit.text}"
        r_proj = client.post(f"/api/v7/projects/{pid}/deliverables/proj_plan/upload", files={"file": (fname, raw, ctype)})
        assert r_proj.status_code == 400, f"proj upload should reject {fname}: {r_proj.status_code} {r_proj.text}"
        r_inb = client.post(f"/api/v7/units/{uid}/inbox", files=[("files", (fname, raw, ctype))])
        assert r_inb.status_code == 400, f"inbox should reject {fname}: {r_inb.status_code} {r_inb.text}"
        r_wps = client.post(f"/api/v7/units/{uid}/deliverables/notice/wps-sync", files={"file": (fname, raw, ctype)})
        assert r_wps.status_code == 400, f"wps-sync should reject {fname}: {r_wps.status_code} {r_wps.text}"

    # WPS 回传应拒绝纯文本与图片（仅允许 Office / PDF）
    r_wps_txt = client.post(f"/api/v7/units/{uid}/deliverables/notice/wps-sync", files={"file": ("note.txt", b"hello", "text/plain")})
    assert r_wps_txt.status_code == 400

    # 空文件仍返回 400「上传文件为空」
    r_empty = client.post(f"/api/v7/units/{uid}/deliverables/notice/upload", files={"file": ("empty.pdf", b"", "application/pdf")})
    assert r_empty.status_code == 400
    assert "为空" in r_empty.text

    # 合法文件正常通过
    assert client.post(f"/api/v7/units/{uid}/deliverables/notice/upload", files={"file": ("ok.docx", b"PK\x03\x04docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")}).status_code == 200
    assert client.post(f"/api/v7/projects/{pid}/deliverables/proj_plan/upload", files={"file": ("plan.pdf", b"%PDF-1.4\n%%EOF", "application/pdf")}).status_code == 200
    assert client.post(f"/api/v7/units/{uid}/inbox", files=[("files", ("pic.png", _make_png(), "image/png"))], data={"auto_apply": "false"}).status_code == 200
    assert client.post(f"/api/v7/units/{uid}/inbox", files=[("files", ("note.txt", "活动记录".encode("utf-8"), "text/plain"))]).status_code == 200
    assert client.post(f"/api/v7/units/{uid}/inbox", files=[("files", ("rec.m4a", b"ftypM4A", "audio/mp4"))]).status_code == 200

    # 存量 SVG 资产经 /download 强制降级为 application/octet-stream + attachment + nosniff
    legacy_svg = blob_store.put_blob(
        conn,
        b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"></svg>',
        orig_filename="legacy.svg",
        project_id=pid,
        unit_id=uid,
        mime_type="image/svg+xml",
        blobs_root=broot,
    )
    r_dl = client.get(f"/api/v7/assets/{legacy_svg['id']}/download")
    assert r_dl.status_code == 200
    assert r_dl.headers.get("content-type", "").startswith("application/octet-stream")
    assert "attachment" in r_dl.headers.get("content-disposition", "")
    assert r_dl.headers.get("x-content-type-options") == "nosniff"


def test_p2_and_p3_3_inbox_txt_classification_and_sha256_dedup(sec_env):
    client, conn, tmp_path = sec_env
    proj = repo.create_project(conn, slug="p2_dedup", name="P2查重测试")
    u1 = repo.create_unit(conn, project_id=proj["id"], title="单元1")
    u2 = repo.create_unit(conn, project_id=proj["id"], title="单元2")
    uid1, uid2 = u1["id"], u2["id"]

    # 1. 纯文本 .txt 归类为 text_note 且不写 v7_assets
    payload_txt = b"SAME-BYTES-E2E"
    r1 = client.post(f"/api/v7/units/{uid1}/inbox", files=[("files", ("dup_a.txt", payload_txt, "text/plain"))])
    assert r1.status_code == 200
    j1 = r1.json()
    assert len(j1["items"]) == 1
    assert j1["skipped_duplicates"] == []
    first_item = j1["items"][0]
    assert first_item["detected_kind"] == "text_note"
    assert first_item["confidence"] == 0.85
    assert first_item["asset_id"] is None

    # 2. 第二、三次同字节不同名投喂自动拦截
    for dup_name in ("dup_b.txt", "dup_c.txt"):
        rd = client.post(f"/api/v7/units/{uid1}/inbox", files=[("files", (dup_name, payload_txt, "text/plain"))])
        assert rd.status_code == 200
        jd = rd.json()
        assert jd["items"] == []
        assert len(jd["skipped_duplicates"]) == 1
        assert jd["skipped_duplicates"][0]["filename"] == dup_name
        assert jd["skipped_duplicates"][0]["existing_inbox_id"] == first_item["id"]
        assert jd["skipped_duplicates"][0]["sha256"]

    pending = inbox_pipeline.list_inbox_items(conn, uid1, status="pending")
    assert len(pending) == 1

    # 3. 忽略后允许重新投喂
    r_dis = client.post(f"/api/v7/inbox/{first_item['id']}/resolve", json={"decision": "dismiss"})
    assert r_dis.status_code == 200
    r_re = client.post(f"/api/v7/units/{uid1}/inbox", files=[("files", ("dup_after_dismiss.txt", payload_txt, "text/plain"))])
    assert r_re.status_code == 200
    assert len(r_re.json()["items"]) == 1
    assert r_re.json()["skipped_duplicates"] == []

    # 4. GB18030 纯文本解码不乱码
    gb_bytes = "实到20人，活动顺利".encode("gb18030")
    r_gb = client.post(f"/api/v7/units/{uid1}/inbox", files=[("files", ("gb.txt", gb_bytes, "text/plain"))])
    assert r_gb.status_code == 200
    assert "实到20人" in r_gb.json()["items"][0]["raw_text"]

    # 5. 同单元 PDF 连续投喂拦截
    pdf_bytes = b"%PDF-1.4\n1 0 obj<<>>endobj\n%%EOF"
    rp1 = client.post(f"/api/v7/units/{uid1}/inbox", files=[("files", ("doc1.pdf", pdf_bytes, "application/pdf"))], data={"auto_apply": "false"})
    rp2 = client.post(f"/api/v7/units/{uid1}/inbox", files=[("files", ("doc2.pdf", pdf_bytes, "application/pdf"))], data={"auto_apply": "false"})
    assert len(rp1.json()["items"]) == 1
    assert rp2.json()["items"] == []
    assert len(rp2.json()["skipped_duplicates"]) == 1
    assert rp2.json()["skipped_duplicates"][0]["existing_asset_id"] == rp1.json()["items"][0]["asset_id"]

    # 6. 同单元图片（含压缩场景）重复拦截；跨单元同字节照片仍触发红灯
    img_bytes = _make_png(color=(200, 50, 90), size=(120, 90))
    ri1 = client.post(f"/api/v7/units/{uid1}/inbox", files=[("files", ("scene1.png", img_bytes, "image/png"))], data={"auto_apply": "false"})
    ri2 = client.post(f"/api/v7/units/{uid1}/inbox", files=[("files", ("scene2.png", img_bytes, "image/png"))], data={"auto_apply": "false"})
    assert len(ri1.json()["items"]) == 1
    assert ri2.json()["items"] == []
    assert len(ri2.json()["skipped_duplicates"]) == 1

    ri_other = client.post(f"/api/v7/units/{uid2}/inbox", files=[("files", ("scene_u2.png", img_bytes, "image/png"))], data={"auto_apply": "false"})
    assert len(ri_other.json()["items"]) == 1
    aud2 = audit_engine.run_unit_audit(conn, uid2, blobs_root=tmp_path / "blobs")
    assert any(l["rule_code"].startswith("DUPLICATE_PHOTO_CROSS_UNIT:") for l in aud2["red_lights"])


def test_p3_4_delete_project_cascades_physical_files(sec_env):
    client, conn, tmp_path = sec_env
    broot = tmp_path / "blobs"
    p_a = repo.create_project(conn, slug="proj_a", name="项目A")
    p_b = repo.create_project(conn, slug="proj_b", name="项目B")

    uniq_bytes = b"%PDF-1.4\nunique-for-project-A\n%%EOF"
    shared_bytes = b"%PDF-1.4\nshared-between-A-and-B\n%%EOF"
    ast_a = blob_store.put_blob(conn, uniq_bytes, orig_filename="a.pdf", project_id=p_a["id"], blobs_root=broot)
    ast_shared_a = blob_store.put_blob(conn, shared_bytes, orig_filename="shared.pdf", project_id=p_a["id"], blobs_root=broot)
    ast_shared_b = blob_store.put_blob(conn, shared_bytes, orig_filename="shared.pdf", project_id=p_b["id"], blobs_root=broot)

    # 预览缓存文件
    cache_dir = tmp_path / "var" / "preview_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    cache_uniq = cache_dir / f"{ast_a['sha256']}.pdf"
    cache_shared = cache_dir / f"{ast_shared_a['sha256']}.pdf"
    cache_uniq.write_bytes(b"cached-a")
    cache_shared.write_bytes(b"cached-shared")

    # 异步导出任务与 PPT 任务文件
    exp_dir = tmp_path / "var" / "export_jobs"
    exp_dir.mkdir(parents=True, exist_ok=True)
    (exp_dir / "exp_a.json").write_text(_json.dumps({"job_id": "exp_a", "project_id": p_a["id"], "status": "ready"}), encoding="utf-8")
    (exp_dir / "exp_a.zip").write_bytes(b"PK-a")
    (exp_dir / "exp_b.json").write_text(_json.dumps({"job_id": "exp_b", "project_id": p_b["id"], "status": "ready"}), encoding="utf-8")
    (exp_dir / "exp_b.zip").write_bytes(b"PK-b")

    ppt_dir = tmp_path / "var" / "ppt_jobs"
    ppt_dir.mkdir(parents=True, exist_ok=True)
    (ppt_dir / "ppt_a.json").write_text(_json.dumps({"job_id": "ppt_a", "project_id": p_a["id"], "status": "done"}), encoding="utf-8")
    (ppt_dir / "ppt_a.pptx").write_bytes(b"PK-ppt-a")
    (ppt_dir / "ppt_b.json").write_text(_json.dumps({"job_id": "ppt_b", "project_id": p_b["id"], "status": "done"}), encoding="utf-8")
    (ppt_dir / "ppt_b.pptx").write_bytes(b"PK-ppt-b")

    r_del = client.delete(f"/api/v7/projects/{p_a['id']}")
    assert r_del.status_code == 200

    # 项目 A 独有文件、预览缓存与异步任务均被清理
    assert not blob_store.blob_abs_path(ast_a["blob_rel_path"], blobs_root=broot).exists()
    assert not cache_uniq.exists()
    assert not (exp_dir / "exp_a.json").exists()
    assert not (exp_dir / "exp_a.zip").exists()
    assert not (ppt_dir / "ppt_a.json").exists()
    assert not (ppt_dir / "ppt_a.pptx").exists()

    # 项目 B 仍引用的共享 blob、预览缓存与任务全部保留
    assert blob_store.blob_abs_path(ast_shared_b["blob_rel_path"], blobs_root=broot).exists()
    assert cache_shared.exists()
    assert (exp_dir / "exp_b.json").exists()
    assert (exp_dir / "exp_b.zip").exists()
    assert (ppt_dir / "ppt_b.json").exists()
    assert (ppt_dir / "ppt_b.pptx").exists()


def test_p2_1_batch_resolve_rejects_empty_list_and_allows_omitted(sec_env):
    client, conn, _tmp_path = sec_env
    proj = repo.create_project(conn, slug="p2_1_batch", name="批量确认防误操作测试")
    unit = repo.create_unit(conn, project_id=proj["id"], title="活动一")
    uid = unit["id"]

    r1 = client.post(f"/api/v7/units/{uid}/inbox", json={"raw_text": "速记一：实到10人", "auto_apply": False})
    r2 = client.post(f"/api/v7/units/{uid}/inbox", json={"raw_text": "速记二：实到12人", "auto_apply": False})
    assert r1.status_code == 200 and r2.status_code == 200
    id1 = r1.json()["items"][0]["id"]
    id2 = r2.json()["items"][0]["id"]
    assert len(inbox_pipeline.list_inbox_items(conn, uid, status="pending")) == 2

    # 传空列表 [] 或仅含空白字符串 -> 422 且不修改任何条目
    r_empty = client.post(f"/api/v7/units/{uid}/inbox/batch-resolve", json={"decision": "apply", "inbox_ids": []})
    assert r_empty.status_code == 422
    r_blank = client.post(f"/api/v7/units/{uid}/inbox/batch-resolve", json={"decision": "apply", "inbox_ids": ["   "]})
    assert r_blank.status_code == 422
    assert len(inbox_pipeline.list_inbox_items(conn, uid, status="pending")) == 2

    # 仅指定 1 条 ID -> 只处理该条目
    r_one = client.post(f"/api/v7/units/{uid}/inbox/batch-resolve", json={"decision": "apply", "inbox_ids": [id1]})
    assert r_one.status_code == 200
    assert r_one.json()["resolved_count"] == 1
    rem = inbox_pipeline.list_inbox_items(conn, uid, status="pending")
    assert [it["id"] for it in rem] == [id2]

    # 省略 inbox_ids -> 处理剩余全部待确认项
    r_all = client.post(f"/api/v7/units/{uid}/inbox/batch-resolve", json={"decision": "apply"})
    assert r_all.status_code == 200
    assert r_all.json()["resolved_count"] == 1
    assert inbox_pipeline.list_inbox_items(conn, uid, status="pending") == []


def test_p2_2_deliverable_key_whitelist(sec_env):
    client, conn, _tmp_path = sec_env
    proj = repo.create_project(conn, slug="p2_2_dlvkey", name="交付物键枚举测试")
    unit = repo.create_unit(conn, project_id=proj["id"], title="活动一")
    pid, uid = proj["id"], unit["id"]
    docx_file = ("ok.docx", b"PK\x03\x04docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document")

    # 非法单元交付物键
    assert client.post(f"/api/v7/units/{uid}/deliverables/随便/upload", files={"file": docx_file}).status_code == 400
    assert client.patch(f"/api/v7/units/{uid}/deliverables/随便/status", json={"status": "na"}).status_code == 400
    assert client.post(f"/api/v7/units/{uid}/deliverables/随便/wps-sync", files={"file": docx_file}).status_code == 400
    assert client.post(f"/api/v7/units/{uid}/deliverables/随便/rollback").status_code == 400

    # 非法项目交付物键
    assert client.post(f"/api/v7/projects/{pid}/deliverables/随便/upload", files={"file": docx_file}).status_code == 400
    assert client.patch(f"/api/v7/projects/{pid}/deliverables/随便/status", json={"status": "na"}).status_code == 400
    assert client.delete(f"/api/v7/projects/{pid}/deliverables/随便").status_code == 400

    # 合法键（含 packs 派生键 invoice_detail）正常放行
    assert client.post(f"/api/v7/units/{uid}/deliverables/notice/upload", files={"file": docx_file}).status_code == 200
    assert client.post(f"/api/v7/units/{uid}/deliverables/catalog/upload", files={"file": docx_file}).status_code == 200
    assert client.patch(f"/api/v7/units/{uid}/deliverables/invoice_detail/status", json={"status": "na"}).status_code == 200
    assert client.post(f"/api/v7/projects/{pid}/deliverables/proj_plan/upload", files={"file": docx_file}).status_code == 200


def test_p2_3_iso_date_validation(sec_env):
    client, conn, _tmp_path = sec_env

    # 项目创建：非法日期 422，合法 YYYY-MM-DD / 空串 200
    assert client.post("/api/v7/projects", json={"name": "坏日期1", "slug": "bad_d1", "period_start": "2027年1月1日"}).status_code == 422
    assert client.post("/api/v7/projects", json={"name": "坏日期2", "slug": "bad_d2", "period_end": "2027-02-30"}).status_code == 422
    rp_ok = client.post("/api/v7/projects", json={"name": "好日期", "slug": "good_d1", "period_start": "2027-01-01", "period_end": ""})
    assert rp_ok.status_code == 200
    pid = rp_ok.json()["id"]

    # 更新项目、异步导出、阶段汇报
    assert client.patch(f"/api/v7/projects/{pid}", json={"period_start": "昨天"}).status_code == 422
    assert client.post(f"/api/v7/projects/{pid}/export-pack/jobs", json={"date_start": "昨天"}).status_code == 422
    assert client.post(f"/api/v7/projects/{pid}/reports/generate", json={"report_kind": "quarterly", "date_start": "2027/01/01"}).status_code == 422

    # 单元事实卡、建单元 initial_facts、项目公共支出、日历查询
    assert client.post(f"/api/v7/projects/{pid}/units", json={"title": "坏单元", "initial_facts": {"occurred_date": "明天"}}).status_code == 422
    unit = repo.create_unit(conn, project_id=pid, title="好单元")
    uid = unit["id"]
    assert client.patch(f"/api/v7/units/{uid}/facts", json={"occurred_date": "明天"}).status_code == 422
    assert client.patch(f"/api/v7/units/{uid}/facts", json={"occurred_date": "2027-01-01"}).status_code == 200
    assert client.patch(f"/api/v7/units/{uid}/facts", json={"occurred_date": ""}).status_code == 200
    assert client.post(f"/api/v7/projects/{pid}/expenses", json={"item_name": "办公", "incurred_date": "昨天"}).status_code == 422
    assert client.get("/api/v7/calendar", params={"date_start": "昨天"}).status_code == 422
    assert client.get("/api/v7/calendar", params={"date_start": "2027-01-01"}).status_code == 200
