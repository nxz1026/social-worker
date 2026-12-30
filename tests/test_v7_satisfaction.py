"""v7 满意度测评统计、05 汇总表渲染与扫描件（签到表/满意度调查表）识别及 API 集成测试。"""
from __future__ import annotations

import asyncio
import json as _json
import sqlite3
import urllib.parse
from io import BytesIO
from pathlib import Path

import numpy as np
import pymupdf
import pytest
from docx import Document
from PIL import Image, ImageDraw

from api import deps, state as api_state
from api.app import app
from engine.v7 import blob_store, db as v7_db, inbox_pipeline, pack_generator, repo, satisfaction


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
            boundary = "----swv7sat"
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

    def put(self, path: str, **kw):
        return self.request("PUT", path, **kw)


def _images_to_pdf(images: list[Image.Image]) -> bytes:
    doc = pymupdf.open()
    for im in images:
        buf = BytesIO()
        im.save(buf, format="PNG")
        pix = pymupdf.Pixmap(buf.getvalue())
        page = doc.new_page(width=595, height=842)
        page.insert_image(page.rect, pixmap=pix)
    out = doc.tobytes()
    doc.close()
    return out


def _make_signin_page(filled_rows: int, total_rows: int = 10) -> Image.Image:
    w, h = 1200, 1700
    im = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(im)
    xs = [100, 200, 420, 680, 950, 1100]
    y_top = 420
    row_h = 80
    ys = [y_top + i * row_h for i in range(total_rows + 2)]
    for y in ys:
        draw.line([(xs[0], y), (xs[-1], y)], fill=0, width=3)
    for x in xs:
        draw.line([(x, ys[0]), (x, ys[-1])], fill=0, width=3)
    for r in range(filled_rows):
        y0 = ys[r + 1]
        # 模拟手写签名墨迹（宽厚笔划远超阈值）
        for dx in range(15, 165, 12):
            draw.line([(xs[1] + dx, y0 + 20), (xs[1] + dx + 8, y0 + 62)], fill=0, width=6)
    return im


def _make_survey_omr_page(checked_cols: list[int] | None) -> Image.Image:
    """合成标准 11 行 7 列满意度调查表；checked_cols 为 5 题选中列(0..4)，None 为空白表。"""
    w, h = 1200, 1700
    im = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(im)
    xs = [100, 200, 560, 680, 800, 920, 1040, 1140]
    ys = [60, 120, 180, 240, 300, 440, 510, 580, 650, 720, 790, 870]
    for y in ys:
        draw.line([(xs[0], y), (xs[-1], y)], fill=0, width=3)
    for x in xs:
        draw.line([(x, ys[0]), (x, ys[-1])], fill=0, width=3)
    if checked_cols:
        for qi, col_idx in enumerate(checked_cols):
            x0, x1 = xs[2 + col_idx], xs[3 + col_idx]
            y0, y1 = ys[5 + qi], ys[6 + qi]
            cx, cy = (x0 + x1) // 2, (y0 + y1) // 2
            draw.line([(cx - 18, cy), (cx - 4, cy + 16), (cx + 22, cy - 16)], fill=0, width=6)
    return im


def _docx_all_text(raw: bytes) -> str:
    doc = Document(BytesIO(raw))
    parts = [p.text for p in doc.paragraphs]
    for t in doc.tables:
        for row in t.rows:
            for c in row.cells:
                parts.append(c.text)
                for nt in c.tables:
                    for nrow in nt.rows:
                        parts.extend(nc.text for nc in nrow.cells)
    return "\n".join(parts)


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


