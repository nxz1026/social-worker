"""官网示例与能力描述必须和代码对得上（第三轮审计 P2）。

审计发现官网 curl 示例复制后直接 403 / 400：
- /projects/from-docx 示例当初用了错误的头；
- /llm-fill 示例传 tasks 数组，实际要求单个 task + template。
这里把它们钉成契约，改端点时必须同步改官网。

2026-12-09：from-docx 从 admin 专属放开给 editor/admin（Web 会话与
API Key 都认），示例仍统一用 `Authorization: Bearer`（登录令牌与 API Key
同一位置），保证复制即通。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LANDING = ROOT / "landing" / "index.html"


def _text() -> str:
    return LANDING.read_text(encoding="utf-8")


def test_from_docx_example_uses_bearer_token():
    """from-docx 示例统一用 Authorization: Bearer（会话令牌或 API Key）。"""
    text = _text()
    start = text.index("from-docx")
    block = text[start: text.index("llm-fill")]
    assert "Authorization: Bearer" in block
    assert 'X-Api-Key' not in block
    assert "editor / admin" in text


def test_llm_fill_example_uses_single_task_and_template():
    text = _text()
    idx = text.index("llm-fill")
    block = text[idx: idx + 600]
    assert '"task":"' in block
    assert '"template":' in block
    assert '"tasks"' not in block


def test_landing_does_not_promise_absolute_data_isolation():
    """有外部 LLM 出口时不能承诺「数据不出机构」「不发给第三方模型」。"""
    text = _text()
    for bad in ("数据不出机构", "不把未脱敏内容发给第三方模型"):
        assert bad not in text, f"官网仍有绝对化承诺：{bad}"


def test_llm_endpoint_is_configurable():
    """隐私说明必须明确指出可切换为自建或本地模型（无需暴露内部配置文件名）。"""
    text = _text()
    assert "自建或本地模型" in text or "config/api.yaml" in text


def test_landing_has_no_real_names():
    """公开宣传主页严禁出现真实机构名、社区/地名、项目编号或人名。"""
    forbidden = (
        "益嘉仁", "花都", "惠民", "分水", "惠和", "昱辰",
        "七彩花都", "朝阳时代", "尚西花郡", "温江", "成都", "民乐北巷",
        "亲邻惠里", "陈妍洁", "赖敏", "刘佳", "聂聃", "张阿姨",
        "huimin", "huadu", "yijiaren", "fenshui", "yuchen",
        "%E6%83%A0%E6%B0%91", "%E8%8A%B1%E9%83%BD", "%E7%9B%8A%E5%98%89%E4%BB%81",
        "CDYJR", "CDYC",
    )
    for rel in ("landing/index.html", "landing/en/index.html"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        low = text.lower()
        for token in forbidden:
            assert token.lower() not in low, f"{rel} 包含真实名称/敏感标识：{token}"
