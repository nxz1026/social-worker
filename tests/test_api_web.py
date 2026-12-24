"""W1：Web 管理界面后端 API。

全部直接调用端点函数（不依赖 httpx / TestClient），外部调用
（LLM、飞书、Cognee）一律 monkeypatch；项目根与模板库用 tmp_path。
"""
from __future__ import annotations

import asyncio
import os
import zipfile
import sys
import types
from pathlib import Path

import pytest
import yaml
from docx import Document
from fastapi import BackgroundTasks
from fastapi.responses import FileResponse

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

import app  # noqa: E402
from api.routes.activities import api_activity_detail  # noqa: E402
from api.routes.materials import (api_activity_fill, api_images_fill,
                                  api_activity_llm, api_activity_llm_fill,
                                  api_llm_progress)
from api.routes.assets import (api_activity_delete_file, api_activity_download,  # noqa: E402
                               api_activity_files)
from api.routes import misc as _misc  # noqa: E402
from api.routes.misc import (  # noqa: E402
    api_cognee_datasets, api_cognee_index, api_dashboard, api_sync_feishu, api_templates)

ADMIN = {"id": 1, "username": "admin", "role": "admin",
         "projects": {"huimin": "write", "huadu": "write", "jili": "write"},
         "auth_type": "session"}
EDITOR = {"id": 2, "username": "editor", "role": "editor", "projects": {"huimin": "write"}}
VIEWER = {"id": 3, "username": "viewer", "role": "viewer", "projects": {"huimin": "readonly"}}


class _Req:
    """端点只用到 request.client.host。"""

    client = types.SimpleNamespace(host="127.0.0.1")
    headers: dict = {}


@pytest.fixture(autouse=True)
def _silent_audit(monkeypatch):
    """审计落库不在本工单范围，统一替成空操作。"""
    monkeypatch.setattr(app, "audit", lambda *a, **k: None)
    monkeypatch.setattr("api.shared.audit.audit", lambda *a, **k: None)


@pytest.fixture
def projects_root(tmp_path, monkeypatch):
    """三个项目：惠民 / 花都 / 激励，各带一份最小 yaml 与 活动/ 目录。"""
    root = tmp_path / "projects"
    for name, short in (("惠民项目", "huimin"), ("花都项目", "huadu"),
                        ("激励项目", "jili")):
        d = root / name
        (d / "活动").mkdir(parents=True)
        (d / f"{name}.yaml").write_text(
            yaml.safe_dump({"project": {"short": short, "code_rules": {}}},
                           allow_unicode=True, sort_keys=False),
            encoding="utf-8")
    monkeypatch.setattr(app._projects, "PROJECTS_ROOT", root)
    return root


def _activity(projects_root: Path, project: str, dirname: str,
              code: str = "CDYJR2026008-C-16110001", complete: bool = False) -> Path:
    """造一个活动目录：activity.yaml + 一个顶层文件 + 一个照片子目录。"""
    d = projects_root / project / "活动" / dirname
    d.mkdir(parents=True)
    meta = {"code": code, "status": "imported"}
    if complete:
        # 15 项全部标不适用 → check() 判 complete
        meta["not_applicable"] = list(range(1, 16))
    (d / "activity.yaml").write_text(
        yaml.safe_dump(meta, allow_unicode=True, sort_keys=False), encoding="utf-8")
    (d / "01-活动计划.docx").write_bytes(b"plan")
    photos = d / "11-活动照片"
    photos.mkdir()
    (photos / "a.jpg").write_bytes(b"img")
    return d


def _template_root(tmp_path: Path) -> Path:
    """造 <root>/templates/library。"""
    lib = tmp_path / "templates" / "library"
    lib.mkdir(parents=True)
    return lib


def _docx_template(path: Path, placeholders: list[str]) -> None:
    doc = Document()
    doc.add_paragraph("项目：{{项目名称}}")
    doc.add_paragraph("编号：{{项目编号}}")
    for key in placeholders:
        doc.add_paragraph("{{" + key + "}}")
    doc.save(str(path))


