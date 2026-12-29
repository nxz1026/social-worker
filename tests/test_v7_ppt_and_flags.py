"""PPT 与说人话模块开关、PPT 路由 IDOR 修复、PPT 材料过滤与任务清理测试。"""
from __future__ import annotations

import asyncio
import json as _json
import os
import sqlite3
import time
import urllib.parse
from pathlib import Path

import pytest

from api import deps, state as api_state
from api.app import app
from api.routes import v7_common, v7_projects
from engine import ai_tone, feature_flags
from engine.v7 import db as v7_db, ppt_builder, ppt_jobs, repo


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


def test_feature_flags_env_switches(monkeypatch):
    monkeypatch.delenv("SW_ENABLE_PPT", raising=False)
    monkeypatch.delenv("SW_ENABLE_AI_TONE", raising=False)
    assert feature_flags.is_ppt_enabled() is True
    assert feature_flags.is_ai_tone_enabled() is True
    flags = feature_flags.get_feature_flags()
    assert flags["ppt_enabled"] is True and flags["ai_tone_enabled"] is True
    assert "image_gen_enabled" in flags

    for off in ("0", "false", "FALSE", "No", "off", " Off "):
        monkeypatch.setenv("SW_ENABLE_PPT", off)
        monkeypatch.setenv("SW_ENABLE_AI_TONE", off)
        assert feature_flags.is_ppt_enabled() is False
        assert feature_flags.is_ai_tone_enabled() is False
        off_flags = feature_flags.get_feature_flags()
        assert off_flags["ppt_enabled"] is False and off_flags["ai_tone_enabled"] is False

    for on in ("1", "true", "yes", "on", ""):
        monkeypatch.setenv("SW_ENABLE_PPT", on)
        monkeypatch.setenv("SW_ENABLE_AI_TONE", on)
        assert feature_flags.is_ppt_enabled() is True
        assert feature_flags.is_ai_tone_enabled() is True


def test_ai_tone_disabled_polish_passthrough_without_llm(monkeypatch):
    monkeypatch.setenv("SW_ENABLE_AI_TONE", "0")

    def _boom(_prompt):
        raise AssertionError("模块关闭时不应调用 LLM")

    monkeypatch.setattr(ai_tone, "_chat", _boom)
    generated = {
        "brief": "值得一提的是，本次活动现场气氛热烈非凡，大家纷纷表示受益匪浅，效果很好。",
        "count": 12,
    }
    out, stats = ai_tone.polish_generated_fields(generated, "brief")
    assert out == generated
    assert stats == {"checked": 0, "rewritten": 0, "reverted": 0, "errors": 0, "skipped_disabled": True}


def test_ppt_disabled_routes_return_503(v7_ctx, monkeypatch):
    client, conn, _user, tmp_path = v7_ctx
    p = repo.create_project(conn, slug="PPT0", name="PPT 关闭测试项目")
    monkeypatch.setenv("SW_ENABLE_PPT", "0")
    monkeypatch.setenv("SW_PPT_JOBS_DIR", str(tmp_path / "ppt_jobs"))

    r_prev = client.post(f"/api/v7/projects/{p['id']}/ppt/preview", json={})
    assert r_prev.status_code == 503
    assert "PPT 模块已关闭" in r_prev.text

    r_plan = client.post(f"/api/v7/projects/{p['id']}/ppt/plan", json={})
    assert r_plan.status_code == 503

    r_jobs = client.post(f"/api/v7/projects/{p['id']}/ppt/jobs", json={})
    assert r_jobs.status_code == 503

    r_status = client.get("/api/v7/ppt/jobs/ppt_x")
    assert r_status.status_code == 503

    r_dl = client.get("/api/v7/ppt/jobs/ppt_x/download")
    assert r_dl.status_code == 503

    r_feat = client.get("/api/features")
    assert r_feat.status_code == 200
    assert r_feat.json()["ppt_enabled"] is False


