#!/usr/bin/env python3
"""审计回归（2026-12-04 P1-A / P2）：只读 Key、零项目账号、非法 Base64。

这些用例只调纯逻辑函数，不连真实库、不写真实目录。
"""
from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
sys.path.insert(0, str(REPO))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN",
    "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api.deps import ensure_write  # noqa: E402
from api.errors import ApiError  # noqa: E402
from api.routes import agent  # noqa: E402

PROJECT = "惠民社区保障资金项目"


_DEFAULT_PROJECTS = {PROJECT: "write"}


def _key(scopes=None, role="editor", projects=None):
    # 注意：不能用 `projects or 默认` —— 空 dict（零项目账号）是合法输入，
    # 会被 or 吞掉，测试就永远打不到「零授权」分支。
    return {"id": 7, "username": "u", "role": role, "auth_type": "api_key",
            "key_id": 9, "scopes": list(scopes or []),
            "projects": dict(_DEFAULT_PROJECTS if projects is None else projects)}


def test_readonly_key_cannot_pass_ensure_write():
    """只读 Key 的 role/projects 都继承 owner，此前两道手写检查全部放行。"""
    with pytest.raises(ApiError) as exc:
        ensure_write(_key(["readonly"]), PROJECT)
    assert exc.value.code == "READONLY"
    assert exc.value.status_code == 403


def test_viewer_role_cannot_pass_ensure_write():
    with pytest.raises(ApiError) as exc:
        ensure_write(_key([], role="viewer"), PROJECT)
    assert exc.value.code == "FORBIDDEN"


def test_zero_project_account_cannot_pass_ensure_write():
    with pytest.raises(ApiError) as exc:
        ensure_write(_key([], projects={}), PROJECT)
    assert exc.value.code == "FORBIDDEN"


def test_readonly_project_access_cannot_pass_ensure_write():
    with pytest.raises(ApiError) as exc:
        ensure_write(_key([], projects={PROJECT: "readonly"}), PROJECT)
    assert exc.value.code == "READONLY"


def test_admin_session_still_passes():
    admin = {"id": 1, "username": "a", "role": "admin",
             "auth_type": "session", "projects": {}}
    ensure_write(admin, PROJECT)          # 不抛即通过


def test_sw_activity_dir_uses_ensure_write(monkeypatch):
    """_sw_activity_dir(write=True) 必须拦住只读 Key（不是只查角色）。"""
    monkeypatch.setattr(agent, "_sw_project_meta", lambda name: {"name": name})
    with pytest.raises(ApiError) as exc:
        agent._sw_activity_dir(PROJECT, "01-任意活动", _key(["readonly"]), write=True)
    assert exc.value.code == "READONLY"


def _b64(raw: bytes) -> str:
    return base64.b64encode(raw).decode()


def test_decode_upload_accepts_valid():
    name, content = agent._sw_decode_upload(
        {"name": "方案-社区营造.docx", "content_base64": _b64(b"hello")})
    assert content == b"hello"
    assert name.endswith(".docx")


def test_decode_upload_accepts_wrapped_base64():
    _, content = agent._sw_decode_upload(
        {"name": "a.docx", "content_base64": "aGVs\nbG8="})
    assert content == b"hello"


@pytest.mark.parametrize("bad", ["%%%%", "abc", "不是base64"])
def test_decode_upload_rejects_invalid_base64(bad):
    with pytest.raises(ApiError) as exc:
        agent._sw_decode_upload({"name": "a.docx", "content_base64": bad})
    assert exc.value.code == "INVALID_BASE64"


@pytest.mark.parametrize("empty", ["", None])
def test_decode_upload_rejects_empty(empty):
    with pytest.raises(ApiError) as exc:
        agent._sw_decode_upload({"name": "a.docx", "content_base64": empty})
    assert exc.value.code == "EMPTY_CONTENT"


def test_decode_upload_rejects_oversize(monkeypatch):
    monkeypatch.setattr(agent, "_ARCHIVE_MAX_BYTES", 4)
    with pytest.raises(ApiError) as exc:
        agent._sw_decode_upload({"name": "a.docx", "content_base64": _b64(b"12345")})
    assert exc.value.code == "FILE_TOO_LARGE"
    assert exc.value.status_code == 413


def test_atomic_write_leaves_no_part_file(tmp_path):
    dest = tmp_path / "方案.docx"
    agent._atomic_write(dest, b"payload")
    assert dest.read_bytes() == b"payload"
    assert not list(tmp_path.glob(".*.part"))


# ---------------- 第二轮审计：路径 / 日期 / 上传上限 ----------------

SCRIPTS = REPO / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))


def _tool(name: str):
    import importlib
    return importlib.import_module(name)


@pytest.mark.parametrize("raw, want", [
    (".trash/2026/文件.docx", ".trash/2026/文件.docx"),
    (".hidden/方案.md", ".hidden/方案.md"),
    (".obsidian/app.json", ".obsidian/app.json"),
    ("./a/b.md", "a/b.md"),
    ("../a/b.md", "a/b.md"),
    ("a\\b.md", "a/b.md"),
    ("", ""),
])
def test_normalize_rel_keeps_dot_dirs(raw, want):
    """审计 P2：lstrip('./') 是字符集剥离，会把 .trash 剥成 trash。"""
    manifest = _tool("manifest")
    assert manifest.normalize_rel(raw) == want


@pytest.mark.parametrize("name, want", [
    ("2026-02-31-方案.docx", ""),          # 平年没有 2 月 31 日
    ("2026-02-29-方案.docx", ""),          # 2026 不是闰年
    ("2024-02-29-方案.docx", "2024-02-29"),  # 闰年成立
    ("2026-04-31-通知.doc", ""),           # 小月
    ("2026-06-30-简报.docx", "2026-06-30"),
    ("2026-13-01-错月.doc", ""),
])
def test_parse_date_rejects_impossible_dates(name, want):
    """审计 P2：原来只查 1..31，2026-02-31 能过。"""
    name_parse = _tool("name_parse")
    assert name_parse.parse_date(name) == want


def test_upload_limit_single_source():
    """API 与命令行必须用同一个上限，否则一边拒一边放。"""
    config = _tool("config")
    from api import state
    assert state._ARCHIVE_MAX_BYTES == config.MAX_UPLOAD_BYTES