# ---------------- A. 项目管理 ----------------

def test_create_project_makes_dirs_and_yaml(projects_root):
    out = app.api_create_project(
        {"name": "新项目", "short": "newp",
         "code_rules": {"establish_month": 8}}, _Req(), ADMIN, None)

    target = projects_root / "新项目"
    assert out["ok"] is True
    for sub in ("方案", "协议", "报告", "活动", "其他"):
        assert (target / sub).is_dir()
    data = yaml.safe_load((target / "新项目.yaml").read_text(encoding="utf-8"))
    assert data["project"]["short"] == "newp"
    assert data["project"]["code_rules"]["establish_month"] == 8


def test_create_project_conflict_409(projects_root):
    app.api_create_project({"name": "新项目", "short": "newp"}, _Req(), ADMIN, None)
    with pytest.raises(app.HTTPException) as exc:
        app.api_create_project({"name": "新项目"}, _Req(), ADMIN, None)
    assert exc.value.status_code == 409


def test_create_project_rejects_traversal(projects_root):
    with pytest.raises(app.HTTPException) as exc:
        app.api_create_project({"name": "../逃逸"}, _Req(), ADMIN, None)
    assert exc.value.status_code == 400


def test_update_project_overwrites_yaml(projects_root):
    out = app.api_update_project(
        "惠民项目",
        {"project": {"short": "hm2", "code_rules": {"establish_month": 6}},
         "indicators": [{"name": "走访调研", "count": 2}]},
        _Req(), ADMIN, None)

    data = yaml.safe_load(Path(out["yaml"]).read_text(encoding="utf-8"))
    assert data["project"]["short"] == "hm2"
    assert data["indicators"][0]["count"] == 2


# ---------------- B. 活动管理 ----------------

def test_activity_detail(projects_root):
    _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    out = api_activity_detail("惠民项目", "01-走访调研-第一期", ADMIN)

    assert out["dirname"] == "01-走访调研-第一期"
    assert out["code"] == "CDYJR2026008-C-16110001"
    assert out["status"] == "imported"
    assert [f["name"] for f in out["files"]] == ["01-活动计划.docx", "activity.yaml"]
    assert out["dirs"] == [{"name": "11-活动照片", "count": 1}]
    assert len(out["check"]["items"]) == 15


def test_activity_detail_带活动日期(projects_root):
    """生成材料弹窗靠「活动时间_cn」把满意度表单的日期栏预填成活动日期。"""
    d = _activity(projects_root, "惠民项目", "02-爱邻议事会-第三期")
    (d / "activity.yaml").write_text(
        yaml.safe_dump({"活动时间": "2026-11-10"}, allow_unicode=True,
                       sort_keys=False),
        encoding="utf-8")

    out = api_activity_detail("惠民项目", "02-爱邻议事会-第三期", ADMIN)
    assert out["活动时间"] == "2026-11-10"
    assert out["活动时间_cn"] == "2026年11月10日"


def test_activity_files_sub(projects_root):
    _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    out = api_activity_files("惠民项目", "01-走访调研-第一期", "11-活动照片", ADMIN)
    assert out == [{"name": "a.jpg", "size": 3,
                    "mtime": out[0]["mtime"], "is_dir": False}]


def test_activity_files_traversal_400(projects_root):
    _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    with pytest.raises(app.HTTPException) as exc:
        api_activity_files("惠民项目", "01-走访调研-第一期", "../..", ADMIN)
    assert exc.value.status_code == 400


def test_download_traversal_400(projects_root):
    _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    with pytest.raises(app.HTTPException) as exc:
        api_activity_download("惠民项目", "01-走访调研-第一期",
                              "../../../../etc/passwd", ADMIN)
    assert exc.value.status_code == 400


def test_download_returns_file(projects_root):
    _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    resp = api_activity_download("惠民项目", "01-走访调研-第一期",
                                 "11-活动照片/a.jpg", ADMIN)
    assert isinstance(resp, FileResponse)
    assert Path(resp.path).name == "a.jpg"