def test_satisfaction_stats_and_summary_docx_rendering(tmp_path: Path):
    # 实操技能培训真值：11 份总分 1028，均分 93.45
    scores_1 = [93, 94, 95, 93, 95, 92, 95, 92, 95, 92, 92]
    entries_1 = [{"file": f"q#p{i+1:02d}", "page": i + 1, "score": s} for i, s in enumerate(scores_1)]
    st1 = satisfaction.summarize(entries_1)
    assert st1["份数"] == 11
    assert st1["总得分"] == 1028
    assert st1["平均分"] == 93.45
    assert st1["评定等级"] == "优秀"
    assert st1["满意率"] == "100%（11/11）"

    # 实战演练真值：29 页含 1 页空白，有效 28 份总分 2659，均分 94.96
    entries_2 = [{"file": f"s#p{i+1:02d}", "page": i + 1, "score": 95} for i in range(27)]
    entries_2.append({"file": "s#p28", "page": 28, "score": 94})
    entries_2.append({"file": "s#p29", "page": 29, "score": None, "blank": True})
    st2 = satisfaction.summarize(entries_2)
    assert st2["份数"] == 28
    assert st2["总得分"] == 2659
    assert st2["平均分"] == 94.96
    assert st2["未录分数"] == 1

    # 无模板回退渲染
    raw_fb, meta_fb = satisfaction.render_summary_docx(
        st1,
        {"项目名称": "测试项目", "活动名称": "实操技能培训", "实际人数": "33", "执行社工": "王社工"},
        entries_1,
        template_resolver=lambda _s, _t: tmp_path / "missing.docx",
    )
    assert "builtin:" in meta_fb["template"]
    txt_fb = _docx_all_text(raw_fb)
    assert "1028 分" in txt_fb and "93.45" in txt_fb and "优秀" in txt_fb and "{{" not in txt_fb

    # 若存在真实模板，额外校验零残留占位符
    real_tpl = Path("/srv/social-work/templates/library/益嘉仁/满意度测评汇总表.docx")
    if real_tpl.is_file():
        raw_t, _meta_t = satisfaction.render_summary_docx(
            st1,
            {"项目名称": "测试项目", "活动名称": "实操技能培训", "活动时间": "2026年12月19日", "活动地点": "党群室", "实际人数": "33", "执行社工": "王社工", "年月日": "2026年12月19日"},
            entries_1,
            template_resolver=lambda _s, _t: real_tpl,
        )
        txt_t = _docx_all_text(raw_t)
        assert "{{" not in txt_t and "}}" not in txt_t
        assert "1028 分" in txt_t and "93.45" in txt_t


def test_scan_signin_and_satisfaction_omr_vlm_fallback():
    # 1. 合成 2 页签到表：第 1 页 10 人，第 2 页 6 人 -> 16 人
    signin_pdf = _images_to_pdf([_make_signin_page(10, 10), _make_signin_page(6, 10)])
    sres = satisfaction.scan_signin_bytes(signin_pdf, filename="DOC_signin.pdf", ocr_fn=lambda _b: "活动签到表")
    assert sres["page_count"] == 2
    assert sres["method"] == "grid_ink"
    assert sres["per_page_counts"] == [10, 6]
    assert sres["detected_count"] == 16

    # 2. 合成 2 页打勾 OMR 问卷（全选第 0 列 = 100 分；第 2 页混选 = 20+17+20+17+20 = 94 分）
    omr_pdf = _images_to_pdf([_make_survey_omr_page([0, 0, 0, 0, 0]), _make_survey_omr_page([0, 1, 0, 1, 0])])
    ores = satisfaction.scan_satisfaction_bytes(omr_pdf, filename="omr.pdf", use_vlm=False, ocr_fn=lambda _b: "满意度调查表")
    assert ores["valid_count"] == 2
    assert [e["score"] for e in ores["entries"]] == [100, 94]
    assert ores["stats"]["平均分"] == 97.0
    assert ores["entries"][0]["method"] == "omr_grid"

    # 3. 手写总分问卷 + 空白页：VLM 拼图识别 & 无 LLM 安全降级
    hw_pdf = _images_to_pdf([_make_survey_omr_page(None), _make_survey_omr_page(None)])
    vres = satisfaction.scan_satisfaction_bytes(
        hw_pdf,
        filename="hw.pdf",
        use_vlm=True,
        vlm_fn=lambda _png, _pnos: {"P01": 93, "P02": None},
        ocr_fn=lambda _b: "满意度调查表",
    )
    assert vres["valid_count"] == 1
    assert vres["blank_count"] == 1
    assert vres["entries"][0]["score"] == 93
    assert vres["entries"][1]["blank"] is True

    # 降级：禁用 VLM 且 OCR 无数字 -> ocr_unreadable + 0 有效分不报错
    fres = satisfaction.scan_satisfaction_bytes(hw_pdf, filename="hw.pdf", use_vlm=False, ocr_fn=lambda _b: "")
    assert fres["valid_count"] == 0
    assert all(e["method"] == "ocr_unreadable" for e in fres["entries"])


