"""飞书账号绑定核心逻辑（open_id <-> 工作台用户）。

飞书事件长连接、消息/卡片处理已统一归口至独立服务 `sw-bridge`；
本模块仅保留 Web 端与 `sw-bridge` 共用的绑定、解绑与身份解析能力。
"""
from __future__ import annotations

import secrets
import threading
import time
from typing import Any

_MEM_LOCK = threading.Lock()
_BIND_TOKENS: dict[str, dict[str, Any]] = {}
_LOGIN_TOKENS: dict[str, dict[str, Any]] = {}
_MEM_BINDINGS: dict[str, dict[str, Any]] = {}

BIND_TOKEN_TTL_SECONDS = 15 * 60
LOGIN_TOKEN_TTL_SECONDS = 60
_MAX_TOKENS = 2000


# --------------------------------------------------------------------------
# 账号绑定（open_id <-> user_id）
# --------------------------------------------------------------------------

def _prune_bind_tokens(now: float) -> None:
    """清理已过期的绑定 token，并按上限淘汰最旧条目（调用方需持有 _MEM_LOCK）。"""
    expired = [k for k, v in _BIND_TOKENS.items()
               if float(v.get("expires_at") or 0) <= now]
    for k in expired:
        _BIND_TOKENS.pop(k, None)
    while len(_BIND_TOKENS) >= _MAX_TOKENS:
        _BIND_TOKENS.pop(next(iter(_BIND_TOKENS)), None)


def create_bind_token(open_id: str, tenant_key: str = "") -> str:
    tok = secrets.token_urlsafe(24)
    now = time.time()
    with _MEM_LOCK:
        _prune_bind_tokens(now)
        _BIND_TOKENS[tok] = {
            "open_id": open_id,
            "tenant_key": tenant_key,
            "expires_at": now + BIND_TOKEN_TTL_SECONDS,
        }
    return tok


def consume_bind_token(token: str) -> dict[str, Any] | None:
    tok = str(token or "").strip()
    if not tok:
        return None
    now = time.time()
    with _MEM_LOCK:
        _prune_bind_tokens(now)
        rec = _BIND_TOKENS.pop(tok, None)
    if not rec or rec["expires_at"] < now:
        return None
    return rec


def _prune_login_tokens(now: float) -> None:
    """清理已过期的免登票据，并按上限淘汰最旧条目（调用方需持有 _MEM_LOCK）。"""
    expired = [k for k, v in _LOGIN_TOKENS.items()
               if float(v.get("expires_at") or 0) <= now]
    for k in expired:
        _LOGIN_TOKENS.pop(k, None)
    while len(_LOGIN_TOKENS) >= _MAX_TOKENS:
        _LOGIN_TOKENS.pop(next(iter(_LOGIN_TOKENS)), None)


def create_login_token(open_id: str) -> str:
    """签发 60 秒一次性 Web 免登票据（仅用于已绑定的飞书用户）。"""
    oid = str(open_id or "").strip()
    if not oid:
        raise ValueError("open_id 不能为空")
    tok = secrets.token_urlsafe(24)
    now = time.time()
    with _MEM_LOCK:
        _prune_login_tokens(now)
        _LOGIN_TOKENS[tok] = {
            "open_id": oid,
            "expires_at": now + LOGIN_TOKEN_TTL_SECONDS,
        }
    return tok


def consume_login_token(token: str) -> dict[str, Any] | None:
    """单次消费免登票据；过期或已使用返回 None。"""
    tok = str(token or "").strip()
    if not tok:
        return None
    now = time.time()
    with _MEM_LOCK:
        _prune_login_tokens(now)
        rec = _LOGIN_TOKENS.pop(tok, None)
    if not rec or float(rec.get("expires_at") or 0) < now:
        return None
    return rec


