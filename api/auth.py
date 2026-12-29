"""账号与 API Key：密码哈希、会话、登录登出、Key 管理。"""
from __future__ import annotations

import os
import secrets
import time
from datetime import datetime, timedelta, timezone

import bcrypt
from fastapi import APIRouter, Depends, HTTPException, Request

from . import apikey as _apikey
from . import keysafe as _keysafe
from .deps import current_user, db, require_admin, require_web_session
from .errors import ApiError
from .shared.audit import audit
from . import state as _state
from .state import (TOKEN_TTL_HOURS, TZ, _LOGIN_FAILS, _LOGIN_FAILS_LOCK,
                    _LOGIN_FAIL_MAX, _LOGIN_FAIL_WINDOW)

router = APIRouter()


# ---------- 密码 ----------
def hash_pw(pw: str) -> str:
    raw = pw.encode("utf-8")
    if len(raw) > 72:
        raise HTTPException(400, "密码长度不能超过 72 字节")
    return bcrypt.hashpw(raw, bcrypt.gensalt()).decode()

def verify_pw(pw: str, h: str) -> bool:
    try:
        raw = pw.encode("utf-8")
        if len(raw) > 72:
            return False
        return bcrypt.checkpw(raw, h.encode())
    except Exception:
        return False

MOBILE_CLIENT_TYPES = {"harmony", "mobile"}
MOBILE_TOKEN_TTL_HOURS = int(os.environ.get("SW_MOBILE_TOKEN_TTL_HOURS", str(30 * 24)))


def _normalize_client_type(raw: str | None) -> str:
    ct = str(raw or "web").strip().lower()
    return ct if ct in MOBILE_CLIENT_TYPES else "web"


def _ttl_for_client(client_type: str) -> int:
    if client_type in MOBILE_CLIENT_TYPES:
        return MOBILE_TOKEN_TTL_HOURS
    return int(getattr(_state, "TOKEN_TTL_HOURS", TOKEN_TTL_HOURS) or TOKEN_TTL_HOURS)


def _client_type_from_ua(ua: str | None) -> str:
    text = str(ua or "")
    for ct in MOBILE_CLIENT_TYPES:
        if text.startswith(f"[{ct}]"):
            return ct
    return "web"


# ---------- 认证 ----------
def create_session(
    conn,
    user_id: int,
    ip: str,
    ua: str,
    *,
    ttl_hours: int | None = None,
) -> str:
    token = secrets.token_urlsafe(32)
    eff_ttl = int(ttl_hours) if ttl_hours is not None else int(
        getattr(_state, "TOKEN_TTL_HOURS", TOKEN_TTL_HOURS) or TOKEN_TTL_HOURS
    )
    exp = datetime.now(TZ) + timedelta(hours=eff_ttl)
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO sessions(user_id, token, expires_at, ip, ua) VALUES(%s,%s,%s,%s,%s)",
            (user_id, token, exp, ip, ua),
        )
    conn.commit()
    return token

def get_user(conn, token: str):
    with conn.cursor() as cur:
        cur.execute(
            """SELECT u.id, u.username, u.role, u.enabled, s.expires_at, u.real_name, s.ua
               FROM sessions s JOIN users u ON u.id = s.user_id
               WHERE s.token = %s""",
            (token,),
        )
        row = cur.fetchone()
    if not row or not row[3]:
        return None
    now = datetime.now(TZ)
    exp = row[4]
    if exp < now:
        return None
    ua = row[6] if len(row) > 6 else ""
    ttl_hours = _ttl_for_client(_client_type_from_ua(ua))
    if ttl_hours > 0 and (exp - now) < timedelta(hours=ttl_hours / 2):
        new_exp = now + timedelta(hours=ttl_hours)
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sessions SET expires_at = %s WHERE token = %s",
                    (new_exp, token),
                )
            conn.commit()
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
    return {"id": row[0], "username": row[1], "role": row[2],
            "real_name": row[5] or ""}

