"""用户级外部凭据管理（LLM / IMA / 飞书）：加密存储、脱敏展示、按用户解析（默认回退 admin）。"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any

from . import keysafe as _keysafe
from . import state as _state

log = logging.getLogger("social-work.user_creds")

_IMA_CRED_DIR = Path.home() / ".config" / "ima"
_KB_VECTOR_ENV_PATH = Path.home() / "kb-vector" / ".env"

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


def _as_bool(val: Any, default: bool = False) -> bool:
    if isinstance(val, bool):
        return val
    s = str(val or "").strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def _parse_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        s = line.strip()
        if not s or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        key = k.strip()
        val = v.strip().strip('"').strip("'")
        if key:
            out[key] = val
    return out


def _read_ima_file_creds(cred_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for name in ("client_id", "api_key"):
        try:
            for line in (cred_dir / name).read_text(encoding="utf-8").splitlines():
                s = line.strip()
                if s:
                    out[name] = s
                    break
        except OSError:
            continue
    return out


def _load_api_yaml() -> dict[str, Any]:
    try:
        from engine.llm_client import _api_config
        data = _api_config()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _str_section(data: dict[str, Any], name: str) -> dict[str, str]:
    sec = data.get(name)
    if not isinstance(sec, dict):
        return {}
    return {str(k): str(v).strip() for k, v in sec.items() if v is not None}


def get_system_default_creds() -> dict[str, dict[str, str]]:
    """读取服务端环境变量、config/api.yaml、kb-vector/.env、ROOT/.env 及 IMA 本地凭据文件。"""
    env = os.environ
    api_yaml = _load_api_yaml()
    llm_cfg = _str_section(api_yaml, "llm")
    if not any(llm_cfg.values()):
        try:
            from . import settings as _settings
            s = _settings.load()
            if isinstance(s.llm, dict):
                llm_cfg = {k: str(v or "").strip() for k, v in s.llm.items()}
        except Exception:
            pass

    dec_yaml = _str_section(api_yaml, "decision_llm")
    emb_yaml = _str_section(api_yaml, "embedding")
    ima_yaml = _str_section(api_yaml, "ima")
    feishu_yaml = _str_section(api_yaml, "feishu")

    def _pick(*keys: str, fallback: str = "") -> str:
        for k in keys:
            v = (env.get(k) or "").strip()
            if v:
                return v
        return str(fallback or "").strip()

    raw: dict[str, dict[str, str]] = {
        "llm": {
            "base_url": _pick("LLM_BASE_URL", "LLM_ENDPOINT", fallback=llm_cfg.get("base_url", "")),
            "api_key": _pick("LLM_API_KEY", fallback=llm_cfg.get("api_key", "")),
            "model_id": _pick("LLM_MODEL_ID", "LLM_MODEL", fallback=llm_cfg.get("model_id", "")),
        },
    }

    # decision_llm: env > api.yaml（忽略样例中 enabled=false 且无 api_key 的占位段）
    dec_env_keys = (
        "DECISION_LLM_ENABLED",
        "DECISION_LLM_PROTOCOL",
        "DECISION_LLM_BASE_URL",
        "DECISION_LLM_ENDPOINT",
        "DECISION_LLM_API_KEY",
        "DECISION_LLM_MODEL_ID",
        "DECISION_LLM_MODEL",
    )
    has_dec_env = any((env.get(k) or "").strip() for k in dec_env_keys)
    dec_enabled_raw = _pick("DECISION_LLM_ENABLED", fallback=dec_yaml.get("enabled", ""))
    dec_enabled = _as_bool(dec_enabled_raw, default=False)
    dec_api_key = _pick("DECISION_LLM_API_KEY", fallback=dec_yaml.get("api_key", ""))
    if has_dec_env or dec_enabled or dec_api_key:
        raw["decision_llm"] = {
            "enabled": "true" if dec_enabled else "false",
            "protocol": _pick("DECISION_LLM_PROTOCOL", fallback=dec_yaml.get("protocol", "")) or "systemone",
            "base_url": _pick("DECISION_LLM_BASE_URL", "DECISION_LLM_ENDPOINT", fallback=dec_yaml.get("base_url", "")),
            "api_key": dec_api_key,
            "model_id": _pick("DECISION_LLM_MODEL_ID", "DECISION_LLM_MODEL", fallback=dec_yaml.get("model_id", "")),
        }

    # embedding: env > api.yaml > kb-vector/.env > {ROOT}/.env
    emb_backend = _pick("EMBEDDING_BACKEND", "KB_BACKEND")
    emb_base_url = _pick("EMBEDDING_BASE_URL", "EMBEDDING_ENDPOINT")
    emb_api_key = _pick("EMBEDDING_API_KEY")
    emb_model_id = _pick("EMBEDDING_MODEL", "EMBEDDING_MODEL_ID")
    emb_dimensions = _pick("EMBEDDING_DIMENSIONS")

    yaml_emb_backend = emb_yaml.get("backend", "")
    yaml_emb_active = bool(
        emb_yaml.get("base_url")
        or emb_yaml.get("model_id")
        or emb_yaml.get("api_key")
        or (yaml_emb_backend and yaml_emb_backend.lower() != "auto")
    )
    if yaml_emb_active:
        emb_backend = emb_backend or yaml_emb_backend
        emb_base_url = emb_base_url or emb_yaml.get("base_url", "")
        emb_api_key = emb_api_key or emb_yaml.get("api_key", "")
        emb_model_id = emb_model_id or emb_yaml.get("model_id", "")
        emb_dimensions = emb_dimensions or emb_yaml.get("dimensions", "")

    kb_env_override = (env.get("KB_VECTOR_ENV_FILE") or "").strip()
    kb_env_path = Path(kb_env_override).expanduser() if kb_env_override else _KB_VECTOR_ENV_PATH
    kb_env = _parse_env_file(kb_env_path)
    if any((kb_env.get(k) or "").strip() for k in ("KB_EMBED_BASE_URL", "KB_EMBED_MODEL", "KB_EMBED_API_KEY")):
        emb_backend = emb_backend or "cognee"
        emb_base_url = emb_base_url or kb_env.get("KB_EMBED_BASE_URL", "")
        emb_api_key = emb_api_key or kb_env.get("KB_EMBED_API_KEY", "")
        emb_model_id = emb_model_id or kb_env.get("KB_EMBED_MODEL", "")
        emb_dimensions = emb_dimensions or kb_env.get("KB_EMBED_DIMENSIONS", "") or "1024"

    root_env = _parse_env_file(Path(_state.ROOT) / ".env")
    if any((root_env.get(k) or "").strip() for k in ("EMBEDDING_MODEL", "EMBEDDING_BASE_URL", "EMBEDDING_API_KEY")):
        emb_base_url = emb_base_url or root_env.get("EMBEDDING_BASE_URL", "")
        emb_api_key = emb_api_key or root_env.get("EMBEDDING_API_KEY", "")
        emb_model_id = emb_model_id or root_env.get("EMBEDDING_MODEL", "")
        emb_dimensions = emb_dimensions or root_env.get("EMBEDDING_DIMENSIONS", "")
    if (root_env.get("EMBEDDING_PROVIDER") or "").strip() and not emb_base_url:
        emb_backend = emb_backend or "cognee"

    raw["embedding"] = {
        "backend": emb_backend,
        "base_url": emb_base_url,
        "api_key": emb_api_key,
        "model_id": emb_model_id,
        "dimensions": emb_dimensions,
    }

    # ima: env > api.yaml > ~/.config/ima/{client_id,api_key}
    ima_files = _read_ima_file_creds(_IMA_CRED_DIR)
    raw["ima"] = {
        "client_id": _pick("IMA_CLIENT_ID", fallback=ima_yaml.get("client_id", "") or ima_files.get("client_id", "")),
        "api_key": _pick("IMA_API_KEY", fallback=ima_yaml.get("api_key", "") or ima_files.get("api_key", "")),
    }

    # feishu: env > api.yaml（仅直连 OpenAPI 凭据；lark-cli 密钥链由定时镜像与机器人独立管理）
    raw["feishu"] = {
        "app_id": _pick("FEISHU_APP_ID", fallback=feishu_yaml.get("app_id", "")),
        "app_secret": _pick("FEISHU_APP_SECRET", fallback=feishu_yaml.get("app_secret", "")),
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
    merged: dict[str, str] = {}
    new_base_url = str(payload.get("base_url") or "").strip() if "base_url" in payload else str(existing.get("base_url") or "").strip()
    old_base_url = str(existing.get("base_url") or "").strip()
    base_url_changed = "base_url" in payload and bool(old_base_url) and new_base_url != old_base_url

    if "base_url" in payload and new_base_url:
        from engine.url_guard import validate_outbound_url
        validate_outbound_url(new_base_url, allow_local=False)

    for k in PROVIDER_FIELDS[provider]:
        if k in payload:
            val = str(payload.get(k) or "").strip()
            # 脱敏占位符 **** 仅允许回填本人已有密钥（严禁回填服务端 sys_def/admin 密钥）
            if k in SECRET_FIELDS and "****" in val:
                if base_url_changed:
                    raise ValueError("修改 base_url 时必须重新填写密钥，不能复用脱敏占位符")
                own_secret = existing.get(k) or ""
                if not own_secret:
                    raise ValueError(f"请填写真实的 {k}，不能提交脱敏占位符")
                merged[k] = own_secret
            else:
                merged[k] = val
        elif k in existing:
            if k in SECRET_FIELDS and base_url_changed:
                merged[k] = ""
            else:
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
    """便捷解析入口：请求内已有连接就复用，后台任务没有连接才借用连接池短连接。"""
    if conn is not None:
        return resolve_provider_config(conn, user_id, provider)
    try:
        from . import db as _db
        from .state import PG_DSN
        with _db.get_conn(PG_DSN) as own:
            return resolve_provider_config(own, user_id, provider)
    except Exception as exc:  # 凭据是可选增强：连不上库就回退环境变量/配置
        log.warning("读取用户凭据失败，回退全局配置: %s", exc)
        return {}
