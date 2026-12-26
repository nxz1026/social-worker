#!/usr/bin/env python3
"""API Key 生成 / 校验。

Key 形如 ``sk-sw-<43 字符>``，由 secrets.token_urlsafe(32) 生成，熵足够；
数据库只存 sha256（不是 bcrypt）：Key 本身长且随机，不需要慢哈希，
每次请求都要校验，bcrypt 会把 API 延迟拖到数百毫秒。

数据库表 api_keys（见 docs/架构设计-v2.md）：
    id, user_id, name, key_hash, key_prefix, scopes,
    expires_at, created_at, last_used_at, revoked_at
"""
from __future__ import annotations

import hashlib
import secrets
import threading
import time
from datetime import datetime, timezone

import psycopg

from api.settings import SETTINGS

KEY_PREFIX = "sk-sw-"
# 明文前 12 位（含 sk-sw-）落库，便于后台辨认是哪把钥匙，但不泄露剩余随机串
PREFIX_LEN = 12


def generate_key() -> tuple[str, str, str]:
    """生成 (明文, sha256 哈希, 前 12 位前缀)。"""
    plain = KEY_PREFIX + secrets.token_urlsafe(32)
    return plain, hash_key(plain), plain[:PREFIX_LEN]


def hash_key(plain: str) -> str:
    """sha256 hexdigest。"""
    return hashlib.sha256(str(plain or "").encode("utf-8")).hexdigest()


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime | None:
    """数据库返回的 timestamptz 可能是 aware，也可能是 naive（按 UTC 处理）。"""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _row_invalid(row) -> bool:
    """吊销 / 过期 / 账号禁用都算无效。row 结构见 verify 里的 SELECT。"""
    _id, _user_id, expires_at, revoked_at, _username, _role, enabled, _real = row
    if revoked_at is not None:
        return True
    exp = _as_utc(expires_at)
    if exp is not None and exp <= _now_utc():
        return True
    return not bool(enabled)


# last_used_at 是「尽力而为」的统计字段，不是安全审计依据。
# 原实现每次认证都开一个新线程 + 新连接，资源随请求数 1:1 增长；
# 数据库变慢时会堆积线程和连接，反过来拖垮主认证链路（审计 I-03）。
# 现在加两道闸：同 key 节流（window 内只写一次）+ 全局并发上限。
_TOUCH_MIN_INTERVAL = 60.0           # 秒；同一个 key 至少隔这么久才再写
_TOUCH_MAX_THREADS = 4               # 同时在跑的 touch 线程上限
_touch_last: dict[int, float] = {}   # key_id -> 上次写库的 monotonic 时间
_touch_lock = threading.Lock()
_touch_running = 0


# API Key 的权限范围（api_keys.scopes 列）。空数组 = 继承 owner 角色，保持历史行为。
KEY_SCOPE_READONLY = "readonly"


def _read_scopes(key_id, conn) -> list[str]:
    """读 api_keys.scopes。空列 = 继承 owner；**查库失败 fail closed**。

    2026-12-05 审计 P2：此前异常时返回 []（等同「继承 owner 全部权限」），
    安全状态查询失败反而放大权限。现在失败返回 [readonly]，调用方按只读处理。
    """
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT scopes FROM api_keys WHERE id = %s", (key_id,))
            row = cur.fetchone()
        if not row or row[0] is None:
            return []
        value = row[0]
        return [str(x) for x in value] if isinstance(value, (list, tuple)) else [str(value)]
    except Exception:
        return [KEY_SCOPE_READONLY]


def is_readonly_key(user) -> bool:
    """API Key 是否被显式标成只读。

    只认 api_key 身份：Web 登录会话没有 scopes 概念，永远 False。
    """
    if not user or user.get("auth_type") != "api_key":
        return False
    return KEY_SCOPE_READONLY in (user.get("scopes") or [])