def test_satisfaction_api_upload_scan_inbox_post_pack_and_rbac(v7_client, monkeypatch):
    client, conn, active_user, tmp_path = v7_client
    proj = repo.create_project(conn, slug="P_SAT", name="满意度测试项目", suite_id="益嘉仁")
    unit = repo.create_unit(conn, project_id=proj["id"], title="消防实操培训", seq_no=1, initial_facts={"occurred_date": "2026-12-19"})
    uid = unit["id"]

    # 模拟 VLM 调用返回确定分数（避免单测依赖外部网络）
    monkeypatch.setattr(
        satisfaction,
        "_call_vlm_for_strip_sheet",
        lambda _png, _cfg: {"P01": 95, "P02": 91},
    )
    monkeypatch.setattr(
        satisfaction,
        "_resolve_vlm_cfg",
        lambda _cfg=None: {"base_url": "http://mock.local/v1", "api_key": "k", "model_id": "m"},
    )
    monkeypatch.setattr(satisfaction._local_ocr, "recognize_image_bytes", lambda _b, filename="": "活动满意度调查表")

    # 1. 上传签到表 -> 自动写入 actual_count=12 与 ocr_text
    signin_pdf = _images_to_pdf([_make_signin_page(7, 10), _make_signin_page(5, 10)])
    r_sig = client.post(
        f"/api/v7/units/{uid}/deliverables/signin/upload",
        data={"slot": "primary"},
        files={"file": ("DOC_SIGNIN.pdf", signin_pdf, "application/pdf")},
    )
    assert r_sig.status_code == 200
    assert r_sig.json()["facts"]["actual_count"] == 12
    assert r_sig.json()["scan_result"]["detected_count"] == 12
    assert len(r_sig.json()["asset"]["ocr_text"]) > 0

    # 2. 上传满意度问卷 -> 自动统计 + 更新事实卡 + 生成 05-满意度测评汇总表.docx
    sat_pdf = _images_to_pdf([_make_survey_omr_page(None), _make_survey_omr_page(None)])
    r_sat_up = client.post(
        f"/api/v7/units/{uid}/deliverables/satisfaction_raw/upload",
        data={"slot": "primary"},
        files={"file": ("DOC_SAT.pdf", sat_pdf, "application/pdf")},
    )
    assert r_sat_up.status_code == 200
    facts_after = r_sat_up.json()["facts"]
    assert facts_after["questionnaire_count"] == 2
    assert facts_after["satisfaction_score"] == 93.0
    assert r_sat_up.json()["scan_result"]["summary_result"]["filename"] == "05-满意度测评汇总表.docx"

    # 3. GET /satisfaction 核验明细与统计
    r_get = client.get(f"/api/v7/units/{uid}/satisfaction")
    assert r_get.status_code == 200
    gdata = r_get.json()
    assert gdata["stats"]["份数"] == 2
    assert gdata["stats"]["平均分"] == 93.0
    assert gdata["summary_deliverable"]["download_url"]

    # 4. 收件箱投喂无中文文件名纯图 PDF -> 首页 OCR 自动分类为 signed_scan
    r_inb = client.post(
        f"/api/v7/units/{uid}/inbox",
        data={"auto_apply": "false"},
        files=[("files", ("DOC301226.pdf", sat_pdf, "application/pdf"))],
    )
    assert r_inb.status_code == 200
    inb_item = r_inb.json()["items"][0]
    assert inb_item["detected_kind"] == "signed_scan"
    assert inb_item["proposed_action"]["bind_signed"]["deliverable_key"] == "satisfaction_raw"
    assert "满意度" in inb_item["raw_text"]

    # 5. post_pack dry_run 与 keys=["satisfaction_summary"] 对齐
    r_dry = client.post(f"/api/v7/units/{uid}/packs/post_pack", json={"dry_run": True})
    assert r_dry.status_code == 200
    assert "satisfaction_summary" in r_dry.json()["keys"]
    assert "satisfaction_summary" not in r_dry.json()["llm_calls"]

    r_dry_only = client.post(f"/api/v7/units/{uid}/packs/post_pack", json={"dry_run": True, "keys": ["satisfaction_summary"]})
    assert r_dry_only.status_code == 200
    assert r_dry_only.json()["keys"] == ["satisfaction_summary"]

    # 6. PUT /satisfaction 人工修订 + WPS 精修锁 409/force 保护
    r_put = client.put(
        f"/api/v7/units/{uid}/satisfaction",
        json={
            "entries": [
                {"file": "DOC_SAT#p01", "page": 1, "score": 96, "method": "manual"},
                {"file": "DOC_SAT#p02", "page": 2, "score": 90, "method": "manual"},
            ],
            "auto_fill": True,
        },
    )
    assert r_put.status_code == 200
    assert r_put.json()["stats"]["平均分"] == 93.0
    assert r_put.json()["facts"]["questionnaire_count"] == 2

    wps_asset = blob_store.put_blob(
        conn, b"PK\x03\x04wps-sat", orig_filename="05-满意度测评汇总表.docx", project_id=proj["id"], unit_id=uid, blobs_root=tmp_path / "blobs"
    )
    repo.upsert_deliverable(
        conn, project_id=proj["id"], unit_id=uid, deliverable_key="satisfaction_summary", current_asset_id=wps_asset["id"], source="wps_edited"
    )
    r_fill_lock = client.post(f"/api/v7/units/{uid}/satisfaction/fill", json={})
    assert r_fill_lock.status_code == 409
    assert r_fill_lock.json()["detail"]["code"] == "WPS_LOCK_CONFLICT"
    r_fill_force = client.post(f"/api/v7/units/{uid}/satisfaction/fill", json={"force": True})
    assert r_fill_force.status_code == 200

    # 7. extra="forbid" 未知字段返 422 & viewer 只读隔离 & 保密个案隔离
    assert client.post(f"/api/v7/units/{uid}/satisfaction/scan", json={"unknown_arg": 1}).status_code == 422
    active_user.update({"id": 2, "username": "viewer1", "role": "viewer", "projects": {proj["id"]: "read"}})
    assert client.get(f"/api/v7/units/{uid}/satisfaction").status_code == 200
    assert client.post(f"/api/v7/units/{uid}/satisfaction/scan", json={}).status_code == 403
    assert client.put(f"/api/v7/units/{uid}/satisfaction", json={"entries": []}).status_code == 403
    assert client.post(f"/api/v7/units/{uid}/satisfaction/fill", json={}).status_code == 403
    assert client.post(f"/api/v7/units/{uid}/signin/scan", json={}).status_code == 403

    case_unit = repo.create_unit(conn, project_id=proj["id"], title="保密个案", unit_kind="case", case_owner_id=99)
    active_user.update({"id": 3, "username": "other_ed", "role": "editor", "projects": {proj["id"]: "write"}})
    assert client.get(f"/api/v7/units/{case_unit['id']}/satisfaction").status_code == 403