def user_projects(conn, user_id: int, role: str) -> dict[str, str]:
    """项目授权：{项目名: 'readonly'|'write'}。

    admin 返回配置里的全部项目（write）。普通账号查 user_projects.access；
    零项目返回空 dict，调用方必须当成「没有数据」，不能兜底成全部。
    """
    return _apikey.load_projects(conn, user_id, role)


# ---------- 登录限速 ----------
# 计数状态在 api.state，读写逻辑跟着登录端点放在这里。
def _client_ip(request: Request) -> str:
    """取客户端 IP；拿不到时用空串，避免 None 拼进 key。"""
    client = getattr(request, "client", None)
    return str(getattr(client, "host", "") or "")


def _prune_login_fails(now: float) -> None:
    """清掉窗口外的失败时间戳，防止字典无限增长。调用方必须持锁。"""
    cutoff = now - _LOGIN_FAIL_WINDOW
    for key in list(_LOGIN_FAILS):
        kept = [ts for ts in _LOGIN_FAILS[key] if ts > cutoff]
        if kept:
            _LOGIN_FAILS[key] = kept
        else:
            del _LOGIN_FAILS[key]


def _check_login_rate(key: str, now: float) -> None:
    """窗口内失败已达上限就抛 429；调用方在拿到 now 后、校验密码前调用。"""
    with _LOGIN_FAILS_LOCK:
        _prune_login_fails(now)
        recent = _LOGIN_FAILS.get(key, [])
        if len(recent) >= _LOGIN_FAIL_MAX:
            # 最早一次失败滚出窗口后才能重试，至少 1 秒，避免提示 0 秒
            retry_after = max(1, int(_LOGIN_FAIL_WINDOW - (now - min(recent))) + 1)
            raise ApiError(
                429, "TOO_MANY_ATTEMPTS",
                f"登录失败次数过多，请 {retry_after} 秒后再试",
                f"{_LOGIN_FAIL_WINDOW // 60} 分钟内同一账号 + IP 失败 "
                f"{_LOGIN_FAIL_MAX} 次会暂时锁定",
                retry_after=retry_after)


def _record_login_fail(key: str) -> None:
    with _LOGIN_FAILS_LOCK:
        _LOGIN_FAILS.setdefault(key, []).append(time.monotonic())


def _clear_login_fail(key: str) -> None:
    """成功登录清空该 key 的失败记录，避免正常用户被历史失败拖累。"""
    with _LOGIN_FAILS_LOCK:
        _LOGIN_FAILS.pop(key, None)


# ---------- 登录 / 会话端点 ----------
@router.post("/api/login")
def api_login(request: Request, body: dict, conn=Depends(db)):
    username = (body.get("username") or "").strip()
    password = body.get("password") or ""
    if not username or not password:
        raise HTTPException(400, "用户名或密码为空")
    ip = _client_ip(request)
    key = f"{username}|{ip}"
    now = time.monotonic()
    _check_login_rate(key, now)

    with conn.cursor() as cur:
        cur.execute(
            "SELECT id, password_hash, role, enabled FROM users WHERE username = %s",
            (username,),
        )
        row = cur.fetchone()
    if not row or not verify_pw(password, row[1]):
        _record_login_fail(key)
        raise HTTPException(401, "用户名或密码错误")
    if not row[3]:
        raise HTTPException(403, "账号已禁用")
    _clear_login_fail(key)
    client_type = _normalize_client_type(body.get("client_type"))
    ttl_hours = _ttl_for_client(client_type)
    raw_ua = request.headers.get("user-agent", "")
    device_id = str(body.get("device_id") or "").strip()[:64]
    if client_type in MOBILE_CLIENT_TYPES:
        tag = f"[{client_type}]" + (f" device={device_id}" if device_id else "")
        stored_ua = f"{tag} {raw_ua}"[:250]
    else:
        stored_ua = raw_ua
    token = create_session(conn, row[0], ip, stored_ua, ttl_hours=ttl_hours)
    audit(conn, row[0], "login", ip=ip, detail={"client_type": client_type, "ttl_hours": ttl_hours})
    return {
        "token": token,
        "username": username,
        "role": row[2],
        "client_type": client_type,
        "ttl_hours": ttl_hours,
    }