def _touch_last_used(key_id: int) -> None:
    """节流后异步更新 last_used_at：独立线程 + 独立连接，失败静默。

    节流不会让统计失真到有害程度（60 秒粒度对「最后使用时间」足够），
    但能把高频调用的资源开销从 O(请求数) 压到 O(时间/60s)。
    """
    global _touch_running
    now = time.monotonic()
    with _touch_lock:
        last = _touch_last.get(key_id)
        if last is not None and now - last < _TOUCH_MIN_INTERVAL:
            return                      # 节流：窗口内不重复写
        if _touch_running >= _TOUCH_MAX_THREADS:
            return                      # 并发已满：这次统计直接丢弃
        _touch_last[key_id] = now
        _touch_running += 1

    def work() -> None:
        global _touch_running
        try:
            from . import db as _db
            with _db.get_conn(SETTINGS.db_dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE api_keys SET last_used_at = now() WHERE id = %s",
                        (key_id,))
                conn.commit()
        except Exception as exc:
            import logging; logging.getLogger(__name__).warning("ignored error: %s", exc)
        finally:
            with _touch_lock:
                _touch_running -= 1

    try:
        threading.Thread(target=work, daemon=True).start()
    except RuntimeError:                # 起不了线程就放弃统计，不影响认证
        with _touch_lock:
            _touch_running -= 1


def load_projects(conn, user_id: int, role: str) -> dict[str, str]:
    """读项目授权：{项目: 'readonly'|'write'}。

    admin 返回**全部**项目，均为 write。来源是两个并集：
      1. config/api.yaml 的 projects（授权项目清单，Cognee 数据集按它建）
      2. 磁盘上 projects/ 下的项目目录（list_projects 扫出来）
    只认配置会让「新建项目」在用户管理页的下拉里彻底消失 —— 新项目不在配置里，
    admin 的 projects 里没有它，前端也就没法给它授权（2026-11-25 实测）。
    注意：磁盘上多出来的项目没有 Cognee 数据集，检索时会是空数据集，
    需要补进 config/api.yaml 的 projects 才会真正建立知识库。

    零项目账号返回空 dict，绝不能兜底成「全部项目」。
    """
    if role == "admin":
        names = [str(name) for name in SETTINGS.projects]
        try:
            from engine import projects as _projects
            for item in _projects.list_projects():
                name = str(item.get("name") or "")
                # 没 yaml 的目录不算项目（与 GET /api/projects 口径一致）
                if name and item.get("has_config") and name not in names:
                    names.append(name)
        except Exception:
            # 项目目录读不了不该让登录失败：退回只看配置
            pass
        return {name: "write" for name in names}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT project, access FROM user_projects WHERE user_id = %s",
            (user_id,))
        return {str(row[0]): str(row[1] or "write") for row in cur.fetchall()}


def verify(conn, plain: str) -> dict | None:
    """校验明文 Key，成功返回 user dict，失败返回 None。

    user = {id, username, role, projects: {项目: access}, auth_type, key_id}
    """
    raw = str(plain or "").strip()
    if not raw.startswith(KEY_PREFIX):
        return None
    digest = hash_key(raw)
    with conn.cursor() as cur:
        cur.execute(
            """SELECT k.id, k.user_id, k.expires_at, k.revoked_at,
                      u.username, u.role, u.enabled, u.real_name
               FROM api_keys k JOIN users u ON u.id = k.user_id
               WHERE k.key_hash = %s""",
            (digest,))
        row = cur.fetchone()
    if not row:
        return None
    # key_hash 上有 UNIQUE 索引，SQL 等值查询已保证唯一；此处只校验状态
    if _row_invalid(row):
        return None

    key_id, user_id, _exp, _rev, username, role, _enabled, real_name = row
    user = {
        "id": user_id,
        "username": username,
        "real_name": str(real_name or ""),
        "role": role,
        "projects": load_projects(conn, user_id, role),
        "auth_type": "api_key",
        "key_id": key_id,
        # schema 里 api_keys.scopes 一直存在却从未被读取（2026-11-23 审计发现）：
        # 于是标了 readonly 的 key 实际拥有 owner 的全部权限，能上传/删除。
        # 这里把列读出来，由 require_write / scopes_enforce 判定。
        "scopes": _read_scopes(key_id, conn),
    }
    # 只有真实 psycopg 连接才异步写 last_used_at；单测里的假连接跳过
    if isinstance(conn, psycopg.Connection):
        _touch_last_used(key_id)
    return user