def test_ppt_job_status_and_download_enforce_project_rbac(v7_ctx, monkeypatch):
    client, conn, user_box, tmp_path = v7_ctx
    p = repo.create_project(conn, slug="PPTSEC", name="权限校验项目")
    jobs_dir = tmp_path / "ppt_jobs"
    monkeypatch.setenv("SW_PPT_JOBS_DIR", str(jobs_dir))
    monkeypatch.delenv("SW_ENABLE_PPT", raising=False)

    ppt_jobs._write_meta(
        "job_ok",
        {"job_id": "job_ok", "project_id": p["id"], "status": "done", "filename": "测试.pptx"},
    )
    (jobs_dir / "job_ok.pptx").write_bytes(b"PK-dummy")
    ppt_jobs._write_meta("job_noproj", {"job_id": "job_noproj", "status": "done"})

    # 无权用户（editor 但未授权任何项目）
    user_box.update({"id": 2, "username": "outsider", "role": "editor", "projects": {}})
    assert client.get("/api/v7/ppt/jobs/job_ok").status_code == 403
    assert client.get("/api/v7/ppt/jobs/job_ok/download").status_code == 403
    assert client.get("/api/v7/ppt/jobs/job_noproj").status_code == 404
    assert client.get("/api/v7/ppt/jobs/job_noproj/download").status_code == 404

    # 管理员可正常访问与下载
    user_box.update({"id": 1, "username": "admin_user", "role": "admin", "projects": {}})
    r_st = client.get("/api/v7/ppt/jobs/job_ok")
    assert r_st.status_code == 200
    assert r_st.json()["project_id"] == p["id"]
    r_dl = client.get("/api/v7/ppt/jobs/job_ok/download")
    assert r_dl.status_code == 200
    assert r_dl.content == b"PK-dummy"


def test_ppt_materials_double_filter_skips_unconducted_and_out_of_range(v7_ctx):
    _client, conn, _user, _tmp = v7_ctx
    p = repo.create_project(conn, slug="PPTM", name="PPT 材料过滤项目")

    u_ok = repo.create_unit(
        conn,
        project_id=p["id"],
        title="已开展且在范围内",
        seq_no=1,
        initial_facts={"occurred_date": "2026-06-10", "actual_count": 20},
    )
    u_pending = repo.create_unit(
        conn,
        project_id=p["id"],
        title="未开展活动",
        seq_no=2,
        initial_facts={"occurred_date": "2026-06-11"},
    )
    u_old = repo.create_unit(
        conn,
        project_id=p["id"],
        title="超期活动",
        seq_no=3,
        initial_facts={"occurred_date": "2026-01-01", "actual_count": 15},
    )

    mat = ppt_builder.collect_project_ppt_materials(
        conn,
        p["id"],
        date_start="2026-06-01",
        date_end="2026-06-30",
    )
    assert mat["included_count"] == 1
    assert [x["id"] for x in mat["included"]] == [u_ok["id"]]
    assert mat["skipped_count"] == 2
    assert [x["id"] for x in mat["pending_units"]] == [u_pending["id"]]
    assert u_old["id"] not in {x["id"] for x in mat["included"]}


def test_ppt_jobs_cleanup_expired_keeps_new_files(tmp_path, monkeypatch):
    jobs_dir = tmp_path / "ppt_jobs"
    jobs_dir.mkdir()
    monkeypatch.setenv("SW_PPT_JOBS_DIR", str(jobs_dir))

    old_ts = time.time() - 8 * 86400
    old_files = []
    for name in ("old.json", "old.pptx", "old.json.tmp"):
        f = jobs_dir / name
        f.write_text("old", encoding="utf-8")
        os.utime(f, (old_ts, old_ts))
        old_files.append(f)

    new_json = jobs_dir / "new.json"
    new_pptx = jobs_dir / "new.pptx"
    new_json.write_text("new", encoding="utf-8")
    new_pptx.write_text("new", encoding="utf-8")
    other = jobs_dir / "keep.txt"
    other.write_text("keep", encoding="utf-8")
    os.utime(other, (old_ts, old_ts))

    removed = ppt_jobs._cleanup_expired_jobs(max_age_days=7)
    assert removed == 3
    for f in old_files:
        assert not f.exists()
    assert new_json.exists() and new_pptx.exists()
    assert other.exists()