@router.get("/api/me")
def api_me(user=Depends(current_user)):
    return {"id": user["id"], "username": user["username"],
            "real_name": user.get("real_name", ""),
            "role": user["role"], "projects": user["projects"]}

@router.post("/api/logout")
def api_logout(request: Request, user=Depends(current_user), conn=Depends(db)):
    """退出登录：服务端删 session，旧 token 立即失效（不是只清前端 localStorage）。"""
    token = request.headers.get("x-token", "")
    with conn.cursor() as cur:
        cur.execute("DELETE FROM sessions WHERE token=%s", (token,))
    conn.commit()
    audit(conn, user["id"], "logout", ip=_client_ip(request))
    return {"ok": True}


# ---------- /api/sw 身份与 Key ----------
@router.get("/api/sw/me")
def api_sw_me(user=Depends(current_user)):
    """当前身份、角色、项目权限与认证方式。"""
    return {
        "username": user["username"],
        "real_name": user.get("real_name", ""),
        "role": user["role"],
        "projects": user.get("projects") or {},
        "auth_type": user.get("auth_type", "session"),
    }


# ---------- 飞书账号绑定与免登 ----------
@router.get("/api/feishu/binding")
def api_get_feishu_binding(user=Depends(current_user), conn=Depends(db)):
    from .shared import feishu_field as _ff
    return {"items": _ff.get_user_bindings(conn, user["id"])}


@router.post("/api/sw/feishu/bind-token")
def api_create_feishu_bind_token(body: dict | None = None, user=Depends(current_user)):
    """由受信桥接（admin API Key）为未绑定飞书用户签发一次性绑定 token。"""
    from .apikey import is_readonly_key
    from .shared import feishu_field as _ff
    if user.get("role") != "admin" or is_readonly_key(user):
        raise HTTPException(403, "仅管理员或非只读受信桥接可签发绑定 token")
    open_id = str((body or {}).get("open_id") or "").strip()
    tenant_key = str((body or {}).get("tenant_key") or "").strip()
    if not open_id:
        raise HTTPException(400, "open_id 必填")
    return {"ok": True, "token": _ff.create_bind_token(open_id, tenant_key=tenant_key)}


@router.post("/api/sw/feishu/login-token")
def api_create_feishu_login_token(body: dict | None = None, user=Depends(current_user), conn=Depends(db)):
    """由受信桥接（admin API Key）为已绑定且启用的飞书用户签发 60s 一次性免登票据。"""
    from .apikey import is_readonly_key
    from .shared import feishu_field as _ff
    if user.get("role") != "admin" or is_readonly_key(user):
        raise HTTPException(403, "仅管理员或非只读受信桥接可签发免登票据")
    open_id = str((body or {}).get("open_id") or "").strip()
    if not open_id:
        raise HTTPException(400, "open_id 必填")
    bound = _ff.resolve_bound_user(conn, open_id)
    if not bound:
        raise HTTPException(403, "该飞书账号尚未绑定或对应用户已禁用")
    if user.get("auth_type") == "api_key" and bound.get("role") == "admin":
        raise HTTPException(403, "禁止通过 API Key 为管理员签发 Web 免登票据")
    return {"ok": True, "token": _ff.create_login_token(open_id), "expires_in": _ff.LOGIN_TOKEN_TTL_SECONDS}


@router.post("/api/feishu/login-by-token")
def api_feishu_login_by_token(body: dict, request: Request, conn=Depends(db)):
    """消费一次性免登票据，签发真实 Web session token。"""
    from .shared import feishu_field as _ff
    tok = str((body or {}).get("token") or "").strip()
    if not tok:
        raise HTTPException(400, "token 必填")
    rec = _ff.consume_login_token(tok)
    if not rec:
        raise HTTPException(401, "免登链接已过期或已使用，请重新打开或手动登录")
    bound = _ff.resolve_bound_user(conn, str(rec.get("open_id") or "").strip())
    if not bound:
        raise HTTPException(403, "该飞书账号未绑定有效的工作台用户")
    ip = _client_ip(request)
    sess_tok = create_session(conn, bound["id"], ip, request.headers.get("user-agent", "")[:200])
    audit(conn, bound["id"], "feishu_sso_login", target=bound["username"], detail={"role": bound["role"]}, ip=ip)
    return {"ok": True, "token": sess_tok, "username": bound["username"], "role": bound["role"]}


