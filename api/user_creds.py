"""机构级统一 AI 接口配置（Wave 1：由原每人 5-Provider 凭据收敛为单一机构 LLM 配置）。

加密存储在 PostgreSQL `user_credentials` 表（按首个启用的 admin 账号 + provider='llm' 归口，
零额外建表迁移）；未配置时自动回退服务端环境变量 / `config/api.yaml` 默认值。
"""
from __future__ import annotations

import json
import logging
import os
from typing import Any

from . import keysafe as _keysafe
from . import state as _state

log = logging.getLogger("social-work.user_creds")

PROVIDERS = ("llm",)
LLM_FIELDS = ("base_url", "api_key", "model_id")
SECRET_FIELDS = {"api_key"}


def mask_secret(val: str) -> str:
    s = str(val or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "****"
    return f"{s[:3]}****{s[-4:]}"


def mask_config(cfg: dict[str, Any] | None) -> dict[str, Any]:
    data = cfg or {}
    out: dict[str, Any] = {}
    for k in LLM_FIELDS:
        v = str(data.get(k) or "").strip()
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
        log.warning("解密机构 LLM 配置失败: %s", exc)
        return {}


def _get_admin_user_id(conn) -> int | None:
    with conn.cursor() as cur:
        cur.execute(
            "SELECT id FROM users WHERE role = 'admin' AND enabled = TRUE ORDER BY id ASC LIMIT 1"
        )
        row = cur.fetchone()
    return int(row[0]) if row else None


def _get_raw_agency_llm(conn) -> dict[str, str]:
    admin_id = _get_admin_user_id(conn)
    if admin_id is None:
        return {}
    with conn.cursor() as cur:
        cur.execute(
            "SELECT config_enc FROM user_credentials WHERE user_id = %s AND provider = 'llm'",
            (admin_id,),
        )
        row = cur.fetchone()
    if not row or not row[0]:
        return {}
    return _decrypt_row(row[0])


def _get_system_env_llm() -> dict[str, str]:
    return {
        "base_url": str(os.environ.get("LLM_BASE_URL") or "").strip(),
        "api_key": str(os.environ.get("LLM_API_KEY") or "").strip(),
        "model_id": str(os.environ.get("LLM_MODEL") or "").strip(),
    }


def get_agency_llm_status(conn) -> dict[str, Any]:
    """返回脱敏后的机构级 LLM 配置与生效来源（agency | env | none）。"""
    own = _get_raw_agency_llm(conn)
    if any(own.values()):
        return {"source": "agency", "llm": mask_config(own)}
    sys_cfg = _get_system_env_llm()
    if any(sys_cfg.values()):
        return {"source": "env", "llm": mask_config(sys_cfg)}
    return {"source": "none", "llm": mask_config({})}


def upsert_agency_llm(conn, payload: dict[str, Any]) -> dict[str, Any]:
    """更新机构级 LLM 配置（含 SSRF 校验与脱敏占位符防泄漏保护）。"""
    if not isinstance(payload, dict):
        raise ValueError("配置必须是 JSON 对象")
    admin_id = _get_admin_user_id(conn)
    if admin_id is None:
        raise ValueError("未找到可用的管理员账号承载机构配置")

    existing = _get_raw_agency_llm(conn)
    old_base_url = (existing.get("base_url") or "").strip()
    new_base_url = str(payload.get("base_url") if "base_url" in payload else old_base_url).strip()
    base_url_changed = bool(
        "base_url" in payload and new_base_url and new_base_url != old_base_url
    )
    if "base_url" in payload and new_base_url:
        from engine.url_guard import validate_outbound_url
        validate_outbound_url(new_base_url, allow_local=False)

    merged: dict[str, str] = {}
    for k in LLM_FIELDS:
        if k in payload:
            val = str(payload.get(k) or "").strip()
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
        delete_agency_llm(conn)
        return mask_config({})

    enc = _keysafe.encrypt(json.dumps(merged, ensure_ascii=False), _state.ROOT)
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO user_credentials (user_id, provider, config_enc, updated_at)
            VALUES (%s, 'llm', %s, NOW())
            ON CONFLICT (user_id, provider)
            DO UPDATE SET config_enc = EXCLUDED.config_enc, updated_at = NOW()
            """,
            (admin_id, enc),
        )
    conn.commit()
    return mask_config(merged)


def delete_agency_llm(conn) -> None:
    admin_id = _get_admin_user_id(conn)
    if admin_id is None:
        return
    with conn.cursor() as cur:
        cur.execute(
            "DELETE FROM user_credentials WHERE user_id = %s AND provider = 'llm'",
            (admin_id,),
        )
    conn.commit()


def resolve_agency_llm(conn=None) -> dict[str, str]:
    """解析机构级 LLM 配置（优先数据库覆盖，未配置则返回空字典回退环境变量/默认）。"""
    if conn is not None:
        try:
            own = _get_raw_agency_llm(conn)
            return own if any(own.values()) else {}
        except Exception as exc:
            log.warning("读取机构 LLM 配置失败，回退全局配置: %s", exc)
            return {}
    try:
        from . import db as _db
        from .state import PG_DSN
        with _db.get_conn(PG_DSN) as own_conn:
            own = _get_raw_agency_llm(own_conn)
            return own if any(own.values()) else {}
    except Exception as exc:
        log.warning("读取机构 LLM 配置失败，回退全局配置: %s", exc)
        return {}