def test_ppt_skill_loads_yaml_constraints():
    from engine.v7.ppt.skill import get_purpose_skill, list_available_skills

    skills = list_available_skills()
    assert {"evaluation", "publicity", "progress", "party"}.issubset(set(skills))

    pub = get_purpose_skill("publicity")
    assert pub["hide_expense_by_default"] is True
    assert pub["allow_empty_story_slide"] is False
    assert pub["story_focus"] == "resident_voice"
    assert isinstance(pub["max_bullet_chars"], int) and pub["max_bullet_chars"] > 0
    assert isinstance(pub["max_bullets_per_slide"], int) and pub["max_bullets_per_slide"] > 0
    assert "cover" in pub["default_sequence"] and "closing" in pub["default_sequence"]

    ev = get_purpose_skill("evaluation")
    assert ev["hide_expense_by_default"] is False
    assert ev["label"] == "中期 / 末期评估汇报"


def test_ppt_build_deck_spec_empty_story_and_custom_prompt_in_brief(v7_ctx):
    _client, conn, _user, _tmp = v7_ctx
    p = repo.create_project(conn, slug="PPTSPEC", name="DeckSpec 测试项目")
    repo.create_unit(
        conn,
        project_id=p["id"],
        title="只有实到人数无素材活动",
        seq_no=1,
        initial_facts={"occurred_date": "2026-06-10", "actual_count": 18},
    )

    mat = ppt_builder.collect_project_ppt_materials(conn, p["id"])
    custom = "请重点突出居民参与感与后续计划"
    spec = ppt_builder.build_deck_spec(mat, purpose="evaluation", custom_prompt=custom)

    assert spec["purpose"] == "evaluation"
    assert spec["template_id"] == "huadu_classic"
    assert custom in spec["narrative_brief"]

    layouts = [s["layout"] for s in spec["slides"]]
    assert layouts[0] == "cover"
    assert layouts[-1] == "closing"
    assert "story_case" not in layouts
    assert layouts.count("kpi_overview") == 1
    assert "alignment_2col" in layouts
    assert "org_tier_chart" not in layouts
    assert "finance_percent" in layouts
    assert "timeline_with_reflection" in layouts

    cover = spec["slides"][0]
    assert custom not in cover["subtitle"]
    assert "写作风格" not in cover["subtitle"]
    assert "1" in cover["subtitle"]
    assert isinstance(cover["payload"].get("cover_highlights"), dict)

    # 有实质内容时才生成 story_case，且 llm_plan_fn 不篡改真实事实字段
    repo.create_unit(
        conn,
        project_id=p["id"],
        title="有亮点活动",
        seq_no=2,
        initial_facts={
            "occurred_date": "2026-06-12",
            "actual_count": 33,
            "location": "花都广场",
            "highlights": ["现场居民积极参与互动"],
        },
    )
    mat2 = ppt_builder.collect_project_ppt_materials(conn, p["id"])
    spec2 = ppt_builder.build_deck_spec(mat2, purpose="publicity")
    story_slides = [s for s in spec2["slides"] if s["layout"] == "story_case"]
    assert len(story_slides) == 1

    def _fake_plan(deck_spec, narrative_brief):
        out = _json.loads(_json.dumps(deck_spec, ensure_ascii=False))
        for s in out["slides"]:
            if s["layout"] == "story_case":
                s["title"] = "优化后的故事标题"
                s["payload"]["bullets"] = ["优化要点一"]
                s["payload"]["actual_count"] = 999999
                s["payload"]["occurred_date"] = "1999-01-01"
        return out

    spec3 = ppt_builder.build_deck_spec(mat2, purpose="publicity", llm_plan_fn=_fake_plan)
    st3 = [s for s in spec3["slides"] if s["layout"] == "story_case"][0]
    assert st3["title"] == "优化后的故事标题"
    assert st3["payload"]["bullets"] == ["优化要点一"]
    assert st3["payload"]["actual_count"] == 33
    assert st3["payload"]["occurred_date"] == "2026-06-12"