def test_delete_file_moves_to_trash(projects_root):
    act = _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    out = api_activity_delete_file(
        "惠民项目", "01-走访调研-第一期", {"path": "01-活动计划.docx"},
        _Req(), ADMIN, None)

    assert out["ok"] is True
    assert not (act / "01-活动计划.docx").exists()
    assert (act / ".trash" / out["trash"].split("/")[1] / "01-活动计划.docx").is_file()


def test_viewer_write_403(projects_root):
    _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    with pytest.raises(app.HTTPException) as exc:
        api_activity_delete_file(
            "惠民项目", "01-走访调研-第一期", {"path": "01-活动计划.docx"},
            _Req(), VIEWER, None)
    assert exc.value.status_code == 403


def test_viewer_admin_endpoint_403(projects_root):
    with pytest.raises(app.HTTPException) as exc:
        app.api_create_project({"name": "x"}, _Req(), VIEWER, None)
    assert exc.value.status_code == 403


def test_editor_foreign_project_403(projects_root):
    _activity(projects_root, "花都项目", "01-走访调研-第一期")
    with pytest.raises(app.HTTPException) as exc:
        api_activity_detail("花都项目", "01-走访调研-第一期", EDITOR)
    assert exc.value.status_code == 403


# ---------------- C. 材料生成 ----------------

def test_templates_returns_15(tmp_path, monkeypatch):
    lib = _template_root(tmp_path) / "益嘉仁"
    lib.mkdir(parents=True, exist_ok=True)
    for seq in range(1, 16):
        suffix = ".xlsx" if seq % 3 == 0 else ".docx"
        (lib / f"模板{seq:02d}{suffix}").write_bytes(b"")
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    monkeypatch.setattr(app._fill, "scan_placeholders",
                        lambda p: ["{{项目名称}}", "{{活动名称}}"])

    out = api_templates(user=ADMIN)
    assert len(out) == 15
    assert out[0]["name"] == "模板01"
    assert out[0]["kind"] == "docx"
    assert out[0]["placeholders"] == ["{{项目名称}}", "{{活动名称}}"]
    assert any(item["kind"] == "xlsx" for item in out)


def test_fill_writes_output(tmp_path, projects_root, monkeypatch):
    lib = _template_root(tmp_path) / "益嘉仁"
    lib.mkdir(parents=True, exist_ok=True)
    _docx_template(lib / "简报.docx", [])
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    act = _activity(projects_root, "惠民项目", "01-走访调研-第一期")

    out = api_activity_fill(
        "惠民项目", "01-走访调研-第一期",
        {"template": "简报", "data": {"合计金额": "1000"},
         "output": "07-简报.docx"},
        _Req(), ADMIN, None)

    dst = act / out["path"]
    assert dst.is_file()
    assert out["filled"] >= 2
    assert "{{项目编号}}" not in "\n".join(p.text for p in Document(str(dst)).paragraphs)
    assert "1000" in "\n".join(p.text for p in Document(str(dst)).paragraphs)


def test_images_fill_把照片插进监督记录(tmp_path, projects_root, monkeypatch):
    """09-监督记录 的「活动图片」格要真的有图，不只是图注文字（2026-12-10）。"""
    from PIL import Image
    lib = _template_root(tmp_path) / "益嘉仁"
    lib.mkdir()
    _docx_template(lib / "监督记录.docx", ["活动图片_1", "活动图片_2"])
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    act = _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    photos = act / "11-活动照片资料"
    photos.mkdir()
    for name in ("a.jpg", "b.jpg"):
        Image.new("RGB", (200, 150), (10, 20, 30)).save(photos / name)

    out = api_images_fill(
        "惠民项目", "01-走访调研-第一期",
        {"template": "监督记录", "output": "09-监督记录.docx"},
        _Req(), ADMIN, None)

    assert out["images"] == 2
    dst = act / out["path"]
    with zipfile.ZipFile(dst) as z:
        xml = z.read("word/document.xml").decode("utf8")
    assert xml.count("<w:drawing>") == 2