@router.post("/api/feishu/bind")
def api_bind_feishu(request: Request, user=Depends(require_web_session), conn=Depends(db), body: dict | None = None):
    """将当前工作台账号与飞书 open_id 绑定（仅允许 Web 会话）。"""
    from .shared import feishu_field as _ff
    data = body if isinstance(body, dict) else {}
    token = str(data.get("token") or "").strip()
    open_id = str(data.get("open_id") or "").strip()
    tenant_key = str(data.get("tenant_key") or "").strip()
    if token:
        rec = _ff.consume_bind_token(token)
        if not rec:
            raise HTTPException(400, "绑定链接已失效或已使用，请在飞书重新向机器人发消息获取")
        open_id = rec["open_id"]
        tenant_key = rec.get("tenant_key") or tenant_key
    elif not open_id:
        raise HTTPException(400, "请提供 token 或 open_id")
    elif user.get("role") != "admin":
        raise HTTPException(403, "请通过飞书机器人发送的绑定链接完成绑定")
    try:
        bound = _ff.bind_feishu_user(
            conn, user["id"], open_id, tenant_key=tenant_key, allow_reassign=(user.get("role") == "admin")
        )
    except ValueError as e:
        raise HTTPException(409, str(e)) from None
    if conn is not None:
        audit(conn, user["id"], "feishu_bind", target=open_id, detail={"tenant_key": tenant_key}, ip=_client_ip(request))
    return {"ok": True, "binding": bound}


@router.delete("/api/feishu/binding")
def api_unbind_feishu(open_id: str = "", request: Request = None, user=Depends(require_web_session), conn=Depends(db)):
    from .shared import feishu_field as _ff
    removed = _ff.delete_user_binding(conn, user["id"], open_id=open_id.strip())
    if conn is not None:
        audit(conn, user["id"], "feishu_unbind", target=open_id or "*", detail={"removed": removed}, ip=_client_ip(request) if request else "")
    return {"ok": True, "removed": removed}


@router.post("/api/sw/keys")
def api_create_key(body: dict, request: Request, conn=Depends(db),
                   user=Depends(require_admin)):
    """签发 API Key。

    明文同时用对称加密存一份（``secret_enc``），供管理员在用户管理页随时查看；
    审计仍只记前缀和名字，绝不把明文写进审计日志。
    """
    username = str(body.get("user") or user["username"]).strip()
    name = str(body.get("name") or "").strip()
    if not name:
        raise ApiError(400, "VALIDATION", "name 必填")
    expires_days = body.get("expires_days")
    if expires_days is not None:
        try:
            expires_days = int(expires_days)
        except (TypeError, ValueError):
            raise ApiError(400, "VALIDATION", "expires_days 必须是整数或 null")
        if expires_days <= 0:
            raise ApiError(400, "VALIDATION", "expires_days 必须大于 0")

    with conn.cursor() as cur:
        cur.execute("SELECT id, role, enabled FROM users WHERE username = %s",
                    (username,))
        row = cur.fetchone()
    if not row or not row[2]:
        raise ApiError(400, "VALIDATION", f"用户不存在或已禁用：{username}")

    plain, digest, prefix = _apikey.generate_key()
    expires_at = (datetime.now(TZ) + timedelta(days=expires_days)
                  if expires_days else None)
    scopes = body.get("scopes")
    if scopes is not None and not isinstance(scopes, list):
        raise ApiError(400, "VALIDATION", "scopes 必须是数组或 null")
    # 加密失败不阻断签发：认证仍可用 key_hash，只是后台看不到明文
    try:
        secret_enc = _keysafe.encrypt(plain, _state.ROOT)
    except Exception:
        secret_enc = None
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO api_keys(user_id, name, key_hash, key_prefix,
                                    scopes, expires_at, secret_enc)
               VALUES(%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            (row[0], name, digest, prefix,
             [str(x) for x in scopes] if scopes else None, expires_at,
             secret_enc),
        )
        key_id = cur.fetchone()[0]
    conn.commit()

    # 审计只记前缀和名字，明文 Key 绝不进审计
    audit(conn, user["id"], "create_api_key", target=f"api_key:{key_id}",
          detail={"user": username, "name": name, "prefix": prefix,
                  "expires_at": str(expires_at) if expires_at else None},
          ip=_client_ip(request))
    return {
        "key": plain,
        "id": key_id,
        "name": name,
        "prefix": prefix,
        "user": username,
        "expires_at": expires_at.isoformat() if expires_at else None,
    }