def bind_feishu_user(
    conn,
    user_id: int,
    open_id: str,
    tenant_key: str = "",
    allow_reassign: bool = False,
) -> dict[str, Any]:
    oid = str(open_id or "").strip()
    if not oid:
        raise ValueError("open_id 不能为空")
    if conn is None:
        with _MEM_LOCK:
            prev = _MEM_BINDINGS.get(oid)
            if (
                prev is not None
                and int(prev.get("user_id") or 0) != int(user_id)
                and not allow_reassign
            ):
                raise ValueError("该飞书账号已绑定其他工作台用户，请先解绑")
            rec = {"open_id": oid, "user_id": int(user_id), "tenant_key": tenant_key}
            _MEM_BINDINGS[oid] = rec
            return rec
    with conn.cursor() as cur:
        cur.execute(
            "SELECT user_id FROM user_feishu_bindings WHERE open_id = %s",
            (oid,),
        )
        existing = cur.fetchone()
        if (
            existing is not None
            and int(existing[0]) != int(user_id)
            and not allow_reassign
        ):
            raise ValueError("该飞书账号已绑定其他工作台用户，请先解绑")
        cur.execute(
            """
            INSERT INTO user_feishu_bindings (open_id, user_id, tenant_key)
            VALUES (%s, %s, %s)
            ON CONFLICT (open_id) DO UPDATE
                SET user_id = EXCLUDED.user_id,
                    tenant_key = EXCLUDED.tenant_key,
                    bound_at = now()
            """,
            (oid, int(user_id), str(tenant_key or "")),
        )
    conn.commit()
    return {"open_id": oid, "user_id": int(user_id), "tenant_key": str(tenant_key or "")}


def get_user_bindings(conn, user_id: int) -> list[dict[str, Any]]:
    if conn is None:
        with _MEM_LOCK:
            return [dict(v) for v in _MEM_BINDINGS.values() if v["user_id"] == int(user_id)]
    with conn.cursor() as cur:
        cur.execute(
            "SELECT open_id, tenant_key, bound_at FROM user_feishu_bindings WHERE user_id=%s ORDER BY bound_at DESC",
            (int(user_id),),
        )
        rows = cur.fetchall()
    return [{"open_id": r[0], "tenant_key": r[1], "bound_at": str(r[2])} for r in rows]


def delete_user_binding(conn, user_id: int, open_id: str = "") -> int:
    if conn is None:
        with _MEM_LOCK:
            keys = [
                k for k, v in _MEM_BINDINGS.items()
                if v["user_id"] == int(user_id) and (not open_id or k == open_id)
            ]
            for k in keys:
                _MEM_BINDINGS.pop(k, None)
            return len(keys)
    with conn.cursor() as cur:
        if open_id:
            cur.execute(
                "DELETE FROM user_feishu_bindings WHERE user_id=%s AND open_id=%s",
                (int(user_id), open_id),
            )
        else:
            cur.execute("DELETE FROM user_feishu_bindings WHERE user_id=%s", (int(user_id),))
        cnt = cur.rowcount or 0
    conn.commit()
    return cnt


def resolve_bound_user(conn, open_id: str) -> dict[str, Any] | None:
    """把飞书 open_id 映射为工作台有效用户（含 role 与项目权限字典）。"""
    oid = str(open_id or "").strip()
    if not oid:
        return None
    if conn is None:
        with _MEM_LOCK:
            rec = _MEM_BINDINGS.get(oid)
            return dict(rec["user"]) if (rec and isinstance(rec.get("user"), dict)) else None

    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT u.id, u.username, u.role, u.enabled, COALESCE(u.real_name, '')
            FROM user_feishu_bindings b
            JOIN users u ON u.id = b.user_id
            WHERE b.open_id = %s
            """,
            (oid,),
        )
        row = cur.fetchone()
    if not row or not row[3]:
        return None
    from api.auth import user_projects

    uid, username, role, _enabled, real_name = row
    return {
        "id": uid,
        "username": username,
        "real_name": real_name,
        "role": role,
        "projects": user_projects(conn, uid, role),
        "auth_type": "feishu",
    }