def test_images_fill_按picked顺序插图(tmp_path, projects_root, monkeypatch):
    from PIL import Image
    lib = _template_root(tmp_path) / "益嘉仁"
    lib.mkdir()
    _docx_template(lib / "监督记录.docx", ["活动图片_1", "活动图片_2"])
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    act = _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    photos = act / "11-活动照片资料"
    photos.mkdir()
    for name in ("a.jpg", "b.jpg"):
        Image.new("RGB", (200, 150), (10, 20, 30)).save(photos / name)

    seen = {}
    real_build = app._caption.build_image_map
    monkeypatch.setattr(app._caption, "build_image_map",
                        lambda tpl, acts, mats=None: seen.update(
                            acts=[p.name for p in acts]) or
                        real_build(tpl, acts, mats))

    api_images_fill(
        "惠民项目", "01-走访调研-第一期",
        {"template": "监督记录", "picked": ["b.jpg", "a.jpg"],
         "output": "09-监督记录.docx"},
        _Req(), ADMIN, None)

    assert seen["acts"] == ["b.jpg", "a.jpg"]


def test_images_fill_非docx模板400(tmp_path, projects_root, monkeypatch):
    lib = _template_root(tmp_path) / "益嘉仁"
    lib.mkdir()
    (lib / "决算表.xlsx").write_bytes(b"")
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    _activity(projects_root, "惠民项目", "01-走访调研-第一期")

    with pytest.raises(app.HTTPException) as exc:
        api_images_fill(
            "惠民项目", "01-走访调研-第一期",
            {"template": "决算表"}, _Req(), ADMIN, None)
    assert exc.value.status_code == 400


def test_fill_without_code_400(tmp_path, projects_root, monkeypatch):
    lib = _template_root(tmp_path)
    _docx_template(lib / "简报.docx", [])
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    act = _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    (act / "activity.yaml").write_text("status: imported\n", encoding="utf-8")

    with pytest.raises(app.HTTPException) as exc:
        api_activity_fill("惠民项目", "01-走访调研-第一期",
                              {"template": "简报"}, _Req(), ADMIN, None)
    assert exc.value.status_code == 400


def test_llm_returns_result_without_writing(projects_root, monkeypatch):
    act = _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    before = {p.name for p in act.iterdir()}
    seen = {}

    def fake_write(task, facts, style="", **kwargs):
        seen.update({"task": task, "facts": facts, "style": style})
        # 端点会传 on_progress，替身要收下并回调一次，验证进度链路
        cb = kwargs.get("on_progress")
        if cb:
            cb("generating", 10)
            cb("done", 100)
        return {"导语": "测试导语", "目的": "测试目的"}

    monkeypatch.setattr(app._llm, "write", fake_write)
    out = api_activity_llm("惠民项目", "01-走访调研-第一期",
                               {"task": "brief", "style": "务实"}, _Req(), ADMIN, None)

    assert out["result"]["导语"] == "测试导语"
    assert seen["task"] == "brief" and seen["style"] == "务实"
    assert seen["facts"]["项目编号"] == "CDYJR2026008-C-16110001"
    # 不生成模板文件；但会写 _llm/<task>.json 留档（2026-11-23 加的，
    # 避免每次打开弹窗重新生成）。所以排除 _llm 后目录应无变化。
    after = {p.name for p in act.iterdir()} - {'_llm'}
    assert after == before, "除留档目录外不应产生文件"
    cache = act / '_llm' / 'brief.json'
    assert cache.is_file(), "生成结果应留档到 _llm/<task>.json"
    import json as _json
    saved = _json.loads(cache.read_text(encoding='utf-8'))
    assert saved["task"] == "brief" and saved["style"] == "务实"
    assert saved["result"]["导语"] == "测试导语"


