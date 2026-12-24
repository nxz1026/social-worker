"""E1：/api/sw/* Agent 接口层。

沿用仓库习惯：直接调用端点函数（不依赖 httpx / TestClient）。
数据库用最小 FakeConn（只实现 api_keys / users / user_projects 三条查询），
项目根、模板库、审计全部用 tmp_path + monkeypatch。
"""
from __future__ import annotations

import os
import sys
import types
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
import yaml
from docx import Document

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

import app  # noqa: E402
from api.admin import admin_update_user
from api.auth import api_sw_me
from api.routes import agent as agent_routes  # noqa: E402
from api.deps import can_write, project_access
from api.deps import check_project
from api.deps import current_user
from api.deps import require_admin
from api.shared.paths import safe_rel_path  # noqa: E402
import apikey  # noqa: E402

ADMIN = {"id": 1, "username": "admin", "role": "admin",
         "projects": {"community_a": "write", "community_b": "write"},
         "auth_type": "api_key"}
VIEWER = {"id": 3, "username": "viewer", "role": "viewer",
          "projects": {"community_a": "readonly"}, "auth_type": "api_key"}
# editor 才有全局写权限；项目级 readonly 用来验 READONLY
READONLY_EDITOR = {"id": 4, "username": "ro", "role": "editor",
                   "projects": {"community_a": "readonly"}, "auth_type": "api_key"}
EDITOR = {"id": 2, "username": "editor", "role": "editor",
          "projects": {"community_a": "write"}, "auth_type": "api_key"}

ACT = "11-共治行动-第一期"


class Req:
    """端点只用到 request.headers / request.client.host。"""

    def __init__(self, headers: dict | None = None):
        self.headers = headers or {}
        self.client = types.SimpleNamespace(host="127.0.0.1")


class FakeCursor:
    def __init__(self, conn):
        self.conn = conn
        self.rows: list[tuple] = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql, params=None):
        text = " ".join(str(sql).split()).lower()
        self.rows = []
        self.rowcount = 0
        if "from api_keys" in text:
            self.rows = [self.conn.key_row] if self.conn.key_row else []
        elif "from user_projects" in text:
            self.rows = list(self.conn.project_rows)
        elif "from users" in text:
            self.rows = [self.conn.user_row] if self.conn.user_row else []
        elif "update api_keys" in text:
            self.rowcount = 1 if self.conn.key_row else 0

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return list(self.rows)


class FakeConn:
    """假的 psycopg 连接：不连数据库，只按 SQL 关键字返回预设行。"""

    def __init__(self, *, key_row=None, user_row=None, projects=()):
        self.key_row = key_row
        self.user_row = user_row
        self.project_rows = list(projects)

    def cursor(self):
        return FakeCursor(self)

    def commit(self):
        pass


