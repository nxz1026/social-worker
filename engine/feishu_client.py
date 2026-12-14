"""飞书开放平台 Open API 轻量客户端（纯标准库 urllib，零额外依赖）。

能力覆盖 Stage 2 飞书现场轻入口：
- tenant_access_token 线程安全缓存与自动续期；
- 下载消息附件（图片 / 语音 opus）；
- 飞书自带语音识别 API（speech_to_text/v1/speech/file_recognize）；
- 发送私信 / 互动卡片与原地更新卡片（PATCH im/v1/messages/{message_id}）。
"""
from __future__ import annotations

import base64
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any

log = logging.getLogger("socialwork.feishu_client")

FEISHU_API_BASE = os.environ.get("FEISHU_API_BASE", "https://open.feishu.cn/open-apis").rstrip("/")

_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE: dict[tuple[str, str], tuple[str, float]] = {}


class FeishuAPIError(RuntimeError):
    """飞书 Open API 调用失败。"""


def resolve_app_credentials() -> tuple[str, str]:
    """解析飞书自建应用凭据：环境变量 > 管理员 Web 凭据 > config/api.yaml。"""
    app_id = (os.environ.get("FEISHU_APP_ID") or "").strip()
    app_secret = (os.environ.get("FEISHU_APP_SECRET") or "").strip()
    if app_id and app_secret:
        return app_id, app_secret

    try:
        from engine.llm_client import _api_config
        cfg = _api_config().get("feishu")
        if isinstance(cfg, dict):
            app_id = app_id or str(cfg.get("app_id") or "").strip()
            app_secret = app_secret or str(cfg.get("app_secret") or "").strip()
    except Exception:
        pass
    return app_id, app_secret


def _http_json(
    method: str,
    url: str,
    *,
    payload: dict[str, Any] | None = None,
    token: str = "",
    timeout: float = 30.0,
) -> dict[str, Any]:
    headers = {"Content-Type": "application/json; charset=utf-8"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:400]
        raise FeishuAPIError(f"HTTP {exc.code} {url}: {body}") from exc
    except Exception as exc:
        raise FeishuAPIError(f"请求飞书失败 {url}: {exc}") from exc
    try:
        parsed = json.loads(raw)
    except Exception as exc:
        raise FeishuAPIError(f"飞书返回非 JSON: {raw[:200]}") from exc
    if isinstance(parsed, dict) and parsed.get("code", 0) != 0:
        raise FeishuAPIError(f"飞书业务错误 code={parsed.get('code')}: {parsed.get('msg')}")
    return parsed if isinstance(parsed, dict) else {}


def get_tenant_access_token(app_id: str = "", app_secret: str = "") -> str:
    """获取并缓存 tenant_access_token（提前 120 秒刷新）。"""
    aid, asec = (app_id.strip(), app_secret.strip()) if (app_id and app_secret) else resolve_app_credentials()
    if not aid or not asec:
        raise FeishuAPIError("未配置飞书 app_id / app_secret")
    key = (aid, asec)
    now = time.time()
    with _TOKEN_LOCK:
        cached = _TOKEN_CACHE.get(key)
        if cached and cached[1] > now + 120:
            return cached[0]

    res = _http_json(
        "POST",
        f"{FEISHU_API_BASE}/auth/v3/tenant_access_token/internal",
        payload={"app_id": aid, "app_secret": asec},
        timeout=15.0,
    )
    tok = str(res.get("tenant_access_token") or "")
    expire = int(res.get("expire") or 7200)
    if not tok:
        raise FeishuAPIError("飞书未返回 tenant_access_token")
    with _TOKEN_LOCK:
        _TOKEN_CACHE[key] = (tok, time.time() + expire)
    return tok


def download_message_resource(
    message_id: str,
    file_key: str,
    resource_type: str = "image",
    *,
    app_id: str = "",
    app_secret: str = "",
    timeout: float = 45.0,
) -> bytes:
    """下载消息中的图片（type=image）或语音/文件（type=file）。"""
    tok = get_tenant_access_token(app_id, app_secret)
    qs = urllib.parse.urlencode({"type": resource_type})
    url = f"{FEISHU_API_BASE}/im/v1/messages/{urllib.parse.quote(message_id)}/resources/{urllib.parse.quote(file_key)}?{qs}"
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {tok}"}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise FeishuAPIError(f"下载飞书资源失败 HTTP {exc.code}: {body}") from exc
    except Exception as exc:
        raise FeishuAPIError(f"下载飞书资源异常: {exc}") from exc


def speech_to_text(
    audio_bytes: bytes,
    *,
    audio_format: str = "opus",
    engine_type: str = "16k_auto",
    file_id: str = "",
    app_id: str = "",
    app_secret: str = "",
    timeout: float = 45.0,
) -> str:
    """调用飞书开放平台语音识别（file_recognize），将现场语音转为中文文本。"""
    if not audio_bytes:
        return ""
    tok = get_tenant_access_token(app_id, app_secret)
    fid = (file_id or uuid.uuid4().hex[:16])[:16]
    payload = {
        "speech": {"speech": base64.b64encode(audio_bytes).decode("ascii")},
        "config": {
            "file_id": fid,
            "format": audio_format,
            "engine_type": engine_type,
        },
    }
    res = _http_json(
        "POST",
        f"{FEISHU_API_BASE}/speech_to_text/v1/speech/file_recognize",
        payload=payload,
        token=tok,
        timeout=timeout,
    )
    text = str((res.get("data") or {}).get("recognition_text") or "").strip()
    return text


def send_message(
    open_id: str,
    msg_type: str,
    content: dict[str, Any],
    *,
    app_id: str = "",
    app_secret: str = "",
) -> str:
    """向指定 open_id 发送消息（text / interactive），返回 message_id。"""
    tok = get_tenant_access_token(app_id, app_secret)
    res = _http_json(
        "POST",
        f"{FEISHU_API_BASE}/im/v1/messages?receive_id_type=open_id",
        payload={
            "receive_id": open_id,
            "msg_type": msg_type,
            "content": json.dumps(content, ensure_ascii=False),
        },
        token=tok,
    )
    return str((res.get("data") or {}).get("message_id") or "")


def send_card(open_id: str, card: dict[str, Any], *, app_id: str = "", app_secret: str = "") -> str:
    return send_message(open_id, "interactive", card, app_id=app_id, app_secret=app_secret)


def patch_card(message_id: str, card: dict[str, Any], *, app_id: str = "", app_secret: str = "") -> bool:
    """原地更新既有互动卡片（避免连发照片时聊天刷屏）。"""
    if not message_id:
        return False
    tok = get_tenant_access_token(app_id, app_secret)
    _http_json(
        "PATCH",
        f"{FEISHU_API_BASE}/im/v1/messages/{urllib.parse.quote(message_id)}",
        payload={"content": json.dumps(card, ensure_ascii=False)},
        token=tok,
    )
    return True
