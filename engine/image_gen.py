"""OpenAI 兼容文生图客户端（零硬编码地址与密钥，全部经 config/api.yaml 或环境变量注入）。

配置优先级：
  1. 环境变量：IMAGE_GEN_BASE_URL / IMAGE_GEN_MODEL / IMAGE_GEN_API_KEY / IMAGE_GEN_SIZE / IMAGE_GEN_TIMEOUT
  2. config/api.yaml 中 image_gen 段（经 api.settings.SETTINGS.image_gen 读取）
  3. 当 api_key 为空且 base_url 与 LLM_BASE_URL / SETTINGS.llm.base_url 同源时，复用 LLM_API_KEY 环境变量
"""
from __future__ import annotations

import base64
import json
import logging
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from engine.url_guard import read_response_bounded, safe_urlopen, validate_outbound_url

log = logging.getLogger("social-work.image_gen")

VALID_SIZES = ("1024x1024", "1024x1536", "1536x1024")
MAX_IMAGE_BYTES = 20 * 1024 * 1024
MAX_JSON_BODY_BYTES = 32 * 1024 * 1024
MAX_ERROR_DETAIL_BYTES = 16 * 1024

STYLES: dict[str, str] = {
    "warm_community": "温暖治愈的现代社区插画风格，柔和暖色与鼠尾草绿点缀，人物神态自然亲切，光影柔和",
    "modern_poster": "简洁大方的社区宣传海报视觉底图，层次清晰，主视觉突出，四周与上部留有干净排版留白",
    "paper_cut": "温润精致的现代节庆剪纸与纸雕分层艺术风格，色彩喜庆协调但不刺眼，质感细腻",
    "watercolor": "清新明亮的淡彩水彩手绘风格，笔触轻盈通透，留白自然，富有社区生活气息",
}

SCENES: dict[str, str] = {
    "poster": "适合作为社区活动宣传海报背景图，预留标题文字排版空间",
    "cover": "适合作为公众号推文或项目汇报 PPT 封面主视觉，横向构图舒展大气",
    "illustration": "适合作为社区活动主题插画与简报配图，主体鲜明温暖",
}


class ImageGenError(RuntimeError):
    """文生图配置缺失、网关异常或结果校验失败。"""


def _settings_image_gen() -> dict[str, Any]:
    try:
        from api.settings import SETTINGS
        sec = getattr(SETTINGS, "image_gen", None)
        return dict(sec) if isinstance(sec, dict) else {}
    except Exception:
        return {}


def _settings_llm() -> dict[str, Any]:
    try:
        from api.settings import SETTINGS
        sec = getattr(SETTINGS, "llm", None)
        return dict(sec) if isinstance(sec, dict) else {}
    except Exception:
        return {}