@pytest.fixture(autouse=True)
def _silent_audit(monkeypatch):
    monkeypatch.setattr(app, "audit", lambda *a, **k: None)
    monkeypatch.setattr("api.shared.audit.audit", lambda *a, **k: None)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """一个项目 + 一个活动 + 一个模板库。"""
    root = tmp_path / "projects"
    project = root / "A社区项目"
    (project / "活动" / ACT).mkdir(parents=True)
    (project / "A社区项目.yaml").write_text(
        yaml.safe_dump({"project": {"short": "community_a", "code_rules": {}}},
                       allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    (project / "活动" / ACT / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026008-C-16110001", "status": "imported"},
                       allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    lib = tmp_path / "templates" / "library" / "益嘉仁"
    lib.mkdir(parents=True)
    doc = Document()
    doc.add_paragraph("项目：{{项目名称}}")
    doc.add_paragraph("编号：{{项目编号}}")
    doc.add_paragraph("自定义：{{自定义}}")
    # 原来这里还有一次同名保存（brief → 简报.docx），把上面 3 个占位符覆盖成
    # 只剩 1 个；决算表改成简报后就暴露了这个重复写入。
    doc.save(str(lib / "简报.docx"))
    monkeypatch.setattr(app._projects, "PROJECTS_ROOT", root)
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    return root


def _key_row(*, revoked=None, expires=None, user_id=1, username="admin",
             role="admin", enabled=True, real_name="社工A"):
    return (7, user_id, expires, revoked, username, role, enabled, real_name)


# ---------------- 认证 ----------------

def test_no_auth_401():
    with pytest.raises(app.HTTPException) as exc:
        current_user(Req(), FakeConn())
    assert exc.value.status_code == 401


def test_wrong_key_401():
    with pytest.raises(app.HTTPException) as exc:
        current_user(Req({"authorization": "Bearer sk-sw-not-a-real-key"}),
                         FakeConn(key_row=None))
    assert exc.value.status_code == 401


def test_revoked_key_401():
    row = _key_row(revoked=datetime.now(timezone.utc))
    with pytest.raises(app.HTTPException) as exc:
        current_user(Req({"authorization": "Bearer sk-sw-revoked"}),
                         FakeConn(key_row=row))
    assert exc.value.status_code == 401


def test_expired_key_401():
    row = _key_row(expires=datetime.now(timezone.utc) - timedelta(days=1))
    with pytest.raises(app.HTTPException) as exc:
        current_user(Req({"x-api-key": "sk-sw-expired"}),
                         FakeConn(key_row=row))
    assert exc.value.status_code == 401


def test_valid_key_returns_user_with_project_dict():
    row = _key_row(expires=None)
    conn = FakeConn(key_row=row, user_row=(1, "admin", "admin", True),
                    projects=())
    user = current_user(Req({"authorization": "Bearer sk-sw-valid"}), conn)
    assert user["username"] == "admin"
    assert user["auth_type"] == "api_key"
    assert isinstance(user["projects"], dict)


def test_key_generate_and_hash_roundtrip():
    plain, digest, prefix = apikey.generate_key()
    assert plain.startswith("sk-sw-")
    assert len(plain) == len("sk-sw-") + 43
    assert prefix == plain[:12]
    assert digest == apikey.hash_key(plain)
    # 与标准 sha256 对齐，并验证不同输入产生不同哈希
    import hashlib
    assert apikey.hash_key(plain) == hashlib.sha256(plain.encode()).hexdigest()
    assert apikey.hash_key(plain) != apikey.hash_key(plain + "x")


# ---------------- 能力 / 权限 ----------------

def test_capabilities_no_auth():
    out = agent_routes.api_sw_capabilities()
    assert out["version"] == "1.0"
    assert out["auth"]["header"].startswith("Authorization: Bearer")
    paths = {item["path"] for item in out["endpoints"]}
    assert "/api/sw/run" in paths and "/api/sw/capabilities" not in paths
    assert out["endpoints"][0]["path"] == "/api/sw/activities"
    assert out["docs"]["skill"] == "/api/public/skill.md"
    assert out["docs"]["skill_alt"] == "/api/sw/skill"
    # 文风清单由 config/llm_style.yaml 驱动，新增文风不必改能力接口
    assert "轻松活泼" in out["llm"]["styles"]
    assert out["llm"]["default_style"] == "务实"
    assert "brief" in out["llm"]["tasks"]


def test_readonly_project_write_403_readonly(env):
    with pytest.raises(app.ApiError) as exc:
        agent_routes.api_sw_run(
            {"project": "A社区项目", "activity": ACT, "template": "简报"},
            Req(), None, READONLY_EDITOR)
    assert exc.value.status_code == 403
    assert exc.value.code == "READONLY"


def test_cross_project_403_forbidden(env):
    outsider = {"id": 9, "username": "out", "role": "editor",
                "projects": {"community_b": "write"}, "auth_type": "api_key"}
    with pytest.raises(app.ApiError) as exc:
        agent_routes.api_sw_run(
            {"project": "A社区项目", "activity": ACT, "template": "简报"},
            Req(), None, outsider)
    assert exc.value.code == "FORBIDDEN"


def test_project_name_and_short_match_each_other(env):
    """user_projects 存项目名或 short 都能互认（旧的 community_a/community_b 映射已移除）。"""
    (env / "A社区项目" / "A社区项目.yaml").write_text(
        yaml.safe_dump({"project": {"short": "A社区保障资金项目"}},
                       allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    by_short = {"id": 5, "username": "a", "role": "editor",
                "projects": {"A社区保障资金项目": "write"}}
    by_name = {"id": 6, "username": "b", "role": "editor",
               "projects": {"A社区项目": "readonly"}}
    # 存 short，传目录名
    assert can_write(by_short, "A社区项目") is True
    # 存目录名，传 short
    assert project_access(by_name, "A社区保障资金项目") == "readonly"
    # 旧英文别名不再兜底
    legacy = {"id": 7, "username": "c", "role": "editor",
              "projects": {"community_a": "write"}}
    assert can_write(legacy, "A社区项目") is False


def test_can_write_and_check_project(env):
    assert can_write(READONLY_EDITOR, "A社区项目") is False
    assert can_write(EDITOR, "A社区项目") is True
    assert can_write(ADMIN, "任意项目") is True
    with pytest.raises(app.ApiError) as exc:
        check_project(READONLY_EDITOR, "A社区项目", write=True)
    assert exc.value.code == "READONLY"


# ---------------- 一步生成 ----------------

def test_run_template_writes_file(env):
    out = agent_routes.api_sw_run(
        {"project": "A社区项目", "activity": ACT, "template": "简报",
         "data": {"自定义": "测试值"}, "output": "07-简报.docx"},
        Req(), None, ADMIN)
    dst = env / "A社区项目" / "活动" / ACT / "07-简报.docx"
    assert dst.is_file()
    assert out["ok"] is True
    assert out["path"] == f"活动/{ACT}/07-简报.docx"
    assert out["filled"] >= 3
    assert "测试值" in out["preview"]


def test_run_template_dry_run_does_not_write(env):
    out = agent_routes.api_sw_run(
        {"project": "A社区项目", "activity": ACT, "template": "简报",
         "dry_run": True},
        Req(), None, ADMIN)
    assert out["dry_run"] is True
    assert out["path"] == f"活动/{ACT}/07-简报.docx"   # 默认名带序号
    assert not (env / "A社区项目" / "活动" / ACT / "简报.docx").exists()


def test_run_task_uses_llm_and_default_template(env, monkeypatch):
    monkeypatch.setattr(
        app._llm, "write",
        lambda task, facts, style="", context_block="": {
            "自定义": "AI 生成内容", "_check": {"ok": True, "score": 100}})
    out = agent_routes.api_sw_run(
        {"project": "A社区项目", "activity": ACT, "task": "brief", "style": "务实"},
        Req(), None, ADMIN)
    assert "AI 生成内容" in out["preview"]
    assert out["self_check"]["ok"] is True
    assert (env / "A社区项目" / "活动" / ACT / "07-简报.docx").is_file()


def test_run_template_missing_code_is_code_missing(env):
    (env / "A社区项目" / "活动" / ACT / "activity.yaml").write_text(
        yaml.safe_dump({"status": "imported"}, allow_unicode=True),
        encoding="utf-8")
    with pytest.raises(app.ApiError) as exc:
        agent_routes.api_sw_run(
            {"project": "A社区项目", "activity": ACT, "template": "简报"},
            Req(), None, ADMIN)
    assert exc.value.code == "CODE_MISSING"


def test_run_template_not_found(env):
    with pytest.raises(app.ApiError) as exc:
        agent_routes.api_sw_run(
            {"project": "A社区项目", "activity": ACT, "template": "不存在的模板"},
            Req(), None, ADMIN)
    assert exc.value.code == "TEMPLATE_NOT_FOUND"


def test_sw_me_shape():
    out = api_sw_me(ADMIN)
    assert out["auth_type"] == "api_key"
    assert out["projects"]["community_a"] == "write"


def test_batch_check(env):
    out = agent_routes.api_sw_batch(
        {"action": "check", "project": "A社区项目", "activities": [ACT]},
        Req(), None, ADMIN)
    assert out["results"][0]["activity"] == ACT
    assert out["results"][0]["status"] == "ok"


def test_sw_task_missing_returns_404():
    """任务不存在时明确回 404 TASK_NOT_FOUND。"""
    with pytest.raises(app.ApiError) as exc:
        agent_routes.api_sw_task("t-not-exist", ADMIN)
    assert exc.value.status_code == 404
    assert exc.value.code == "TASK_NOT_FOUND"


# ---------------- 审计修复回归（2026-11-20） ----------------

def test_safe_rel_path_rejects_encoded_traversal(tmp_path):
    """审计 P1-6：`%2f` 编码后的 `..` 与绝对路径必须拒绝。"""
    from fastapi import HTTPException
    for bad in ["..%2f..%2fx.docx", "%2fescape.docx", "%252e%252e/x.docx", "../x.docx"]:
        with pytest.raises(HTTPException) as exc:
            safe_rel_path(tmp_path, bad)
        assert exc.value.status_code == 400, f"{bad} 应被拒绝"
    # 正常文件名仍然通过
    assert safe_rel_path(tmp_path, "ok.docx").name == "ok.docx"


def test_safe_rel_path_rejects_overlong_segment(tmp_path):
    """审计 P1-5：单段超 200 字节要 400，不能落到 500。"""
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as exc:
        safe_rel_path(tmp_path, "a" * 300 + ".docx")
    assert exc.value.status_code == 400
    assert safe_rel_path(tmp_path, "a" * 50 + ".docx").name.endswith(".docx")


def test_require_admin_blocks_api_key():
    """审计 P0-1：API Key 不能访问 /api/admin/*。"""
    from fastapi import HTTPException
    keyed = {"id": 4, "username": "admin", "role": "admin",
             "auth_type": "api_key", "projects": {}}
    with pytest.raises(HTTPException) as exc:
        require_admin(keyed)
    assert exc.value.status_code == 403
    assert "API Key" in str(exc.value.detail)

    # Web 会话仍可用
    session_user = {"id": 4, "username": "admin", "role": "admin",
                    "auth_type": "session", "projects": {}}
    assert require_admin(session_user) is session_user


def test_admin_cannot_disable_self():
    """不能禁用自己：禁用后 Web 与 API 都进不来（审计发现的实际事故）。

    直接调端点，验证 400 而不是靠条件推断。
    """
    from fastapi import HTTPException

    conn = _db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, username, role FROM users WHERE role='admin' "
                        "ORDER BY id LIMIT 1")
            row = cur.fetchone()
        if not row:
            pytest.skip("库里没有 admin")
        uid = row[0]
        admin_user = {"id": uid, "username": row[1], "role": "admin",
                      "auth_type": "session", "projects": {}}
        req = _fake_request()

        with pytest.raises(HTTPException) as exc:
            admin_update_user(uid, {"enabled": False}, req, conn, admin_user)
        assert exc.value.status_code == 400
        assert "不能禁用自己" in str(exc.value.detail)

        with pytest.raises(HTTPException) as exc2:
            admin_update_user(uid, {"role": "viewer"}, req, conn, admin_user)
        assert exc2.value.status_code == 400
        assert "管理员角色" in str(exc2.value.detail)

        # 确认库里状态没被改坏
        with conn.cursor() as cur:
            cur.execute("SELECT role, enabled FROM users WHERE id=%s", (uid,))
            role, enabled = cur.fetchone()
        assert role == "admin" and enabled is True
    finally:
        conn.close()


# ---------------- 跨项目一步检索活动 ----------------

@pytest.fixture
def multi_env(tmp_path, monkeypatch):
    """两个项目 + 多个已有/计划活动，覆盖关键词/编号/状态/权限隔离。"""
    root = tmp_path / "projects"

    p1 = root / "A社区项目"
    (p1 / "活动" / "11-共治行动-第一期").mkdir(parents=True)
    (p1 / "活动" / "12-政策宣讲-第二期").mkdir(parents=True)
    (p1 / "A社区项目.yaml").write_text(
        yaml.safe_dump({
            "project": {"short": "A社区简称", "code_rules": {}},
            "indicators": [
                {"name": "共治行动", "count": 2},
                {"name": "政策宣讲", "count": 2},
            ],
        }, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    (p1 / "活动" / "11-共治行动-第一期" / "activity.yaml").write_text(
        yaml.safe_dump({
            "活动名称": "共治邻里议事会",
            "code": "CDYJR2026008-C-1110001",
            "活动时间": "2026-11-10",
            "status": "imported",
            "workflow": {"stage": "submitted"},
        }, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    (p1 / "活动" / "12-政策宣讲-第二期" / "activity.yaml").write_text(
        yaml.safe_dump({
            "活动名称": "医保政策宣讲",
            "code": "CDYJR2026008-C-1115002",
            "活动时间": "2026-11-15",
            "status": "created",
            "workflow": {"stage": "approved"},
        }, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    p2 = root / "B社区项目"
    (p2 / "活动" / "01-端午包粽子-第一期").mkdir(parents=True)
    (p2 / "B社区项目.yaml").write_text(
        yaml.safe_dump({
            "project": {"short": "B社区简称", "code_rules": {}},
            "indicators": [{"name": "端午包粽子", "count": 1}],
        }, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )
    (p2 / "活动" / "01-端午包粽子-第一期" / "activity.yaml").write_text(
        yaml.safe_dump({
            "活动名称": "端午邻里情",
            "code": "CDYJR2026009-C-0601001",
            "活动时间": "2026-06-01",
            "status": "imported",
            "workflow": {"stage": "draft"},
        }, allow_unicode=True, sort_keys=False),
        encoding="utf-8",
    )

    monkeypatch.setattr(app._projects, "PROJECTS_ROOT", root)
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    return root


def test_sw_search_activities_filters(multi_env):
    # 默认全量（只扫磁盘已有）
    res = agent_routes.api_sw_search_activities(user=ADMIN)
    assert res["total"] == 3 and res["returned"] == 3
    assert all(item["exists"] is True for item in res["items"])

    # q 多词 AND（跨项目简称 + 活动名）
    res_q = agent_routes.api_sw_search_activities(q="A社区简称 议事会", user=ADMIN)
    assert res_q["total"] == 1
    assert res_q["items"][0]["dirname"] == "11-共治行动-第一期"
    assert res_q["items"][0]["name"] == "共治邻里议事会"

    # code 过滤
    res_code = agent_routes.api_sw_search_activities(code="1115002", user=ADMIN)
    assert res_code["total"] == 1
    assert res_code["items"][0]["dirname"] == "12-政策宣讲-第二期"

    # project 按简称 / 全名过滤
    assert agent_routes.api_sw_search_activities(project="B社区简称", user=ADMIN)["total"] == 1
    assert agent_routes.api_sw_search_activities(project="A社区项目", user=ADMIN)["total"] == 2
    assert agent_routes.api_sw_search_activities(project="B社区", user=ADMIN)["total"] == 1

    # status 同时匹配 status 和 workflow_stage
    assert agent_routes.api_sw_search_activities(status="imported", user=ADMIN)["total"] == 2
    res_wf = agent_routes.api_sw_search_activities(status="approved", user=ADMIN)
    assert res_wf["total"] == 1
    assert res_wf["items"][0]["workflow_stage"] == "approved"

    # limit 截断
    res_lim = agent_routes.api_sw_search_activities(limit=2, user=ADMIN)
    assert res_lim["total"] == 3 and res_lim["returned"] == 2


def test_sw_search_activities_include_planned_and_dedup(multi_env):
    res = agent_routes.api_sw_search_activities(
        project="A社区简称", include_planned=True, user=ADMIN)
    # A社区有 2 个已有目录（匹配 2 条指标），另外 2 条未建目录计划项 → 共 4 条不重复
    assert res["total"] == 4
    by_dir = {item["dirname"]: item for item in res["items"]}
    assert by_dir["11-共治行动-第一期"]["exists"] is True
    assert by_dir["11-共治行动-第一期"]["indicator"] == "共治行动"
    assert by_dir["12-政策宣讲-第二期"]["exists"] is True
    assert by_dir["12-政策宣讲-第二期"]["indicator"] == "政策宣讲"
    planned_only = [item for item in res["items"] if not item["exists"]]
    assert len(planned_only) == 2

    # 传 code/status 时未建目录项自然不匹配
    assert agent_routes.api_sw_search_activities(
        project="A社区简称", include_planned=True, code="CDYJR", user=ADMIN)["total"] == 2
    assert agent_routes.api_sw_search_activities(
        project="A社区简称", include_planned=True, status="submitted", user=ADMIN)["total"] == 1


def test_sw_search_activities_permission_isolation(multi_env):
    only_community_a = {
        "id": 21,
        "username": "ro_hm",
        "role": "editor",
        "projects": {"A社区简称": "readonly"},
        "auth_type": "api_key",
    }
    res = agent_routes.api_sw_search_activities(user=only_community_a)
    assert res["total"] == 2
    assert {item["project"] for item in res["items"]} == {"A社区项目"}
    assert all(item["access"] == "readonly" for item in res["items"])
    # 无权项目显式查询也返回空
    assert agent_routes.api_sw_search_activities(project="B社区项目", user=only_community_a)["total"] == 0


def test_public_skill_markdown():
    from fastapi.responses import PlainTextResponse
    resp = app.api_skill_markdown()
    assert isinstance(resp, PlainTextResponse)
    assert resp.media_type == "text/markdown; charset=utf-8"
    body = resp.body.decode("utf-8")
    assert body.startswith("---\n")
    assert "name: social-worker-api" in body
    assert "/api/sw/activities" in body


def _fake_request():
    """构造 admin_update_user 需要的 Request（只用到 client.host）。"""
    class _Client:
        host = "127.0.0.1"

    class _Req:
        client = _Client()
    return _Req()


# 本文件的多数用例用假 DSN（离线跑），只有需要真实库的用例走这个
# 审计 P0：口令从环境变量读；没有就留空，走 _db() 里既有的 skip 分支。
_ADMIN_PW = os.environ.get("SOCIALWORK_ADMIN_PW", "")
REAL_DSN = os.environ.get("SOCIALWORK_REAL_TEST_DSN") or (
    "host=127.0.0.1 port=5432 dbname=socialwork user=admin password=" + _ADMIN_PW
    if _ADMIN_PW else "")


def _db():
    """连真实库；连不上就 skip，不假通过。"""
    psycopg = pytest.importorskip("psycopg")
    try:
        return psycopg.connect(REAL_DSN)
    except Exception as exc:
        pytest.skip(f"连不上数据库：{exc}")
