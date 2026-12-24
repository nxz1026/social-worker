"""2026-12-05 第三轮审计：权限绕过回归。

三条绕过都是「端点只依赖 current_user、没走统一写权限判定」造成的，
这里用**真实路由函数**（不是再造一个 claude 语义的替身）断言 403。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(ROOT))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api import auth as auth_mod            # noqa: E402
from api import deps                       # noqa: E402
from api.errors import ApiError             # noqa: E402


def _key_user(role="admin", scopes=None, projects=None):
    return {"id": 4, "username": "admin", "role": role, "real_name": "",
            "projects": projects or {}, "auth_type": "api_key", "key_id": 9,
            "scopes": list(scopes or [])}


def _session_user(role="editor", projects=None):
    return {"id": 5, "username": "lj", "role": role, "real_name": "",
            "projects": projects or {}, "auth_type": "session"}


# ---------- P0：Key 管理接口只认 Web 会话 ----------

@pytest.mark.parametrize("scopes", [[], ["readonly"], ["write"]])
def test_list_keys_rejects_api_key(scopes):
    with pytest.raises(HTTPException) as ei:
        auth_mod.api_list_keys(conn=None, user=_key_user(scopes=scopes))
    assert ei.value.status_code == 403
    assert "Web 登录会话" in ei.value.detail


def test_revoke_key_rejects_api_key():
    with pytest.raises(HTTPException) as ei:
        auth_mod.api_revoke_key(1, request=None, conn=None, user=_key_user())
    assert ei.value.status_code == 403


def test_list_keys_web_session_passes_session_gate():
    """Web 会话能过第一道闸（后面才碰库，这里用会抛的假连接证明已过闸）。"""
    class BadConn:
        def cursor(self):
            raise RuntimeError("db down")
    with pytest.raises(RuntimeError):
        auth_mod.api_list_keys(conn=BadConn(), user=_session_user("admin"))


# ---------- P1-A：只读 Key 不能写活动 ----------

def test_require_project_write_blocks_readonly_key():
    user = _key_user(role="admin", scopes=["readonly"], projects={"A社区": "write"})
    with pytest.raises(HTTPException) as ei:
        deps.require_project_write(user, {"name": "A社区"})
    assert ei.value.status_code == 403
    assert "只读" in ei.value.detail


def test_require_project_write_blocks_readonly_project():
    user = _session_user("editor", {"A社区": "readonly"})
    with pytest.raises(HTTPException) as ei:
        deps.require_project_write(user, {"name": "A社区"})
    assert ei.value.status_code == 403


def test_require_project_write_allows_writable_session():
    user = _session_user("editor", {"A社区": "write"})
    deps.require_project_write(user, {"name": "A社区"})   # 不抛就是通过


def test_ensure_write_still_blocks_viewer():
    with pytest.raises(ApiError) as ei:
        deps.ensure_write(_session_user("viewer", {"A社区": "write"}), "A社区")
    assert ei.value.status_code == 403


# ---------- P2：scopes 读失败 fail closed ----------

def test_read_scopes_fails_closed():
    from api import apikey
    class BadConn:
        def cursor(self):
            raise RuntimeError("db down")
    assert apikey._read_scopes(1, BadConn()) == [apikey.KEY_SCOPE_READONLY]


# ---------------- 2026-12-05 第三轮审计 P2 ----------------

def test_archive_prefix_ambiguous_returns_409(tmp_path, monkeypatch):
    """前缀匹配到多个活动时必须 409，不能默默选第一个（写错活动不可接受）。"""
    import api.routes.agent as agent_routes
    from api.errors import ApiError

    names = ["11-共治行动-第一期", "11-共治行动-第二期"]
    with pytest.raises(ApiError) as exc:
        agent_routes._match_activity_dir("11", names)
    assert exc.value.status_code == 409
    assert exc.value.code == "AMBIGUOUS_ACTIVITY"


def test_archive_collect_spills_to_temp_not_memory(tmp_path):
    """ZIP 分支必须把图片落到临时目录，groups 只记路径。"""
    import io
    import zipfile

    import api.routes.agent as agent_routes

    from PIL import Image

    img = io.BytesIO()
    Image.new("RGB", (16, 16), (10, 20, 30)).save(img, format="JPEG")
    jpeg = img.getvalue()

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("11-共治行动-第一期/IMG_001.jpg", jpeg)
    buf.seek(0)
    with zipfile.ZipFile(buf) as zf:
        groups, unmatched, total = agent_routes._archive_collect(
            zf, zf.infolist(), ["11-共治行动-第一期"], tmp_path)

    assert total == 1
    (leaf, path), = groups["11-共治行动-第一期"]
    assert leaf == "IMG_001.jpg"
    assert Path(path).read_bytes() == jpeg
    assert Path(path).parent == tmp_path


def test_max_upload_and_extract_limits_are_separate():
    """上传体积与解压量必须是两个口径：普通 API 20MB，解压 500MB。"""
    from scripts import config

    assert config.MAX_UPLOAD_BYTES == 20 * 1024 * 1024
    assert config.MAX_EXTRACT_BYTES == 500 * 1024 * 1024