def test_ppt_generate_via_four_layer_framework_valid_pptx(v7_ctx):
    import zipfile

    _client, conn, _user, _tmp = v7_ctx
    p = repo.create_project(conn, slug="PPTGEN", name="四层框架生成项目")
    repo.create_unit(
        conn,
        project_id=p["id"],
        title="框架生成活动",
        seq_no=1,
        initial_facts={
            "occurred_date": "2026-06-15",
            "actual_count": 25,
            "location": "社区中心",
            "highlights": ["居民满意度高"],
        },
    )

    data, filename, meta = ppt_builder.generate_project_ppt_bytes(conn, p["id"])
    assert isinstance(data, bytes) and len(data) > 0
    assert zipfile.is_zipfile(__import__("io").BytesIO(data)) is True
    assert filename.endswith(".pptx")
    assert meta["included_count"] == 1
    assert meta["slide_count"] >= 4
    assert meta["skipped_count"] == 0

    # plan_project_ppt 可先预览大纲再渲染
    outline = ppt_builder.plan_project_ppt(conn, p["id"], purpose="party")
    assert outline["purpose"] == "party"
    assert any(s["layout"] == "story_case" for s in outline["slides"])


def test_ppt_sky_bright_and_new_layouts_render_valid_pptx():
    from engine.v7.ppt import render_deck_bytes, verify_pptx_bytes
    from engine.v7.ppt.renderer import LAYOUT_RENDERERS, TEMPLATE_PRESETS

    assert "sky_bright" in TEMPLATE_PRESETS
    assert TEMPLATE_PRESETS["sky_bright"]["label"] == "亮色调 · 浅天蓝清爽风"
    for layout in ("alignment_2col", "org_tier_chart", "finance_percent", "timeline_with_reflection"):
        assert layout in LAYOUT_RENDERERS

    slides = [
        {
            "id": "p01",
            "layout": "alignment_2col",
            "bento_grid": "two_col",
            "kicker": "目标 · 交账",
            "title": "目标与落地对照",
            "subtitle": "左右双卡",
            "payload": {
                "left_title": "项目目标与指标",
                "left_items": ["指标一：目标 3 场"],
                "right_title": "实际落地逐项交账",
                "right_items": ["2026-06-10｜活动一｜中心｜实到 20 人"],
            },
            "speaker_notes": "这一页左右对照看目标与落地，左侧是项目指标，右侧是逐项交账，数据均来自台账，便于现场核对。",
            "data_sources": ["项目指标表", "已开展活动硬校验台账"],
        },
        {
            "id": "p02",
            "layout": "org_tier_chart",
            "bento_grid": "two_col",
            "kicker": "组织 · 梯队",
            "title": "四级治理梯队",
            "subtitle": "指导层到共治参与主体",
            "payload": {
                "tiers": [
                    {"key": "guidance", "label": "指导层", "desc": "把方向定标准"},
                    {"key": "council", "label": "统筹层", "desc": "统筹资源进度"},
                    {"key": "teams", "label": "执行专班", "desc": "一线落地留痕"},
                    {"key": "residents", "label": "共治参与主体", "desc": "共同参与评价"},
                ],
            },
            "speaker_notes": "这一页用四级治理梯队说明项目组织方式，指导层把方向，统筹层做协调，执行专班负责落地，共治主体共同参与评价。",
            "data_sources": ["项目组织架构与职责分工"],
        },
        {
            "id": "p03",
            "layout": "finance_percent",
            "bento_grid": "two_col",
            "kicker": "财务 · 百分比",
            "title": "经费与任务完成度",
            "subtitle": "只看百分比",
            "payload": {
                "cards": [
                    {"label": "预算执行率", "value": "50.0%", "note": "已发生 / 预算"},
                    {"label": "已开展任务占比", "value": "66.7%", "note": "2 / 3 场"},
                    {"label": "待执行占比", "value": "33.3%", "note": "收口阶段"},
                ],
                "bars": [
                    {"label": "预算执行进度", "pct": 50.0, "note": "已发生 / 预算"},
                    {"label": "任务完成进度", "pct": 66.7, "note": "已开展 / 总数"},
                ],
            },
            "speaker_notes": "经费部分只看百分比不看流水明细，当前预算执行率与任务完成度通过进度条展示，具体金额与凭证保留在项目台账中。",
            "data_sources": ["预算行汇总", "已发生经费汇总"],
        },
        {
            "id": "p04",
            "layout": "timeline_with_reflection",
            "bento_grid": "two_col",
            "kicker": "收口 · 反思",
            "title": "时间坐标线与短板反思",
            "subtitle": "排期与下一步",
            "payload": {
                "nodes": [
                    {"date": "2026-07-01", "title": "活动待开展", "location": "中心"},
                    {"date": "2026-07-15", "title": "结项归档", "location": "档案室"},
                ],
                "gaps": ["尚有 1 场活动待开展", "部分活动缺少现场照片"],
                "next_steps": ["按时间轴推进待开展活动", "补齐台账与归档材料"],
            },
            "speaker_notes": "最后看时间坐标与反思，上半区是排期节点，下半区左侧梳理短板，右侧列出下一步计划，请重点关注收口节点。",
            "data_sources": ["待开展活动排期", "当前短板与下一步安排"],
        },
    ]
    spec = {
        "title": "亮色调测试",
        "template_id": "sky_bright",
        "purpose": "evaluation",
        "footer_left": "测试项目 | 亮色调",
        "slides": slides,
    }
    data, count = render_deck_bytes(spec)
    assert count == 4
    assert __import__("zipfile").is_zipfile(__import__("io").BytesIO(data))
    report = verify_pptx_bytes(data, expected_pages=4)
    assert report["zip_ok"] is True
    assert report["slide_count"] == 4
    assert report["notes_complete_count"] == report["slide_count"]
    assert report["ok"] is True


