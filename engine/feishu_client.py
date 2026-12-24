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
        from api import user_creds as _uc
        adm_cfg = _uc.resolve_for_user(None, "feishu")
        if isinstance(adm_cfg, dict):
            app_id = app_id or str(adm_cfg.get("app_id") or "").strip()
            app_secret = app_secret or str(adm_cfg.get("app_secret") or "").strip()
    except Exception:
        pass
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


def _format_feishu_business_error(code: Any, msg: Any, fallback: str) -> str:
    """将常见飞书业务错误码转为可直接操作的中文排查提示。"""
    try:
        code_int = int(code)
    except (TypeError, ValueError):
        code_int = None
    msg_str = str(msg or "")
    if code_int == 99992361 or "open_id cross app" in msg_str.lower():
        return (
            "飞书应用与绑定账号不匹配（code=99992361, open_id cross app）："
            "当前「飞书应用凭据」的 App ID 与该用户绑定 open_id 所属的飞书机器人应用不一致，"
            "请将「个人中心 → 飞书应用凭据」改为与飞书机器人（sw-bridge）相同的 App ID 与 App Secret，"
            "或改绑当前应用下的 open_id。"
        )
    if code_int is not None:
        return f"飞书业务错误 code={code_int}: {msg_str}"
    return fallback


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
        try:
            err_json = json.loads(body)
        except Exception:
            err_json = None
        if isinstance(err_json, dict) and err_json.get("code") is not None:
            raise FeishuAPIError(
                _format_feishu_business_error(
                    err_json.get("code"),
                    err_json.get("msg"),
                    f"HTTP {exc.code} {url}: {body}",
                )
            ) from exc
        raise FeishuAPIError(f"HTTP {exc.code} {url}: {body}") from exc
    except Exception as exc:
        raise FeishuAPIError(f"请求飞书失败 {url}: {exc}") from exc
    try:
        parsed = json.loads(raw)
    except Exception as exc:
        raise FeishuAPIError(f"飞书返回非 JSON: {raw[:200]}") from exc
    if isinstance(parsed, dict) and parsed.get("code", 0) != 0:
        raise FeishuAPIError(
            _format_feishu_business_error(
                parsed.get("code"),
                parsed.get("msg"),
                f"飞书业务错误 code={parsed.get('code')}: {parsed.get('msg')}",
            )
        )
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


def _feishu_file_type(filename: str) -> str:
    ext = (os.path.splitext(filename or "")[1] or "").lower().lstrip(".")
    if ext in ("doc", "docx", "odt"):
        return "doc"
    if ext in ("xls", "xlsx", "csv", "ods"):
        return "xls"
    if ext in ("ppt", "pptx"):
        return "ppt"
    if ext == "pdf":
        return "pdf"
    if ext == "opus":
        return "opus"
    if ext == "mp4":
        return "mp4"
    return "stream"


def _encode_multipart(fields: dict[str, str], file_field: str, filename: str, file_bytes: bytes) -> tuple[bytes, str]:
    boundary = f"----swfeishu{uuid.uuid4().hex}"
    chunks: list[bytes] = []
    for k, v in fields.items():
        chunks.append(f"--{boundary}\r\n".encode("utf-8"))
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        chunks.append(f"{v}\r\n".encode("utf-8"))
    safe_name = (filename or "file").replace('"', "_").replace("\r", "").replace("\n", "")
    chunks.append(f"--{boundary}\r\n".encode("utf-8"))
    chunks.append(
        f'Content-Disposition: form-data; name="{file_field}"; filename="{safe_name}"\r\n'.encode("utf-8")
    )
    chunks.append(b"Content-Type: application/octet-stream\r\n\r\n")
    chunks.append(file_bytes)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def upload_im_file(
    file_bytes: bytes,
    filename: str,
    *,
    file_type: str = "",
    app_id: str = "",
    app_secret: str = "",
    timeout: float = 45.0,
) -> str:
    """上传文件到飞书 IM（im/v1/files），返回 file_key。"""
    if not file_bytes:
        raise FeishuAPIError("上传文件内容为空")
    tok = get_tenant_access_token(app_id, app_secret)
    ft = file_type.strip() or _feishu_file_type(filename)
    body, content_type = _encode_multipart(
        {"file_type": ft, "file_name": filename or "file"},
        "file",
        filename or "file",
        file_bytes,
    )
    url = f"{FEISHU_API_BASE}/im/v1/files"
    req = urllib.request.Request(
        url,
        data=body,
        headers={
            "Authorization": f"Bearer {tok}",
            "Content-Type": content_type,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", errors="replace")[:400]
        raise FeishuAPIError(f"上传飞书文件失败 HTTP {exc.code}: {err_body}") from exc
    except Exception as exc:
        raise FeishuAPIError(f"上传飞书文件异常: {exc}") from exc
    parsed = json.loads(raw) if raw else {}
    if isinstance(parsed, dict) and parsed.get("code", 0) != 0:
        raise FeishuAPIError(f"飞书文件上传错误 code={parsed.get('code')}: {parsed.get('msg')}")
    fkey = str(((parsed.get("data") or {}).get("file_key")) or "").strip()
    if not fkey:
        raise FeishuAPIError("飞书未返回 file_key")
    return fkey


def send_file(
    open_id: str,
    file_bytes: bytes,
    filename: str,
    *,
    app_id: str = "",
    app_secret: str = "",
) -> str:
    """上传并向指定 open_id 发送文件消息，返回 message_id。"""
    fkey = upload_im_file(file_bytes, filename, app_id=app_id, app_secret=app_secret)
    return send_message(
        open_id,
        "file",
        {"file_key": fkey},
        app_id=app_id,
        app_secret=app_secret,
    )


def build_review_card(
    *,
    project: str,
    activity: str,
    submitter: str,
    summary: str,
    link: str,
) -> dict[str, Any]:
    """构造督导审阅交互卡片（附直达工作台按钮）。"""
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "turquoise",
            "title": {"tag": "plain_text", "content": "活动材料待督导审阅"},
        },
        "elements": [
            {
                "tag": "div",
                "text": {
                    "tag": "lark_md",
                    "content": (
                        f"**项目**：{project}\n"
                        f"**活动**：{activity}\n"
                        f"**提交人**：{submitter or '社工'}\n"
                        f"**概况**：{summary or '已提交督导审阅，请核对材料与签字扫描件。'}"
                    ),
                },
            },
            {
                "tag": "action",
                "actions": [
                    {
                        "tag": "button",
                        "text": {"tag": "plain_text", "content": "打开工作台审阅"},
                        "type": "primary",
                        "url": link,
                    }
                ],
            },
        ],
    }
