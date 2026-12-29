"""FastAPI 依赖：数据库连接、身份解析、权限校验。

这是安全边界，改动需完整回归。所有端点都经这里拿 user。
"""
from __future__ import annotations

from pathlib import Path

import psycopg
from fastapi import Depends, HTTPException, Request

from .apikey import KEY_PREFIX, verify
from .errors import ApiError
from .state import PG_DSN

# engine 是仓库根下的包；app.py 在 import 本模块前已把仓库根放进 sys.path。
from engine import projects as _projects


# ---------- DB ----------
def db():
    from .db import checkout_conn, return_conn

    conn = checkout_conn(PG_DSN)
    try:
        yield conn
    finally:
        return_conn(PG_DSN, conn)


# ---------- 身份 ----------
def _bearer_token(request: Request) -> str:
    """从 Authorization: Bearer ... 或 x-api-key 里取 API Key 明文。"""
    auth = str(request.headers.get("authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return str(request.headers.get("x-api-key") or "").strip()


def current_user(request: Request, conn=Depends(db)):
    """同时支持两种认证：

    1) API Key：Authorization: Bearer sk-sw-xxx / x-api-key: sk-sw-xxx
    2) Web 会话：x-token（保持不变）

    注意：只要请求带了 sk-sw- 开头的 Key，就不会再退回 x-token，
    避免一个错误的 Key 被同请求里的旧 session 悄悄放行。
    """
    # 延迟 import：auth 端点依赖本模块（Depends），本模块只在调用时用它的
    # session 查询函数，避免 deps / auth 在 import 期互相等待。
    from .auth import get_user, user_projects

    key = _bearer_token(request)
    if key:
        if not key.startswith(KEY_PREFIX):
            raise HTTPException(401, "认证失败：不是有效的 API Key")
        u = verify(conn, key)
        if not u:
            raise HTTPException(401, "认证失败：API Key 无效、已吊销或已过期")
        # 受信桥接（如 sw-bridge）持 admin API Key 并显式携带 X-Feishu-Open-Id 时，
        # 按 user_feishu_bindings 切换为对应飞书社工的真实身份与项目权限（不放大权限）。
        feishu_oid = str(request.headers.get("x-feishu-open-id") or "").strip()
        if feishu_oid and u.get("role") == "admin":
            from api.shared import feishu_field as _ff

            bound = _ff.resolve_bound_user(conn, feishu_oid)
            if not bound:
                raise HTTPException(
                    403,
                    "该飞书账号尚未绑定工作台用户，请在工作台「参数与凭据」页完成绑定",
                )
            bound["auth_type"] = "feishu_bridge"
            bound["feishu_open_id"] = feishu_oid
            # 继承原 API Key 的 scopes，防止只读 admin Key 借飞书头提权绕过 readonly 限制
            bound["scopes"] = list(u.get("scopes") or [])
            return bound
        return u

    token = request.headers.get("x-token")   # 只走 header，避免 token 进 URL/日志
    if not token:
        raise HTTPException(401, "未登录")
    u = get_user(conn, token)
    if not u:
        raise HTTPException(401, "登录已过期")
    u["projects"] = user_projects(conn, u["id"], u["role"])
    u["auth_type"] = "session"
    return u


def require_web_session(user=Depends(current_user)):
    """仅允许 Web 登录会话（x-token）操作，拒绝 API Key / 桥接身份。"""
    if user.get("auth_type") != "session":
        raise HTTPException(403, "该操作仅允许 Web 登录会话执行")
    return user


def require_write(user=Depends(current_user)):
    """全局写权限（editor/admin）。

    项目级细粒度（readonly/write）由各端点自己调 check_project(write=True)。
    API Key 若被显式标成 readonly（api_keys.scopes 含 readonly），一律拒绝写。
    """
    # 循环导入：apikey 依赖 deps 的权限判定，这里延迟导入。
    from api.apikey import is_readonly_key

    if is_readonly_key(user):
        raise HTTPException(403, "该 API Key 为只读权限，不能执行写操作")
    if user["role"] not in ("admin", "supervisor", "editor"):
        raise HTTPException(403, "无写权限（需 editor/supervisor/admin）")
    return user


def require_delete(user=Depends(current_user)):
    """删除权限：比写权限更严。

    删除会真正移除归档材料，除 editor/admin + 项目写权限外，还要求：
    - API Key 不能是 readonly
    - 调用方必须显式确认（由端点要求传 confirm，见各删除端点）
    这里只管身份与角色，确认语在端点里校验。
    """
    from api.apikey import is_readonly_key

    if is_readonly_key(user):
        raise HTTPException(403, "该 API Key 为只读权限，不能删除")
    if user["role"] not in ("admin", "supervisor", "editor"):
        raise HTTPException(403, "无删除权限（需 editor/supervisor/admin）")
    return user


def require_admin(user=Depends(current_user)):
    if user.get("auth_type") != "session":
        raise HTTPException(
            403, "API Key 不能访问管理接口（用户管理与审计只允许 Web 登录会话）")
    if user["role"] != "admin":
        raise HTTPException(403, "需 admin")
    return user


# ---------- 项目权限 ----------
def project_short(item: dict) -> str:
    """项目 yaml 的 short（= 目录名）；没配 short 时退回目录名。"""
    data = item.get("data") or {}
    proj = data.get("project") if isinstance(data, dict) else None
    if not isinstance(proj, dict):
        return str(item.get("name") or "")
    return str(proj.get("short") or item.get("name") or "")


def _project_keys(project: str) -> set[str]:
    """一个项目可能的授权键：项目名（目录名）与 yaml 里的 project.short。

    不再做 community-a / community-b 这类历史英文键的双向兼容：user_projects 里存的就是
    中文项目名。传入 short 或项目名都能认，是为了调用方少踩坑。
    """
    raw = str(project or "").strip()
    if not raw:
        return set()
    keys = {raw}
    try:
        meta = _projects.project_meta(raw)
        keys.update({str(meta.get("name") or raw), str(meta.get("short") or raw)})
        return {k for k in keys if k}
    except (FileNotFoundError, ValueError):
        pass
    # 传入的可能是 short（或旧写法）：扫一遍项目列表，找回目录名与 short
    try:
        for item in _projects.list_projects():
            name = str(item.get("name") or "")
            short = project_short(item)
            if raw in (name, short):
                keys.update({name, short})
                break
    except Exception as exc:
        import logging; logging.getLogger(__name__).warning("ignored error: %s", exc)
    return {k for k in keys if k}


def project_access(user, project: str) -> str | None:
    """返回该项目对当前用户的 access（readonly/write）；无权限返回 None。"""
    projects = user.get("projects") or {}
    for key in _project_keys(project):
        access = projects.get(key)
        if access:
            return str(access)
    return None


def can_write(user, project: str) -> bool:
    """该项目是否可写。admin 恒 True。"""
    if user.get("role") == "admin":
        return True
    return project_access(user, project) == "write"


def check_project(user, project: str, *, write: bool = False):
    """项目存在性之外的授权检查：读权限 + （可选）写权限。

    admin 恒通过；其它账号必须在 user_projects 授权范围内。
    readonly 项目调写操作 → 403 READONLY。
    """
    if user.get("role") == "admin":
        return
    access = project_access(user, project)
    if access is None:
        raise ApiError(403, "FORBIDDEN", f"无项目 {project} 权限")
    if write and access != "write":
        raise ApiError(403, "READONLY", f"项目 {project} 只读，不能执行写操作",
                       "向管理员申请该项目的 write 权限")


# 照片台账数据集名（内联常量，已移除 Cognee 依赖）
LEDGER_DATASET = "photo_ledger"
_LEDGER_STATE = Path(__file__).resolve().parents[1] / "state" / "photo_ledger.json"


def ledger_scopes() -> list[str]:
    """照片台账数据集；还没建过就返回空列表，检索端不会多跑一次空查询。"""
    return [LEDGER_DATASET] if _LEDGER_STATE.is_file() else []


def scopes_of(user, project: str = "") -> list[str]:
    """本次请求允许访问的项目集合（项目名列表）。

    零项目账号返回空列表 —— 绝不能兜底成 `["community-b"]` 或「不过滤」。
    调用方必须把空列表当成「没有数据」，而不是「全部数据」。
    """
    if project:
        if user.get("role") != "admin" and project_access(user, project) is None:
            raise ApiError(403, "FORBIDDEN", f"无项目 {project} 权限")
        return [project]
    return list((user.get("projects") or {}).keys())


def require_project_write(user, meta: dict) -> None:
    """写权限：只读 Key 一律 403；其余同 ensure_write（admin/editor + 项目 write）。

    2026-12-05 审计 P1-A：此前只判 role + 项目 access，漏了 API Key 的 readonly
    标记，只读 Key 能创建/拆分/重命名活动。现在统一委托 ensure_write，
    只把 ApiError 翻译成 Web 端习惯的 HTTPException。
    """
    try:
        ensure_write(user, meta["name"])
    except ApiError as exc:
        raise HTTPException(exc.status_code, exc.message) from None


def ensure_write(user, project: str) -> None:
    """项目写权限的唯一判定入口（2026-12-04 审计 P1-A）。

    此前 /api/sw/* 在各端点手写 `role in (admin, editor)` + check_project，
    漏了 API Key 的 readonly 标记：只读 Key 的 role/projects 都继承 owner，
    两道手写检查全部放行，导致只读 Key 能生成文件、viewer 能上传。

    现在统一成三道：
      1) is_readonly_key → 403 READONLY（会话账号没有此概念，自动通过）
      2) 角色 admin/editor → 403 FORBIDDEN
      3) 项目 access=write → 403 READONLY/FORBIDDEN
    抛 ApiError，保持 /api/sw/* 的机器可读错误体。
    """
    # 循环导入：apikey 依赖 deps 的权限判定，这里延迟导入。
    from api.apikey import is_readonly_key

    if is_readonly_key(user):
        raise ApiError(403, "READONLY", "该 API Key 为只读权限，不能执行写操作")
    if user.get("role") not in ("admin", "supervisor", "editor"):
        raise ApiError(403, "FORBIDDEN", "无写权限（需 editor/supervisor/admin）")
    check_project(user, project, write=True)