def test_llm_fill_writes_output(tmp_path, projects_root, monkeypatch):
    lib = _template_root(tmp_path) / "益嘉仁"
    lib.mkdir(parents=True, exist_ok=True)
    _docx_template(lib / "简报.docx", ["导语"])
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    act = _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    # 端点在 llm.write 上会传 on_progress / context_block（冷化），替身要收下
    monkeypatch.setattr(app._llm, "write",
                        lambda task, facts, style="", **kw: {"导语": "AI 写的导语"})

    out = api_activity_llm_fill(
        "惠民项目", "01-走访调研-第一期",
        {"task": "brief", "template": "简报", "output": "07-简报.docx"},
        _Req(), ADMIN, None)

    dst = act / out["path"]
    assert dst.is_file()
    assert "AI 写的导语" in "\n".join(p.text for p in Document(str(dst)).paragraphs)
    assert out["generated"]["导语"] == "AI 写的导语"


def test_template_name_traversal_400(tmp_path, projects_root, monkeypatch):
    _template_root(tmp_path)
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    with pytest.raises(app.HTTPException) as exc:
        api_activity_fill("惠民项目", "01-走访调研-第一期",
                              {"template": "../简报"}, _Req(), ADMIN, None)
    assert exc.value.status_code == 400


# ---------------- D. 同步与检索 ----------------

def test_sync_feishu_schedules_background(projects_root, monkeypatch):
    called = []
    monkeypatch.setattr(_misc, "_run_feishu_sync", lambda projects, uid=None: called.extend(projects))
    bg = BackgroundTasks()

    out = api_sync_feishu({"project": "惠民项目"}, bg, _Req(), ADMIN, None)
    assert out["started"] is True
    assert [p["name"] for p in out["projects"]] == ["惠民项目"]
    assert called == []                    # 请求阶段不跑
    asyncio.run(bg())
    assert called == ["惠民项目"]           # 响应后才跑


def test_sync_feishu_unknown_project_404(projects_root):
    with pytest.raises(app.HTTPException) as exc:
        api_sync_feishu({"project": "不存在"}, BackgroundTasks(), _Req(), ADMIN, None)
    assert exc.value.status_code == 404


def test_cognee_index_schedules_background(projects_root, monkeypatch):
    called = []
    monkeypatch.setattr(_misc, "_run_cognee_index", lambda project: called.append(project))
    bg = BackgroundTasks()

    out = api_cognee_index({"project": ""}, bg, _Req(), ADMIN, None)
    assert out["started"] is True
    asyncio.run(bg())
    assert called == [""]


