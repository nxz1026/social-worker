"""客户端反馈的两处「文档与线上不一致」的回归。

1. `/api/backup/{plan,remote,run,runs,status}` 文档标 admin，实现却只挂
   `current_user`/`require_write` —— editor 会话和任意 API Key 都能读全量文件
   清单、云端目录与日志。这里同时钉住「声明了 require_admin」和「真的会 403」。
2. `/api/projects/{name}/code` 文档漏写必填的 `act_day`（还多写了不存在的
   `act_type`），缺参时线上回 422。这里用函数签名与文档表格互相校验。
"""
from __future__ import annotations

import inspect
import os
import re
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(ROOT))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api import deps                       # noqa: E402
from api.routes import backup as backup_routes      # noqa: E402
from api.routes import projects as project_routes   # noqa: E402

DOC = (ROOT / "docs" / "API-使用说明.md").read_text(encoding="utf-8")


def _session_user(role="editor"):
    return {"id": 430, "username": "lj", "role": role, "real_name": "",
            "projects": {}, "auth_type": "session"}


def _api_key_user(role="admin"):
    return {"id": 4, "username": "admin", "role": role, "real_name": "",
            "projects": {}, "auth_type": "api_key", "key_id": 1925, "scopes": []}


def _request():
    return SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))


# handler → 调用它需要的位置/关键字参数（user 由用例注入）
BACKUP_CALLS = {
    "plan": (backup_routes.api_backup_plan, ()),
    "remote": (backup_routes.api_backup_remote, ()),
    "runs": (backup_routes.api_backup_runs, ()),
    "status": (backup_routes.api_backup_status, ()),
    "run": (backup_routes.api_backup_run, ({}, _request())),
}


@pytest.mark.parametrize("name", sorted(BACKUP_CALLS))
def test_backup_handlers_declare_require_admin(name):
    func, _ = BACKUP_CALLS[name]
    dep = inspect.signature(func).parameters["user"].default.dependency
    assert dep is deps.require_admin, f"{name} 的 user 依赖应是 require_admin"


@pytest.mark.parametrize("name", sorted(BACKUP_CALLS))
@pytest.mark.parametrize("user", [_session_user("editor"), _session_user("viewer"),
                                  _api_key_user("admin")], ids=["editor", "viewer", "api_key"])
def test_backup_handlers_reject_non_admin(name, user):
    func, args = BACKUP_CALLS[name]
    kwargs = {"user": user}
    if name == "run":
        kwargs["conn"] = None
    with pytest.raises(HTTPException) as exc:
        func(*args, **kwargs)
    assert exc.value.status_code == 403


def test_backup_handlers_accept_admin_session():
    """admin 会话不该被 403 挡（plan/status 只读，不触发 rclone）。

    测试环境没有 projects/ 目录、rclone 也未配置，运行期报错与权限无关，
    只断言「不是 403」。
    """
    for name in ("plan", "runs", "status"):
        func, args = BACKUP_CALLS[name]
        try:
            func(*args, user=_session_user("admin"))
        except HTTPException as exc:
            assert exc.status_code != 403, f"{name} 误拒 admin：{exc.detail}"
        except Exception:  # noqa: BLE001 - 目录缺失等环境问题，与鉴权无关
            pass


def test_project_code_doc_lists_required_params():
    row = next(ln for ln in DOC.splitlines()
               if "/api/projects/{name}/code" in ln and ln.startswith("|"))
    assert "act_month" in row and "act_day" in row, f"/code 文档缺必填参数：{row}"
    assert "act_type" not in row, f"/code 文档写了不存在的 act_type：{row}"


def test_project_code_signature_requires_month_and_day():
    params = inspect.signature(project_routes.api_project_code).parameters
    required = {n for n, p in params.items()
                if p.default is inspect.Parameter.empty and n not in ("name", "user", "conn")}
    assert required == {"act_month", "act_day"}, f"必填参数与文档不一致：{required}"