def _require_web_session(user) -> None:
    """Key 管理类端点只认 Web 会话（2026-12-05 审计 P0）。"""
    if user.get("auth_type") != "session":
        raise HTTPException(
            403, "API Key 不能访问凭据管理接口（只允许 Web 登录会话）")


@router.post("/api/sw/keys/{key_id}/reveal")
def api_reveal_key(key_id: int, request: Request, conn=Depends(db),
                   user=Depends(current_user)):
    """解密并返回单把 Key 的明文（仅 Web 会话；admin 或本人）。

    2026-12-05 审计要求列表接口永不返回明文；这里恢复「管理员按需查看」
    的原有用法，但一次只解密一把 Key，且每次查看写审计（只记前缀）。
    签发于加密改造前的老 Key 没有 secret_enc，返回 409 让前端提示重签。
    """
    _require_web_session(user)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT user_id, key_prefix, secret_enc FROM api_keys WHERE id = %s",
            (key_id,))
        row = cur.fetchone()
    if not row:
        raise ApiError(404, "KEY_NOT_FOUND", f"API Key 不存在：{key_id}")
    if user["role"] != "admin" and row[0] != user["id"]:
        raise ApiError(403, "FORBIDDEN", "只能查看自己的 API Key")
    if not row[2]:
        raise ApiError(409, "LEGACY_KEY",
                       "该 Key 签发于加密改造前，库里没有可解密的明文，请重新签发")
    plain = _keysafe.decrypt(row[2], _state.ROOT)
    if not plain:
        raise ApiError(409, "SECRET_UNREADABLE",
                       "该 Key 的加密明文无法解密（密钥文件已更换），请重新签发")
    audit(conn, user["id"], "reveal_api_key", target=f"api_key:{key_id}",
          detail={"prefix": row[1]}, ip=_client_ip(request))
    return {"id": key_id, "key": plain, "prefix": row[1]}


@router.get("/api/sw/keys")
def api_list_keys(conn=Depends(db), user=Depends(current_user)):
    """admin 看全部；普通账号只看自己的。**只允许 Web 会话**。

    2026-12-05 审计 P0：此前只依赖 current_user，admin 所属的 API Key 会让
    admin 分支全量枚举并解密所有用户的 secret，普通账号的只读 Key 也能读到
    同账号其它 Key 的明文从而提权。现在：
      1) auth_type=api_key 一律 403（Key 管理只认 Web 登录会话）；
      2) 默认不再返回明文，``secret`` 恒为 null（明文只在签发时展示一次）。
    """
    _require_web_session(user)
    with conn.cursor() as cur:
        if user["role"] == "admin":
            cur.execute(
                """SELECT k.id, k.user_id, u.username, u.real_name, k.name,
                          k.key_prefix, k.scopes, k.expires_at, k.created_at,
                          k.last_used_at, k.revoked_at
                   FROM api_keys k JOIN users u ON u.id = k.user_id
                   ORDER BY k.id DESC""")
        else:
            cur.execute(
                """SELECT k.id, k.user_id, u.username, u.real_name, k.name,
                          k.key_prefix, k.scopes, k.expires_at, k.created_at,
                          k.last_used_at, k.revoked_at
                   FROM api_keys k JOIN users u ON u.id = k.user_id
                   WHERE k.user_id = %s ORDER BY k.id DESC""", (user["id"],))
        rows = cur.fetchall()
    now = datetime.now(timezone.utc)
    items = []
    for r in rows:
        exp = r[7]
        expired = bool(exp and (exp if exp.tzinfo else exp.replace(tzinfo=timezone.utc)) <= now)
        # 明文只在签发时展示一次，列表接口永不返回（2026-12-05 审计 P0）
        secret = None
        items.append({
            "id": r[0], "user_id": r[1], "user": r[2],
            "real_name": r[3] or "", "name": r[4],
            "prefix": r[5], "scopes": r[6],
            "expires_at": str(r[7]) if r[7] else None,
            "created_at": str(r[8]) if r[8] else None,
            "last_used_at": str(r[9]) if r[9] else None,
            "revoked_at": str(r[10]) if r[10] else None,
            "revoked": r[10] is not None,
            "active": r[10] is None and not expired,
            "secret": secret,
        })
    return {"total": len(items), "items": items}