def test_ppt_plan_route_json_and_zero_token_render_roundtrip(v7_ctx, monkeypatch):
    from engine.v7.ppt import render_from_deck_spec, verify_pptx_bytes

    client, conn, _user, _tmp = v7_ctx
    monkeypatch.delenv("SW_ENABLE_PPT", raising=False)
    p = repo.create_project(conn, slug="PPTPLAN", name="Plan 接口测试项目", total_budget=10000.0)
    repo.create_unit(
        conn,
        project_id=p["id"],
        title="计划接口活动",
        seq_no=1,
        initial_facts={
            "occurred_date": "2026-06-15",
            "actual_count": 25,
            "location": "活动中心",
            "highlights": ["居民积极参与互动"],
        },
    )
    r = client.post(
        f"/api/v7/projects/{p['id']}/ppt/plan",
        json={"purpose": "evaluation", "template_id": "sky_bright"},
    )
    assert r.status_code == 200, r.text
    spec = r.json()
    assert spec["purpose"] == "evaluation"
    assert spec["slides"][0]["layout"] == "cover"
    assert all("data_sources" in s and "speaker_notes" in s for s in spec["slides"])
    assert all("id" in s and "bento_grid" in s for s in spec["slides"])
    # 必须可纯 JSON 序列化（不含 bytes）
    dumped = _json.dumps(spec, ensure_ascii=False)
    assert "brief_image_blobs" not in dumped
    assert "brief_images" not in dumped

    # 修改标题后 0-Token 渲染，原样反映到 pptx 文本中
    spec["slides"][0]["title"] = "改后封面标题ABC"
    data, report = render_from_deck_spec(spec)
    assert report["zip_ok"] is True
    assert report["slide_count"] == len(spec["slides"])
    assert report["notes_complete_count"] == report["slide_count"]
    assert report["ok"] is True
    import io as _io
    import zipfile as _zipfile

    with _zipfile.ZipFile(_io.BytesIO(data)) as zf:
        slide1 = zf.read("ppt/slides/slide1.xml").decode("utf-8", errors="replace")
    assert "改后封面标题ABC" in slide1
    # 直接质检返回报告结构完整
    again = verify_pptx_bytes(data, expected_pages=report["slide_count"])
    assert again["notes_complete_count"] == again["slide_count"]


def test_ppt_plan_route_disabled_returns_503(v7_ctx, monkeypatch):
    client, conn, _user, _tmp = v7_ctx
    p = repo.create_project(conn, slug="PPTPLAN0", name="Plan 关闭测试项目")
    monkeypatch.setenv("SW_ENABLE_PPT", "0")
    r = client.post(f"/api/v7/projects/{p['id']}/ppt/plan", json={})
    assert r.status_code == 503
    assert "PPT 模块已关闭" in r.text


