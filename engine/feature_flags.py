"""独立功能模块开关：通过环境变量控制 PPT、去 AI 味与文生图模块启停。"""
from __future__ import annotations

import os

_FALSE_VALUES = {"0", "false", "no", "off"}


def _env_enabled(name: str) -> bool:
    raw = os.environ.get(name, "1")
    return str(raw).strip().lower() not in _FALSE_VALUES


def is_ppt_enabled() -> bool:
    """读取 SW_ENABLE_PPT，默认开启；0/false/no/off（大小写不敏感）视为关闭。"""
    return _env_enabled("SW_ENABLE_PPT")


def is_ai_tone_enabled() -> bool:
    """读取 SW_ENABLE_AI_TONE，默认开启；0/false/no/off（大小写不敏感）视为关闭。"""
    return _env_enabled("SW_ENABLE_AI_TONE")


def is_image_gen_enabled() -> bool:
    """读取 SW_ENABLE_IMAGE_GEN 且确认文生图地址/模型/密钥已通过配置或环境变量注入。"""
    if not _env_enabled("SW_ENABLE_IMAGE_GEN"):
        return False
    try:
        from engine.image_gen import is_configured
        return is_configured()
    except Exception:
        return False


def get_feature_flags() -> dict[str, bool]:
    return {
        "ppt_enabled": is_ppt_enabled(),
        "ai_tone_enabled": is_ai_tone_enabled(),
        "image_gen_enabled": is_image_gen_enabled(),
    }