def _origin_of(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(str(url or "").strip())
        scheme = parsed.scheme.lower()
        host = (parsed.hostname or "").strip().lower()
        if not scheme or not host:
            return ""
        port = parsed.port
        if port is None:
            port = 443 if scheme == "https" else (80 if scheme == "http" else 0)
        return f"{scheme}://{host}:{port}"
    except Exception:
        return ""


def get_image_gen_config() -> dict[str, Any]:
    """动态读取文生图配置（不硬编码任何地址或密钥）。"""
    cfg = _settings_image_gen()
    llm_cfg = _settings_llm()

    base_url = str(os.environ.get("IMAGE_GEN_BASE_URL") or cfg.get("base_url") or "").strip().rstrip("/")
    model_id = str(os.environ.get("IMAGE_GEN_MODEL") or cfg.get("model_id") or "").strip()
    api_key = str(os.environ.get("IMAGE_GEN_API_KEY") or cfg.get("api_key") or "").strip()

    if not api_key and base_url:
        llm_base = str(os.environ.get("LLM_BASE_URL") or llm_cfg.get("base_url") or "").strip()
        if llm_base and _origin_of(base_url) == _origin_of(llm_base):
            api_key = str(os.environ.get("LLM_API_KEY") or llm_cfg.get("api_key") or "").strip()

    raw_size = str(os.environ.get("IMAGE_GEN_SIZE") or cfg.get("default_size") or "1024x1024").strip()
    default_size = raw_size if raw_size in VALID_SIZES else "1024x1024"

    raw_timeout = os.environ.get("IMAGE_GEN_TIMEOUT") or cfg.get("timeout_seconds") or 90
    try:
        timeout_seconds = max(10, min(300, int(raw_timeout)))
    except (TypeError, ValueError):
        timeout_seconds = 90

    return {
        "base_url": base_url,
        "model_id": model_id,
        "api_key": api_key,
        "default_size": default_size,
        "timeout_seconds": timeout_seconds,
    }


def is_configured() -> bool:
    cfg = get_image_gen_config()
    return bool(cfg["base_url"] and cfg["model_id"] and cfg["api_key"])


def build_activity_image_prompt(
    unit: dict[str, Any],
    facts: dict[str, Any] | None = None,
    proj: dict[str, Any] | None = None,
    *,
    scene: str = "poster",
    style: str = "warm_community",
    extra_prompt: str = "",
) -> str:
    """根据服务单元事实组装社工活动视觉提示词。"""
    f = facts or {}
    p = proj or {}
    title = str(unit.get("title") or "社区服务活动").strip()
    proj_name = str(p.get("short_name") or p.get("name") or "").strip()
    audience = str(f.get("target_audience") or "社区居民").strip()
    location = str(f.get("location") or "").strip()
    style_desc = STYLES.get(style, STYLES["warm_community"])
    scene_desc = SCENES.get(scene, SCENES["poster"])

    parts = [
        f"主题：「{title}」",
        f"参与对象：{audience}",
    ]
    if proj_name:
        parts.append(f"社区背景：{proj_name}")
    if location:
        parts.append(f"场景参考：{location}")
    parts.append(f"用途与构图：{scene_desc}")
    parts.append(f"画面风格：{style_desc}")
    if str(extra_prompt or "").strip():
        parts.append(f"补充细节：{str(extra_prompt).strip()}")
    parts.append("要求：画面干净温暖、质感真实自然，不要出现任何乱码文字、水印或多余小字。")
    return "；".join(parts)


def detect_image_format(raw: bytes) -> tuple[str, str]:
    """校验常见位图魔数并返回 (mime_type, ext)。"""
    if len(raw) >= 8 and raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png", ".png"
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg", ".jpg"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp", ".webp"
    raise ImageGenError("文生图返回的数据不是有效的 PNG/JPEG/WebP 图片")


def _download_image(url: str, gateway_base_url: str, timeout: int) -> bytes:
    img_origin = _origin_of(url)
    gw_origin = _origin_of(gateway_base_url)
    same_origin = bool(img_origin and gw_origin and img_origin == gw_origin)
    try:
        validate_outbound_url(url, allow_local=same_origin)
    except Exception as exc:
        raise ImageGenError(f"图片下载链接未通过安全校验：{exc}") from exc

    req = urllib.request.Request(url, headers={"User-Agent": "social-worker-image-gen/1.0"})
    try:
        with safe_urlopen(req, timeout=timeout, allow_local=same_origin) as resp:
            chunks: list[bytes] = []
            total = 0
            while True:
                buf = resp.read(65536)
                if not buf:
                    break
                total += len(buf)
                if total > MAX_IMAGE_BYTES:
                    raise ImageGenError("生成的图片体积超过 20 MB 上限")
                chunks.append(buf)
            return b"".join(chunks)
    except ImageGenError:
        raise
    except Exception as exc:
        raise ImageGenError(f"下载生成图片失败：{exc}") from exc


def generate_image(
    prompt: str,
    *,
    model: str = "",
    size: str = "",
    timeout: int | None = None,
) -> dict[str, Any]:
    """调用 OpenAI 兼容 /images/generations 接口并返回校验后的图片字节与元数据。"""
    clean_prompt = str(prompt or "").strip()
    if not clean_prompt:
        raise ImageGenError("提示词不能为空")

    cfg = get_image_gen_config()
    if not (cfg["base_url"] and cfg["model_id"] and cfg["api_key"]):
        raise ImageGenError("文生图服务未配置（请设置 IMAGE_GEN_BASE_URL / IMAGE_GEN_MODEL / IMAGE_GEN_API_KEY）")

    use_model = str(model or "").strip() or cfg["model_id"]
    use_size = str(size or "").strip() or cfg["default_size"]
    if use_size not in VALID_SIZES:
        raise ImageGenError(f"不支持的图片尺寸：{use_size}（可选：{', '.join(VALID_SIZES)}）")
    if timeout is not None:
        try:
            use_timeout = max(10, min(300, int(timeout)))
        except (TypeError, ValueError) as exc:
            raise ImageGenError(f"非法的超时时间：{timeout!r}") from exc
    else:
        use_timeout = cfg["timeout_seconds"]

    endpoint = f"{cfg['base_url']}/images/generations"
    payload = json.dumps({
        "model": use_model,
        "prompt": clean_prompt,
        "n": 1,
        "size": use_size,
    }).encode("utf-8")

    req = urllib.request.Request(
        endpoint,
        data=payload,
        headers={
            "Authorization": f"Bearer {cfg['api_key']}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with safe_urlopen(req, timeout=use_timeout, allow_local=True) as resp:
            raw_json = read_response_bounded(resp, max_bytes=MAX_JSON_BODY_BYTES)
            body = json.loads(raw_json.decode("utf-8", errors="replace"))
    except urllib.error.HTTPError as exc:
        detail = exc.read(MAX_ERROR_DETAIL_BYTES).decode("utf-8", errors="replace")[:300]
        raise ImageGenError(f"文生图网关返回 HTTP {exc.code}：{detail}") from exc
    except Exception as exc:
        raise ImageGenError(f"调用文生图网关失败：{exc}") from exc

    items = body.get("data") if isinstance(body, dict) else None
    if not isinstance(items, list) or not items or not isinstance(items[0], dict):
        raise ImageGenError("文生图网关返回缺少 data[0]")

    first = items[0]
    revised_prompt = str(first.get("revised_prompt") or "").strip()
    raw: bytes
    if first.get("b64_json"):
        b64_str = str(first["b64_json"]).strip()
        if len(b64_str) > MAX_IMAGE_BYTES * 2:
            raise ImageGenError("生成的图片体积超过 20 MB 上限")
        try:
            raw = base64.b64decode(b64_str, validate=True)
        except Exception as exc:
            raise ImageGenError(f"解析 b64_json 图片失败：{exc}") from exc
    elif first.get("url"):
        raw = _download_image(str(first["url"]), cfg["base_url"], use_timeout)
    else:
        raise ImageGenError("文生图响应既无 b64_json 也无 url")

    if len(raw) > MAX_IMAGE_BYTES:
        raise ImageGenError("生成的图片体积超过 20 MB 上限")
    mime_type, ext = detect_image_format(raw)
    return {
        "bytes": raw,
        "mime_type": mime_type,
        "ext": ext,
        "model": use_model,
        "size": use_size,
        "revised_prompt": revised_prompt,
    }