def test_ppt_master_template_cloning_preserves_deco_and_notes(tmp_path, monkeypatch):
    import io as _io
    from pptx import Presentation
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Inches
    from engine.v7.ppt import render_from_deck_spec

    tpl_dir = tmp_path / "tpls"
    tpl_dir.mkdir()
    tpl_path = tpl_dir / "custom_master.pptx"

    tpl_prs = Presentation()
    tpl_prs.slide_width = Inches(13.333)
    tpl_prs.slide_height = Inches(7.5)
    blank = tpl_prs.slide_layouts[6]

    s0 = tpl_prs.slides.add_slide(blank)
    marker = s0.shapes.add_shape(MSO_SHAPE.OVAL, Inches(0.2), Inches(0.2), Inches(1.0), Inches(1.0))
    marker.name = "master_arc_marker"
    # 触发备注页占位符初始化
    _ = s0.notes_slide.notes_text_frame

    s1 = tpl_prs.slides.add_slide(blank)
    line = s1.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.5), Inches(7.1), Inches(12.3), Inches(0.05))
    line.name = "master_footer_line"

    s2 = tpl_prs.slides.add_slide(blank)
    closing_deco = s2.shapes.add_shape(MSO_SHAPE.OVAL, Inches(10.0), Inches(4.0), Inches(2.0), Inches(2.0))
    closing_deco.name = "master_closing_marker"

    tpl_prs.save(str(tpl_path))
    monkeypatch.setenv("SW_PPT_TEMPLATES_DIR", str(tpl_dir))

    spec = {
        "title": "真母版克隆测试",
        "template_id": "custom_master",
        "purpose": "evaluation",
        "footer_left": "测试项目",
        "slides": [
            {
                "id": "p01",
                "layout": "cover",
                "bento_grid": "hero",
                "kicker": "评估汇报",
                "title": "封面标题",
                "subtitle": "写作风格：务实",
                "payload": {"project_short": "测试项目", "range_text": "2026-07 至 2026-12"},
                "speaker_notes": "这是封面页的串台词，介绍项目背景、汇报目的与整体结构，便于评委快速把握核心内容。",
                "data_sources": ["项目基本信息表"],
            },
            {
                "id": "p02",
                "layout": "kpi_overview",
                "bento_grid": "three_col",
                "kicker": "核心数据",
                "title": "关键指标总览",
                "subtitle": "截至中期",
                "payload": {
                    "cards": [
                        {"label": "已开展场次", "value": "8", "note": "已完成"},
                        {"label": "覆盖人次", "value": "240", "note": "累计"},
                        {"label": "预算执行", "value": "50%", "note": "中期"},
                    ],
                },
                "speaker_notes": "这一页汇报关键指标总览，展示已开展场次、累计覆盖人次与预算执行率，数据来源于台账。",
                "data_sources": ["已开展活动台账"],
            },
            {
                "id": "p03",
                "layout": "closing",
                "bento_grid": "hero",
                "kicker": "",
                "title": "感谢聆听",
                "subtitle": "敬请指正",
                "payload": {"project_short": "测试项目", "project_name": "测试项目全称", "range_text": "2026-07 至 2026-12"},
                "speaker_notes": "汇报至此结束，感谢各位领导与专家指导，下面进入交流答疑环节，请大家批评指正。",
                "data_sources": ["项目结语"],
            },
        ],
    }

    data, report = render_from_deck_spec(spec)
    assert report["zip_ok"] is True
    assert report["ok"] is True
    assert report["slide_count"] == 3
    assert report["notes_complete_count"] == 3

    out_prs = Presentation(_io.BytesIO(data))
    assert len(out_prs.slides) == 3
    assert any(sh.name == "master_arc_marker" for sh in out_prs.slides[0].shapes)
    assert any(sh.name == "master_closing_marker" for sh in out_prs.slides[2].shapes)


