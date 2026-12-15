"""公共参考资料（共享参考资料）权限：全员可读可写，仅 admin 可删。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
os.environ.setdefault("SOCIALWORK_DB_DSN", "host=127.0.0.1 dbname=test user=t password=x")

from api.routes import kb as kb_routes  # noqa: E402
from api.routes import queue as queue_routes  # noqa: E402
from api.errors import ApiError  # noqa: E402


VIEWER_EMPTY = {"id": 99, "username": "u1", "role": "viewer", "projects": {}, "auth_type": "session"}
READONLY_KEY = {
    "id": 99, "username": "u1", "role": "editor",
    "projects": {}, "auth_type": "api_key", "scopes": ["readonly"],
}
ADMIN = {"id": 1, "username": "admin", "role": "admin", "projects": {}, "auth_type": "session"}


def test_kb_public_readable_and_writable_by_any_user(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(kb_routes, "ROOT", tmp_path)
    monkeypatch.setattr(kb_routes, "_load_files", lambda: {})
    monkeypatch.setattr(kb_routes._wx_ingest, "ingest", lambda *a, **k: {"ok": True, "title": "测试"})

    stats = kb_routes.kb_stats(user=VIEWER_EMPTY)
    assert stats["total"] == 0

    docs = kb_routes.kb_docs(limit=20, offset=0, user=VIEWER_EMPTY)
    assert docs == {"total": 0, "items": []}

    res = kb_routes.kb_ingest(
        payload={"url": "https://mp.weixin.qq.com/s/test123", "category": "时事资讯"},
        user=VIEWER_EMPTY,
        conn=None,
    )
    assert res["ok"] is True


def test_kb_public_blocks_readonly_api_key(monkeypatch):
    with pytest.raises(ApiError) as ei:
        kb_routes.kb_ingest(
            payload={"url": "https://mp.weixin.qq.com/s/test123"},
            user=READONLY_KEY,
            conn=None,
        )
    assert ei.value.status_code == 403


def test_wx_queue_open_read_write_admin_delete(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(queue_routes, "ROOT", tmp_path)

    # Any user can read and add
    assert queue_routes.wx_queue(user=VIEWER_EMPTY) == {"items": []}
    add_res = queue_routes.wx_queue_add(
        {"url": "https://mp.weixin.qq.com/s/abc123"}, user=VIEWER_EMPTY
    )
    assert add_res["added"] == 1

    # Readonly API key cannot add
    with pytest.raises(HTTPException) as ei:
        queue_routes.wx_queue_add(
            {"url": "https://mp.weixin.qq.com/s/def456"}, user=READONLY_KEY
        )
    assert ei.value.status_code == 403

    # Delete route requires require_admin dependency
    del_route = next(r for r in queue_routes.router.routes if r.path == "/api/wx/queue" and "DELETE" in r.methods)
    dep_calls = [d.call for d in del_route.dependant.dependencies]
    assert queue_routes.require_admin in dep_calls

    del_res = queue_routes.wx_queue_delete({"urls": ["https://mp.weixin.qq.com/s/abc123"]}, user=ADMIN)
    assert del_res["removed"] == 1
