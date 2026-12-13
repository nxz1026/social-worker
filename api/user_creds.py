"""用户级外部凭据管理（LLM / IMA / 飞书）：加密存储、脱敏展示、按用户解析（默认回退 admin）。"""
from __future__ import annotations

import json
import logging
from typing import Any

from . import keysafe as _keysafe
from . import state as _state

log = logging.getLogger("social-work.user_creds")

PROVIDERS = ("llm", "decision_llm", "embedding", "ima", "feishu")

PROVIDER_FIELDS: dict[str, tuple[str, ...]] = {
    "llm": ("base_url", "api_key", "model_id"),
    "decision_llm": ("enabled", "protocol", "base_url", "api_key", "model_id"),
    "embedding": ("backend", "base_url", "api_key", "model_id", "dimensions"),
    "ima": ("client_id", "api_key"),
    "feishu": ("app_id", "app_secret"),
}

SECRET_FIELDS = {"api_key", "app_secret"}


def ensure_table(conn) -> None:
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS user_credentials (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                provider TEXT NOT NULL,
                config_enc TEXT NOT NULL,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                PRIMARY KEY (user_id, provider)
            )
            """
        )
    conn.commit()


def mask_secret(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "****"
    return f"{s[:3]}****{s[-4:]}"


def mask_config(provider: str, cfg: dict[str, Any]) -> dict[str, Any]:
    fields = PROVIDER_FIELDS.get(provider, ())
    out: dict[str, Any] = {}
    for k in fields:
        v = str(cfg.get(k) or "").strip()
        if k in SECRET_FIELDS:
            out[k] = mask_secret(v) if v else ""
            out[f"has_{k}"] = bool(v)
        else:
            out[k] = v
    return out


def _decrypt_row(enc: str) -> dict[str, str]:
    if not enc:
        return {}
    try:
        plain = _keysafe.decrypt(enc, _state.ROOT)
        data = json.loads(plain)
        return {str(k): str(v or "").strip() for k, v in data.items()} if isinstance(data, dict) else {}
    except Exception as exc:
        log.warning("解密用户凭据失败: %s", exc)
        return {}


def get_user_raw_creds(conn, user_id: int) -> dict[str, dict[str, str]]:
    ensure_table(conn)
    with conn.cursor() as cur:
        cur.execute(
            "SELECT provider, config_enc FROM user_credentials WHERE user_id = %s",
            (user_id,),
        )
        rows = cur.fetchall()
    result: dict[str, dict[str, str]] = {}
    for prov, enc in rows:
        if prov in PROVIDERS:
            result[prov] = _decrypt_row(enc)
    return result


def get_user_masked_creds(conn, user_id: int) -> dict[str, dict[str, Any]]:
    raw = get_user_raw_creds(conn, user_id)
    return {p: mask_config(p, raw.get(p, {})) for p in PROVIDERS}


def get_user_cred_sources(conn, user_id: int) -> dict[str, str]:
    """返回各 provider 当前生效来源：'user'（本人覆盖）| 'admin'（继承 admin）| 'empty'（均未配）。"""
    own = get_user_raw_creds(conn, user_id)
    admin_id = _get_admin_user_id(conn)
    adm = get_user_raw_creds(conn, admin_id) if (admin_id is not None and admin_id != user_id) else {}
    sources: dict[str, str] = {}
    for p in PROVIDERS:
        if any(own.get(p, {}).values()):
            sources[p] = "user"
        elif any(adm.get(p, {}).values()):
            sources[p] = "admin"
        else:
            sources[p] = "empty"
    return sources


def upsert_user_cred(conn, user_id: int, provider: str, payload: dict[str, Any]) -> dict[str, Any]:
    if provider not in PROVIDERS:
        raise ValueError(f"不支持的 provider: {provider}")
    ensure_table(conn)
    existing = get_user_raw_creds(conn, user_id).get(provider, {})
    merged: dict[str, str] = {}
    for k in PROVIDER_FIELDS[provider]:
        if k in payload:
            val = str(payload.get(k) or "").strip()
            # 若前端回传脱敏占位符或空串且字段是密钥，空串表示清空，含 **** 且未改则保留原值
            if k in SECRET_FIELDS and "****" in val and existing.get(k):
                merged[k] = existing[k]
            else:
                merged[k] = val
        elif k in existing:
            merged[k] = existing[k]

    if not any(merged.values()):
        delete_user_cred(conn, user_id, provider)
        return mask_config(provider, {})

    enc = _keysafe.encrypt(json.dumps(merged, ensure_ascii=False), _state.ROOT)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO user_credentials (user_id, provider, config_enc, updated_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (user_id, provider)
            DO UPDATE SET config_enc = EXCLUDED.config_enc, updated_at = NOW()
            """,
            (user_id, provider, enc),
        )
    conn.commit()
    return mask_config(provider, merged)


def delete_user_cred(conn, user_id: int, provider: str) -> None:
    if provider not in PROVIDERS:
        raise ValueError(f"不支持的 provider: {provider}")
    ensure_table(conn)
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM user_credentials WHERE user_id = %s AND provider = %s",
            (user_id, provider),
        )
    conn.commit()


def _get_admin_user_id(conn) -> int | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM users WHERE role = 'admin' AND enabled = TRUE ORDER BY id ASC LIMIT 1"
        )
        row = cur.fetchone()
    return int(row[0]) if row else None


def resolve_provider_config(conn, user_id: int | None, provider: str) -> dict[str, str]:
    """解析用户凭据：优先用户自身配置，未配置或字段全空时回退到 admin 配置。"""
    if provider not in PROVIDERS:
        return {}
    if user_id is not None:
        own = get_user_raw_creds(conn, int(user_id)).get(provider, {})
        if any(own.values()):
            return own
    admin_id = _get_admin_user_id(conn)
    if admin_id is not None and admin_id != user_id:
        adm = get_user_raw_creds(conn, admin_id).get(provider, {})
        if any(adm.values()):
            return adm
    return {}


def resolve_for_user(user_id: int | None, provider: str, conn=None) -> dict[str, str]:
    """便捷解析入口：请求内已有连接就复用，后台任务没有连接才自建短连接。"""
    if conn is not None:
        return resolve_provider_config(conn, user_id, provider)
    try:
        import psycopg
        from .state import PG_DSN
        own = psycopg.connect(PG_DSN)
    except Exception as exc:  # 凭据是可选增强：连不上库就回退环境变量/配置
        log.warning("读取用户凭据失败，回退全局配置: %s", exc)
        return {}
    try:
        return resolve_provider_config(own, user_id, provider)
    finally:
        own.close()