def test_ppt_collector_sanitizes_stubs_sorts_pending_and_extracts_docx_photos(v7_ctx):
    import io as _io
    import zipfile as _zipfile
    from docx import Document
    from PIL import Image
    from engine.v7 import blob_store
    from engine.v7.ppt import render_from_deck_spec

    _client, conn, _user, tmp_path = v7_ctx
    blobs_root = tmp_path / "blobs"
    blobs_root.mkdir(exist_ok=True)
    p = repo.create_project(conn, slug="PPTHYG", name="数据清洗与内嵌图测试项目", total_budget=50000.0)
    repo.replace_indicators(
        conn,
        p["id"],
        [
            {"name": "走访调研", "target_units": 1, "target_sessions": 1},
            {"name": "爱邻议事会", "target_units": 3, "target_sessions": 1},
        ],
    )

    u1 = repo.create_unit(
        conn,
        project_id=p["id"],
        title="走访调研-第一期",
        seq_no=1,
        initial_facts={
            "occurred_date": "2026-07-14",
            "location": "参与对象：",
            "actual_count": 20,
            "highlights": [
                "# 07-简报 > 类型：Word 文档 | 大小：41.5 MB | 修改：2026-11-23 > 原件：[[07-简报.doc]]",
                "走访调研-第一期顺利开展，居民积极参与",
            ],
        },
    )
    # 生成含真实内嵌大图与抬头套话的 .docx 简报
    img_buf = _io.BytesIO()
    Image.new("RGB", (640, 480), (40, 120, 110)).save(img_buf, format="JPEG", quality=92)
    # 确保 > 5000 bytes
    if len(img_buf.getvalue()) < 6000:
        import random
        rng = random.Random(42)
        px = bytes(rng.getrandbits(8) for _ in range(300 * 200 * 3))
        im_noisy = Image.frombytes("RGB", (300, 200), px)
        img_buf = _io.BytesIO()
        im_noisy.save(img_buf, format="JPEG", quality=90)

    doc = Document()
    doc.add_paragraph("项目服务简报")
    doc.add_paragraph("成都市益嘉仁社会工作服务中心 2026年07月14日")
    doc.add_paragraph("走访调研-第一期")
    doc.add_paragraph("社工白天走店铺、夜里走夜市，收集居民与商户核心诉求共 11 条。")
    doc.add_picture(_io.BytesIO(img_buf.getvalue()))
    doc_buf = _io.BytesIO()
    doc.save(doc_buf)
    doc_bytes = doc_buf.getvalue()

    asset = blob_store.put_blob(
        conn,
        doc_bytes,
        orig_filename="07-简报.docx",
        project_id=p["id"],
        unit_id=u1["id"],
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        blobs_root=blobs_root,
    )
    repo.upsert_deliverable(conn, project_id=p["id"], unit_id=u1["id"], deliverable_key="brief", current_asset_id=asset["id"])

    # 未开展活动：故意乱序插入日期
    repo.create_unit(conn, project_id=p["id"], title="爱邻议事会-第二期", seq_no=2, initial_facts={"occurred_date": "2027-03-15"})
    repo.create_unit(conn, project_id=p["id"], title="爱邻议事会-第一期", seq_no=3, initial_facts={"occurred_date": "2027-01-15"})
    repo.create_unit(conn, project_id=p["id"], title="爱邻议事会-第三期", seq_no=4, initial_facts={"occurred_date": "2027-02-15"})

    mat = ppt_builder.collect_project_ppt_materials(conn, p["id"], blobs_root=blobs_root)
    inc = mat["included"][0]
    assert inc["location"] == ""
    assert inc["highlights"] == []
    assert "原件：" not in inc["brief_excerpt"]
    assert "项目服务简报" not in inc["brief_excerpt"]
    assert "社会工作服务中心" not in inc["brief_excerpt"]
    assert "11 条" in inc["brief_excerpt"]
    assert len(inc["brief_photo_refs"]) == 1
    assert inc["photos"][0]["docx_member"].startswith("word/media/")
    assert [u["occurred_date"] for u in mat["pending_units"]] == ["2027-01-15", "2027-02-15", "2027-03-15"]
    assert mat["hero_photo"] is not None

    # 指标进度按标题最长匹配回填
    prog = {x["name"]: x for x in mat["indicator_progress"]}
    assert prog["走访调研"]["done"] == 1 and prog["走访调研"]["target"] == 1
    assert prog["爱邻议事会"]["done"] == 0 and prog["爱邻议事会"]["target"] == 3

    # 可纯 JSON 序列化，且渲染时真实嵌入 docx 图片
    spec = ppt_builder.build_deck_spec(mat, purpose="evaluation", include_pending_slide=True)
    _json.dumps(spec, ensure_ascii=False)
    assert all(s["layout"] != "pending_schedule" for s in spec["slides"])  # <=4 待办不重复页

    data, report = render_from_deck_spec(spec, blobs_root=blobs_root)
    assert report["ok"] is True
    assert report["pic_count"] >= 1
    assert report["prompt_placeholder_count"] == 0


