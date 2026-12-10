#!/usr/bin/env python3
"""上传接口（POST /api/docs）的护栏。

钉住这几件事：
  1. 没有全项目权限时必须显式指定 project（否则自动判项目会写进越权目录）；
  2. 空文件、超限文件在落盘阶段就被挡住（413/400），不会进归档；
  3. archive.py 的回执必须被解析并校验，`ok=false` 不能当成功；
  4. 归档实际落到的项目若越权，返回 403 而不是静默成功；
  5. 上传链路**不在请求里重建索引**（--no-cognify），只处理自己这一个文件；
  6. 超时返回 202 + 可查询的 token（不再是模糊的 504）；
  7. 同一内容重复上传返回同一个 token，不产生第二份档案；
  8. 未知类别在入口就 400。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

import app  # noqa: E402
from api.routes import docs as docs_routes  # noqa: E402
from api.shared import domain as domain_mod  # noqa: E402

HUADU = "花都社区保障资金项目"
HUIMIN = "惠民社区保障资金项目"


class FakeUpload:
    """够用的 UploadFile 替身：端点已改成同步（走线程池），从 `.file` 读。"""

    def __init__(self, data: bytes, name: str = "a.txt"):
        self.filename = name
        self.file = io.BytesIO(data)


class FakeRequest:
    class _Client:
        host = "127.0.0.1"

    client = _Client()


def _receipt(**kw) -> str:
    payload = {"ok": True, "token": "t1", "project": HUADU, "md": "x.md"}
    payload.update(kw)
    return "归档中...\n__RESULT__ " + json.dumps(payload, ensure_ascii=False) + "\n"


def _prep(monkeypatch, *, size_limit_mb=1, projects=(HUADU, HUIMIN)):
    monkeypatch.setattr(docs_routes, "audit", lambda *a, **k: None)
    monkeypatch.setattr(app.SETTINGS, "upload", {"max_mb": size_limit_mb}, raising=False)
    monkeypatch.setattr(app.SETTINGS, "tasks", {"archive_timeout_seconds": 5}, raising=False)
    monkeypatch.setattr(docs_routes, "_find_by_sha256", lambda sha: None)
    return {"id": 1, "role": "editor",
            "projects": {str(p): "write" for p in projects}}


def _fake_archive(monkeypatch, *, rc=0, out="", err="", timed_out=False, called=None):
    def _run(cmd, timeout):
        if called is not None:
            called.append(cmd)
        return rc, out, err, timed_out
    monkeypatch.setattr(docs_routes, "run_archive", _run)


def test_upload_requires_explicit_project_without_all_projects(monkeypatch):
    user = _prep(monkeypatch, projects=(HUADU,))
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x"), "", "", user, None)
    assert ei.value.status_code == 400
    assert "请指定项目" in ei.value.detail


def test_upload_auto_project_rejects_when_any_project_readonly(monkeypatch):
    """2026-12-05 审计 P1-B：全部项目都在，但有一个只读 → 不允许自动归属。"""
    user = _prep(monkeypatch, projects=(HUADU, HUIMIN))
    user["projects"][HUADU] = "readonly"
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x"), "", "", user, None)
    assert ei.value.status_code == 400
    assert "没有全部项目写权限" in ei.value.detail


def test_upload_rejects_empty_file(monkeypatch):
    user = _prep(monkeypatch)
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(b""), HUADU, "", user, None)
    assert ei.value.status_code == 400
    assert "空文件" in ei.value.detail


def test_upload_rejects_unknown_category(monkeypatch):
    user = _prep(monkeypatch)
    monkeypatch.setattr(docs_routes, "_flow", lambda: {"categories": ["其他", "日常工作佐证"]})
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x"), HUADU, "乱写的类别", user, None)
    assert ei.value.status_code == 400
    assert "未知类别" in ei.value.detail


def test_upload_rejects_oversize_before_archiving(monkeypatch):
    user = _prep(monkeypatch, size_limit_mb=1)
    called = []
    _fake_archive(monkeypatch, out=_receipt(), called=called)
    big = b"x" * (2 * 1024 * 1024)
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(big), HUADU, "", user, None)
    assert ei.value.status_code == 413
    assert called == []          # 超限时根本没调 archive.py


def test_upload_skips_index_and_only_handles_own_file(monkeypatch):
    """上传不再顺带重建索引（--no-cognify），也不顺手处理别人刚放进来的文件。"""
    user = _prep(monkeypatch)
    called = []
    _fake_archive(monkeypatch, out=_receipt(), called=called)
    docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x"), HUADU, "", user, None)
    cmd = called[0]
    assert "--no-cognify" in cmd
    assert "--only-self" in cmd


def test_upload_passes_category_through(monkeypatch):
    user = _prep(monkeypatch)
    called = []
    _fake_archive(monkeypatch, out=_receipt(category="日常工作佐证"), called=called)
    out = docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x"), HUADU, "日常工作佐证", user, None)
    assert "--category" in called[0]
    assert called[0][called[0].index("--category") + 1] == "日常工作佐证"
    assert out["category"] == "日常工作佐证"


def test_upload_surfaces_archive_failure(monkeypatch):
    user = _prep(monkeypatch)
    _fake_archive(monkeypatch, rc=0, out=_receipt(ok=False))
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x"), HUADU, "", user, None)
    assert ei.value.status_code == 500
    assert "未通过校验" in ei.value.detail


def test_upload_timeout_returns_202_with_token(monkeypatch):
    """超时不再回模糊的 504：202 + 由内容 hash 算出的 token，客户端可查状态。"""
    user = _prep(monkeypatch)
    _fake_archive(monkeypatch, rc=None, timed_out=True)
    resp = docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x"), HUADU, "", user, None)
    assert resp.status_code == 202
    body = json.loads(resp.body)
    assert body["ok"] is False and body["accepted"] is True
    assert body["token"] == "local-" + hashlib.sha256(b"x").hexdigest()[:16]


def test_upload_scan_timeout_exit_code_also_202(monkeypatch):
    """archive.py 自己等 scan-inbox 超时会返回 6，语义同外层超时。"""
    user = _prep(monkeypatch)
    _fake_archive(monkeypatch, rc=6)
    resp = docs_routes.upload_doc(FakeRequest(), FakeUpload(b"y"), HUADU, "", user, None)
    assert resp.status_code == 202
    assert json.loads(resp.body)["accepted"] is True


def test_upload_duplicate_returns_same_token_without_archiving(monkeypatch):
    user = _prep(monkeypatch)
    called = []
    _fake_archive(monkeypatch, out=_receipt(), called=called)
    monkeypatch.setattr(docs_routes, "_find_by_sha256",
                        lambda sha: ("local-abc", {"name": "旧.jpg", "project": HUADU,
                                                   "category": "其他", "status": "done",
                                                   "md": "m.md"}))
    out = docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x"), HUADU, "", user, None)
    assert out["duplicate"] is True and out["token"] == "local-abc"
    assert called == []          # 幂等命中时不再跑归档


def test_upload_rejects_archive_into_unauthorized_project(monkeypatch):
    user = _prep(monkeypatch, projects=(HUADU,))
    _fake_archive(monkeypatch, out=_receipt(project=HUIMIN))
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x"), HUADU, "", user, None)
    assert ei.value.status_code == 403


def test_upload_returns_receipt(monkeypatch):
    user = _prep(monkeypatch)
    _fake_archive(monkeypatch, out=_receipt(token="abc"))
    out = docs_routes.upload_doc(FakeRequest(), FakeUpload(b"hello"), HUADU, "", user, None)
    assert out["ok"] is True
    assert out["token"] == "abc"
    assert out["project"] == HUADU


# ---------- 图片 / PDF 命名护栏 ----------

def test_upload_rejects_image_without_date_or_project(monkeypatch):
    user = _prep(monkeypatch)
    called = []
    _fake_archive(monkeypatch, out=_receipt(), called=called)
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x", "微信图片_20261105.jpg"),
                       HUADU, "", user, None)
    assert ei.value.status_code == 400
    assert "文件名不规范" in ei.value.detail
    assert called == []


def test_upload_rejects_image_missing_project_name(monkeypatch):
    user = _prep(monkeypatch)
    called = []
    _fake_archive(monkeypatch, out=_receipt(), called=called)
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x", "2026-11-05-签到表.jpg"),
                       HUADU, "", user, None)
    assert ei.value.status_code == 400
    assert "项目名称" in ei.value.detail
    assert called == []


def test_upload_rejects_unnamed_pdf(monkeypatch):
    user = _prep(monkeypatch)
    called = []
    _fake_archive(monkeypatch, out=_receipt(), called=called)
    with pytest.raises(app.HTTPException) as ei:
        docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x", "扫描件.pdf"), HUADU, "", user, None)
    assert ei.value.status_code == 400
    assert "文件名不规范" in ei.value.detail
    assert called == []


def test_upload_accepts_well_named_image(monkeypatch):
    user = _prep(monkeypatch)
    called = []
    _fake_archive(monkeypatch, out=_receipt(), called=called)
    out = docs_routes.upload_doc(FakeRequest(),
                         FakeUpload(b"x", "2026-11-05-花都-爱邻议事会第一期活动签到表.jpg"),
                         HUADU, "", user, None)
    assert out["ok"] is True
    assert called and "--no-cognify" in called[0]


def test_upload_naming_rule_does_not_apply_to_documents(monkeypatch):
    user = _prep(monkeypatch)
    called = []
    _fake_archive(monkeypatch, out=_receipt(), called=called)
    out = docs_routes.upload_doc(FakeRequest(), FakeUpload(b"x", "a.docx"), HUADU, "", user, None)
    assert out["ok"] is True
    assert called


def test_check_api_upload_name_direct(monkeypatch):
    # 2026-12-10 重构后 check_api_upload_name 落在 api.shared.domain，
    # 内部读的是本模块的 _flow，patch 必须打在 domain 上（app 的只是再导出）。
    monkeypatch.setattr(domain_mod, "_flow",
                        lambda: {"projects": {"huadu": {"label": "花都"},
                                              "huimin": {"label": "惠民"}}})
    assert docs_routes.check_api_upload_name("2026-11-05-花都-签到表.jpg") == ""
    assert docs_routes.check_api_upload_name("2026-11-05-花都-签到表.pdf") == ""
    assert docs_routes.check_api_upload_name("a.docx") == ""
    assert "日期" in docs_routes.check_api_upload_name("花都-签到表.jpg")
    assert "图片描述" in docs_routes.check_api_upload_name("2026-11-05-花都.jpg")


# ---------- 去重按特征词对齐台账 key（2026-12-09） ----------

def test_duplicate_matches_legacy_project_key(monkeypatch):
    """台账记的是 huimin，调用方授权是中文全名 → 仍应命中复用。

    修前用 `rec["project"] in scopes_of(user)` 直比，huimin 永远比不中
    中文全名，同内容每次都新建一份档案。
    """
    user = {"id": 7, "role": "editor", "projects": {HUIMIN: "write"}}
    monkeypatch.setattr(docs_routes, "audit", lambda *a, **k: None)
    monkeypatch.setattr(docs_routes, "_find_by_sha256",
                        lambda sha: ("local-h1", {"name": "旧.jpg", "project": "huimin",
                                                  "category": "其他", "status": "done",
                                                  "md": "m.md"}))
    out = docs_routes._upload_duplicate(user, None, FakeRequest(), "sha", 10)
    assert out and out["duplicate"] is True and out["token"] == "local-h1"


def test_duplicate_still_rejects_cross_project(monkeypatch):
    """授权只有花都保障：惠民台账条目不能被复用（跨项目泄露护栏）。"""
    user = {"id": 7, "role": "editor", "projects": {HUADU: "write"}}
    monkeypatch.setattr(docs_routes, "audit", lambda *a, **k: None)
    monkeypatch.setattr(docs_routes, "_find_by_sha256",
                        lambda sha: ("local-h2", {"name": "旧.jpg", "project": "huimin",
                                                  "category": "其他", "status": "done",
                                                  "md": "m.md"}))
    assert docs_routes._upload_duplicate(user, None, FakeRequest(), "sha", 10) is None


def test_duplicate_matches_new_chinese_project(monkeypatch):
    """新项目（分水惠和（自主实施））台账记全名，按全名命中。"""
    name = "分水惠和（自主实施）"
    user = {"id": 433, "role": "editor", "projects": {name: "write"}}
    monkeypatch.setattr(docs_routes, "audit", lambda *a, **k: None)
    monkeypatch.setattr(docs_routes, "_find_by_sha256",
                        lambda sha: ("local-f1", {"name": "项目书.docx", "project": name,
                                                  "category": "项目书", "status": "done",
                                                  "md": "m.md"}))
    out = docs_routes._upload_duplicate(user, None, FakeRequest(), "sha", 10)
    assert out and out["duplicate"] is True