def test_cognee_datasets_with_stats(monkeypatch, tmp_path):
    # 2026-12-04 审计 P2：数据集列表按项目权限过滤，测试名要能在
    # projects/<name>/ 下存在（隔离到 tmp_path，不依赖生产目录）。
    from engine import projects as _proj

    (tmp_path / "惠民社区保障资金项目").mkdir()
    monkeypatch.setattr(_proj, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(app._cognee_index, "list_datasets",
                        lambda root: [{"id": "d1", "name": "惠民社区保障资金项目",
                                       "createdAt": "2026-11-18"}])
    monkeypatch.setattr(app._cognee_index, "graph_summary",
                        lambda root: {"d1": {"numNodes": 278}})
    monkeypatch.setattr(app._cognee_index, "data_count", lambda root, did: 69)

    out = api_cognee_datasets(ADMIN)
    assert out["total"] == 1
    assert out["items"][0] == {"id": "d1", "name": "惠民社区保障资金项目", "count": 69,
                               "nodes": 278, "created_at": "2026-11-18"}


def test_cognee_datasets_filtered_by_project_scope(monkeypatch, tmp_path):
    """审计 P2：零项目账号看不到任何数据集；只有 huimin 的只看得到 huimin。"""
    from engine import projects as _proj

    (tmp_path / "惠民社区保障资金项目").mkdir()
    (tmp_path / "花都社区保障资金项目").mkdir()
    monkeypatch.setattr(_proj, "PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr(app._cognee_index, "list_datasets",
                        lambda root: [{"id": "d1", "name": "惠民社区保障资金项目"},
                                      {"id": "d2", "name": "花都社区保障资金项目"}])
    monkeypatch.setattr(app._cognee_index, "graph_summary", lambda root: {})
    monkeypatch.setattr(app._cognee_index, "data_count", lambda root, did: 1)

    zero = {"id": 9, "username": "z", "role": "editor", "projects": {}}
    assert api_cognee_datasets(zero)["total"] == 0

    only = {"id": 9, "username": "z", "role": "editor",
            "projects": {"惠民社区保障资金项目": "readonly"}}
    names = [i["name"] for i in api_cognee_datasets(only)["items"]]
    assert names == ["惠民社区保障资金项目"]


def test_cognee_datasets_upstream_error_502(monkeypatch):
    def boom(root):
        raise RuntimeError("连接失败")

    monkeypatch.setattr(app._cognee_index, "list_datasets", boom)
    with pytest.raises(app.HTTPException) as exc:
        api_cognee_datasets(ADMIN)
    assert exc.value.status_code == 502


# ---------------- E. 仪表盘 ----------------

def test_dashboard_three_projects(projects_root):
    _activity(projects_root, "惠民项目", "01-走访调研-第一期", complete=True)
    _activity(projects_root, "花都项目", "02-爱邻议事会-第一期", complete=False)
    # 激励项目没有活动，也应出现在项目列表里

    out = api_dashboard(ADMIN)
    assert len(out["projects"]) == 3
    by_name = {p["name"]: p for p in out["projects"]}
    assert by_name["惠民项目"]["activity_total"] == 1
    assert by_name["惠民项目"]["activity_complete"] == 1
    assert by_name["花都项目"]["activity_total"] == 1
    assert by_name["花都项目"]["activity_complete"] == 0
    assert by_name["激励项目"]["activity_total"] == 0

    assert len(out["recent"]) == 2
    assert {r["activity"] for r in out["recent"]} == {
        "01-走访调研-第一期", "02-爱邻议事会-第一期"}


def test_dashboard_filters_by_scope(projects_root):
    out = api_dashboard(VIEWER)
    assert [p["short"] for p in out["projects"]] == ["huimin"]


def test_llm_progress_tracks_stages(projects_root, monkeypatch):
    """LLM 生成进度：running=false → 生成中 running=true → 完成回到 false。

    一次调用 100~240 秒，前端靠这个端点把「生成中」细化成具体阶段。
    """
    _activity(projects_root, "惠民项目", "01-走访调研-第一期")
    BASE = "/projects/惠民项目/activities/01-走访调研-第一期"
    USER = {"id": 1, "username": "admin", "role": "admin",
            "projects": {"惠民项目": "write"}}

    # 空闲
    assert api_llm_progress("惠民项目", "01-走访调研-第一期", USER) == {"running": False}

    # 生成期间：替身在回调里检查进度表已被写入
    seen = []

    def fake_write(task, facts, style="", **kwargs):
        cb = kwargs.get("on_progress")
        if cb:
            cb("generating", 10)
            seen.append(api_llm_progress("惠民项目", "01-走访调研-第一期", USER))
            cb("rewriting", 70)
            seen.append(api_llm_progress("惠民项目", "01-走访调研-第一期", USER))
        return {"导语": "x"}

    monkeypatch.setattr(app._llm, "write", fake_write)
    api_activity_llm("惠民项目", "01-走访调研-第一期", {"task": "plan"},
                     _Req(), USER, None)

    assert seen[0]["running"] is True and seen[0]["stage"] == "generating"
    assert seen[1]["stage"] == "rewriting" and seen[1]["percent"] == 70
    # 完成后必须清掉，否则前端永远显示生成中
    assert api_llm_progress("惠民项目", "01-走访调研-第一期", USER) == {"running": False}