def test_ppt_p0_p1_layout_hygiene_and_dual_photo(tmp_path):
    import io as _io
    import random
    import zipfile as _zipfile
    from PIL import Image
    from engine.v7.ppt import render_deck_bytes, verify_pptx_bytes

    blobs_root = tmp_path / "blobs"
    blobs_root.mkdir()
    photo_refs = []
    for idx in range(2):
        px = bytes(random.Random(10 + idx).getrandbits(8) for _ in range(240 * 180 * 3))
        buf = _io.BytesIO()
        Image.frombytes("RGB", (240, 180), px).save(buf, format="JPEG", quality=88)
        rel = f"test_{idx}.jpg"
        out = blobs_root / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(buf.getvalue())
        photo_refs.append({"blob_rel_path": f"blobs/{rel}", "orig_filename": f"test_{idx}.jpg"})

    mat = {
        "project": {
            "id": "p_test",
            "name": "测试项目",
            "short_name": "测试项目",
            "period_start": "2026-07-01",
            "period_end": "2027-03-31",
            "total_budget": 69800.0,
        },
        "date_start": "",
        "date_end": "",
        "indicators": [{"id": "i1", "name": "共治行动", "target_units": 2}],
        "indicator_progress": [{"id": "i1", "name": "共治行动", "done": 2, "target": 2, "pct": 100.0}],
        "hero_photo": {**photo_refs[0], "caption": "共治行动 · 现场实景"},
        "budget_lines": [],
        "included": [
            {
                "id": "u1",
                "title": "共治行动-第一期",
                "occurred_date": "2026-11-10",
                "location": "民乐北巷",
                "target_audience": "居民",
                "actual_count": 19,
                "volunteer_count": 5,
                "satisfaction_score": None,
                "expense_total": 0.0,
                "highlights": ["完成通道疏通与标线施划。"],
                "notes": [],
                "photos": photo_refs,
                "brief_excerpt": "",
            },
            {
                "id": "u2",
                "title": "无图记录活动",
                "occurred_date": "2026-11-12",
                "location": "",
                "target_audience": "商户",
                "actual_count": 0,
                "volunteer_count": 0,
                "satisfaction_score": None,
                "expense_total": 0.0,
                "highlights": ["建立商户共治名册与公约清单。"],
                "notes": [],
                "photos": [],
                "brief_excerpt": "",
            },
        ],
        "pending_units": [
            {"id": f"p{i}", "seq_no": i, "title": f"待办{i}", "occurred_date": f"2027-0{i}-15", "location": ""}
            for i in range(1, 5)
        ],
        "included_count": 2,
        "skipped_count": 4,
        "stats": {
            "activity_count": 2,
            "total_actual": 19,
            "total_volunteers": 5,
            "total_expense": 2851.0,
            "avg_satisfaction": None,
            "total_units": 6,
            "completion_pct": 33.3,
            "total_budget": 69800.0,
            "budget_exec_pct": 4.1,
            "evidence_sources": ["已开展活动硬校验台账"],
        },
    }

    spec = ppt_builder.build_deck_spec(mat, purpose="evaluation", include_pending_slide=True)
    layouts = [s["layout"] for s in spec["slides"]]
    assert "pending_schedule" not in layouts  # 4 个待办已在 timeline_with_reflection 中展示

    fin = next(s for s in spec["slides"] if s["layout"] == "finance_percent")
    for b in fin["payload"]["bars"]:
        assert "¥" not in str(b.get("note") or "")

    data, count = render_deck_bytes(spec, blobs_root=blobs_root)
    report = verify_pptx_bytes(data, expected_pages=count)
    assert report["ok"] is True
    assert report["prompt_placeholder_count"] == 0
    # hero_photo (1) + dual photo story (2) >= 3
    assert report["pic_count"] >= 3

    # 确认财务页 slide 正文不含 ¥ 金额
    fin_idx = layouts.index("finance_percent") + 1
    with _zipfile.ZipFile(_io.BytesIO(data)) as zf:
        fin_xml = zf.read(f"ppt/slides/slide{fin_idx}.xml").decode("utf-8", errors="replace")
    assert "¥" not in fin_xml

    # 确认 0 图 story_case 渲染不含图片Prompt占位符
    story_no_pic = [s for s in spec["slides"] if s["layout"] == "story_case" and not s["payload"].get("photos")]
    assert len(story_no_pic) == 1

