"""针对客户端反馈 4 项 API 改进的单元测试。"""
import time
from pathlib import Path
from docx import Document

from api.routes.agent import api_sw_run, api_sw_task
from api.routes.materials import api_captions_fill
from api.shared.domain import activity_meta_or_404
from engine import activities as _activities


def test_pair_planned_includes_actual_dirname():
    planned = [{"dirname": "21-安全隐患专项排查-尚西花郡"}]
    existing = ["24-安全隐患专项排查-尚西花郡"]
    out, missing, extra = _activities.pair_planned(planned, existing)
    assert len(out) == 1
    assert out[0]["existing"] == "24-安全隐患专项排查-尚西花郡"
    assert out[0]["actual_dirname"] == "24-安全隐患专项排查-尚西花郡"
    assert missing == []
    assert extra == []


def test_activity_meta_or_404_fallback_by_key(tmp_path, monkeypatch):
    from engine import projects as _projects
    proj = tmp_path / "测试项目"
    act = proj / "活动" / "24-安全隐患专项排查-尚西花郡"
    act.mkdir(parents=True)
    (proj / "project.yaml").write_text("name: 测试项目\nshort: test\n", encoding="utf-8")
    (act / "activity.yaml").write_text("name: 安全隐患专项排查-尚西花郡\n", encoding="utf-8")
    monkeypatch.setattr(_projects, "PROJECTS_ROOT", str(tmp_path))

    admin = {"id": 1, "role": "admin", "projects": {}}
    act_dir, _meta = activity_meta_or_404("测试项目", "21-安全隐患专项排查-尚西花郡", admin)
    assert act_dir.name == "24-安全隐患专项排查-尚西花郡"


def test_sw_run_async_and_task_polling(monkeypatch):
    monkeypatch.setattr("api.routes.agent._sw_run_impl", lambda body, req, conn, user, **kw: {"ok": True, "echo": body.get("activity")})

    resp = api_sw_run({"project": "p", "activity": "a", "async": True}, None, None, {"id": 1, "role": "editor"})
    assert resp.status_code == 202
    import json
    data = json.loads(resp.body)
    task_id = data["task_id"]

    # 其他非 admin 用户查询必须 403（P0-1 IDOR 防护）
    import pytest
    from api.errors import ApiError
    with pytest.raises(ApiError) as exc:
        api_sw_task(task_id, {"id": 2, "role": "editor"})
    assert exc.value.status_code == 403

    for _ in range(20):
        t = api_sw_task(task_id, {"id": 1, "role": "editor"})
        if t["status"] == "done":
            assert t["result"] == {"ok": True, "echo": "a"}
            break
        time.sleep(0.05)
    else:
        raise AssertionError("async task did not finish in time")


def test_sw_capabilities_exposes_git_sha_and_started_at():
    from api.routes.agent import api_sw_capabilities
    caps = api_sw_capabilities()
    assert "git_sha" in caps and isinstance(caps["git_sha"], str)
    assert "started_at" in caps and isinstance(caps["started_at"], float)


def test_captions_fill_merge_preserves_existing_body(tmp_path, monkeypatch):
    from api.shared import domain as _domain
    from engine import projects as _projects

    proj = tmp_path / "projects" / "测试项目"
    act = proj / "活动" / "01-测试活动"
    act.mkdir(parents=True)
    (proj / "project.yaml").write_text("name: 测试项目\nshort: test\n", encoding="utf-8")
    (act / "activity.yaml").write_text("name: 测试活动\n", encoding="utf-8")

    tpl_dir = tmp_path / "templates" / "library" / "益嘉仁"
    tpl_dir.mkdir(parents=True)
    tpl_path = tpl_dir / "简报.docx"
    doc = Document()
    doc.add_paragraph("正文：{{导语}}")
    doc.add_paragraph("图注：{{图注_1}}")
    doc.save(tpl_path)

    # 预先生成带正文的 dst
    dst_path = act / "07-简报.docx"
    doc2 = Document()
    doc2.add_paragraph("正文：这是已经生成的正文内容")
    doc2.add_paragraph("图注：{{图注_1}}")
    doc2.save(dst_path)

    monkeypatch.setattr(_projects, "PROJECTS_ROOT", str(tmp_path / "projects"))
    monkeypatch.setattr("api.routes.materials.find_template", lambda name, suite=None: tpl_path)

    admin = {"id": 1, "role": "admin", "projects": {}}
    out = api_captions_fill(
        "测试项目", "01-测试活动",
        {"template": "简报", "captions": [{"file": "a.jpg", "caption": "现场照片"}]},
        admin,
    )
    assert out["path"] == "07-简报.docx"
    merged_doc = Document(dst_path)
    texts = [p.text for p in merged_doc.paragraphs]
    assert "正文：这是已经生成的正文内容" in texts
    assert "图注：现场照片" in texts
