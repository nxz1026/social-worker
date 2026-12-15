"""用户级外部凭据管理（LLM / IMA / 飞书）：加密存储、脱敏展示、按用户解析（默认回退 admin）。"""
from __future__ import annotations

import json
import logging
import os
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


def get_system_default_creds() -> dict[str, dict[str, str]]:
    """读取服务端环境变量与 config/api.yaml 中已生效的默认配置（脱敏前原始值）。"""
    env = os.environ
    llm_cfg: dict[str, str] = {}
    try:
        from . import settings as _settings
        s = _settings.load()
        if isinstance(s.llm, dict):
            llm_cfg = {k: str(v or "").strip() for k, v in s.llm.items()}
    except Exception:
        pass

    def _pick(*keys: str, fallback: str = "") -> str:
        for k in keys:
            v = (env.get(k) or "").strip()
            if v:
                return v
        return fallback

    raw: dict[str, dict[str, str]] = {
        "llm": {
            "base_url": _pick("LLM_BASE_URL", "LLM_ENDPOINT", fallback=llm_cfg.get("base_url", "")),
            "api_key": _pick("LLM_API_KEY", fallback=llm_cfg.get("api_key", "")),
            "model_id": _pick("LLM_MODEL_ID", "LLM_MODEL", fallback=llm_cfg.get("model_id", "")),
        },
        "decision_llm": {
            "enabled": _pick("DECISION_LLM_ENABLED"),
            "protocol": _pick("DECISION_LLM_PROTOCOL"),
            "base_url": _pick("DECISION_LLM_BASE_URL", "DECISION_LLM_ENDPOINT"),
            "api_key": _pick("DECISION_LLM_API_KEY"),
            "model_id": _pick("DECISION_LLM_MODEL_ID", "DECISION_LLM_MODEL"),
        },
        "embedding": {
            "backend": _pick("EMBEDDING_BACKEND", "KB_BACKEND"),
            "base_url": _pick("EMBEDDING_BASE_URL", "EMBEDDING_ENDPOINT"),
            "api_key": _pick("EMBEDDING_API_KEY"),
            "model_id": _pick("EMBEDDING_MODEL", "EMBEDDING_MODEL_ID"),
            "dimensions": _pick("EMBEDDING_DIMENSIONS"),
        },
        "ima": {
            "client_id": _pick("IMA_CLIENT_ID"),
            "api_key": _pick("IMA_API_KEY"),
        },
        "feishu": {
            "app_id": _pick("FEISHU_APP_ID"),
            "app_secret": _pick("FEISHU_APP_SECRET"),
        },
    }
    return {p: cfg for p, cfg in raw.items() if any(cfg.values())}


def get_user_masked_creds(conn, user_id: int) -> dict[str, dict[str, Any]]:
    raw = get_user_raw_creds(conn, user_id)
    admin_id = _get_admin_user_id(conn)
    adm = get_user_raw_creds(conn, admin_id) if (admin_id is not None and admin_id != user_id) else {}
    sys_def = get_system_default_creds()
    out: dict[str, dict[str, Any]] = {}
    for p in PROVIDERS:
        if any(raw.get(p, {}).values()):
            eff = raw[p]
        elif any(adm.get(p, {}).values()):
            eff = adm[p]
        else:
            eff = sys_def.get(p, {})
        out[p] = mask_config(p, eff)
    return out


def get_user_cred_sources(conn, user_id: int) -> dict[str, str]:
    """返回各 provider 当前生效来源：'user'（本人覆盖）| 'admin'（继承 admin）| 'env'（服务端环境/配置）| 'empty'（均未配）。"""
    own = get_user_raw_creds(conn, user_id)
    admin_id = _get_admin_user_id(conn)
    adm = get_user_raw_creds(conn, admin_id) if (admin_id is not None and admin_id != user_id) else {}
    sys_def = get_system_default_creds()
    sources: dict[str, str] = {}
    for p in PROVIDERS:
        if any(own.get(p, {}).values()):
            sources[p] = "user"
        elif any(adm.get(p, {}).values()):
            sources[p] = "admin"
        elif any(sys_def.get(p, {}).values()):
            sources[p] = "env"
        else:
            sources[p] = "empty"
    return sources


def upsert_user_cred(conn, user_id: int, provider: str, payload: dict[str, Any]) -> dict[str, Any]:
    if provider not in PROVIDERS:
        raise ValueError(f"不支持的 provider: {provider}")
    ensure_table(conn)
    existing = get_user_raw_creds(conn, user_id).get(provider, {})
    sys_def = get_system_default_creds().get(provider, {})
    merged: dict[str, str] = {}
    for k in PROVIDER_FIELDS[provider]:
        if k in payload:
            val = str(payload.get(k) or "").strip()
            # 若前端回传脱敏占位符且字段是密钥，保留 DB 原值或系统 env/yaml 原值，防止把 **** 存进库
            if k in SECRET_FIELDS and "****" in val:
                fallback_secret = existing.get(k) or sys_def.get(k) or ""
                if fallback_secret:
                    merged[k] = fallback_secret
                else:
                    merged[k] = val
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