@router.delete("/api/sw/keys/{key_id}")
def api_revoke_key(key_id: int, request: Request, conn=Depends(db),
                   user=Depends(current_user)):
    """吊销（软删，写 revoked_at）。只能吊销自己的；admin 可吊销任何。

    2026-12-05 审计 P0：同样只允许 Web 会话——否则 admin 的 Key 能吊销任何人的 Key。
    """
    _require_web_session(user)
    with conn.cursor() as cur:
        cur.execute("SELECT user_id, name, revoked_at FROM api_keys WHERE id = %s",
                    (key_id,))
        row = cur.fetchone()
    if not row:
        raise ApiError(404, "KEY_NOT_FOUND", f"API Key 不存在：{key_id}")
    if user["role"] != "admin" and row[0] != user["id"]:
        raise ApiError(403, "FORBIDDEN", "只能吊销自己的 API Key")
    with conn.cursor() as cur:
        cur.execute(
            "UPDATE api_keys SET revoked_at = now() WHERE id = %s AND revoked_at IS NULL",
            (key_id,))
        changed = cur.rowcount
    conn.commit()
    audit(conn, user["id"], "revoke_api_key", target=f"api_key:{key_id}",
          detail={"name": row[1], "changed": changed}, ip=_client_ip(request))
    return {"ok": True, "id": key_id, "revoked": bool(changed)}


# ---------- 个人凭据（LLM / IMA / 飞书） ----------
@router.get("/api/me/credentials")
def me_get_credentials(conn=Depends(db), user=Depends(current_user)):
    from . import user_creds as _uc
    return {
        "user_id": user["id"],
        "username": user["username"],
        "role": user["role"],
        "credentials": _uc.get_user_masked_creds(conn, user["id"]),
        "sources": _uc.get_user_cred_sources(conn, user["id"]),
    }


@router.put("/api/me/credentials")
def me_put_credentials(body: dict, request: Request,
                       conn=Depends(db), user=Depends(require_web_session)):
    _require_web_session(user)
    from . import user_creds as _uc
    updated = {}
    try:
        for prov in _uc.PROVIDERS:
            if prov in body and isinstance(body[prov], dict):
                updated[prov] = _uc.upsert_user_cred(conn, user["id"], prov, body[prov])
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    audit(conn, user["id"], "update_my_credentials", target=str(user["id"]),
          detail={"providers": list(updated.keys())}, ip=_client_ip(request))
    return {
        "ok": True,
        "credentials": _uc.get_user_masked_creds(conn, user["id"]),
        "sources": _uc.get_user_cred_sources(conn, user["id"]),
    }


@router.delete("/api/me/credentials/{provider}")
def me_delete_credential(provider: str, request: Request,
                         conn=Depends(db), user=Depends(require_web_session)):
    _require_web_session(user)
    from . import user_creds as _uc
    if provider not in _uc.PROVIDERS:
        raise HTTPException(400, f"不支持的凭据类型: {provider}")
    _uc.delete_user_cred(conn, user["id"], provider)
    audit(conn, user["id"], "delete_my_credential", target=f"{user['id']}:{provider}",
          ip=_client_ip(request))
    return {
        "ok": True,
        "credentials": _uc.get_user_masked_creds(conn, user["id"]),
        "sources": _uc.get_user_cred_sources(conn, user["id"]),
    }
