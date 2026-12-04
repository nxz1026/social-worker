"""官网示例与能力描述必须和代码对得上（第三轮审计 P2）。

审计发现官网 curl 示例复制后直接 403 / 400：
- /projects/from-docx 用 X-Api-Key，但该端点 require_admin 明确拒绝 API Key；
- /llm-fill 示例传 tasks 数组，实际要求单个 task + template。
这里把它们钉成契约，改端点时必须同步改官网。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LANDING = ROOT / "landing" / "index.html"


def _text() -> str:
    return LANDING.read_text(encoding="utf-8")


def test_from_docx_example_does_not_use_api_key():
    """from-docx 是管理员端点，示例里不能出现 X-Api-Key 调它的写法。"""
    text = _text()
    start = text.index("from-docx")
    block = text[start: text.index("llm-fill")]
    assert "Authorization: Bearer" in block
    assert 'X-Api-Key' not in block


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
    """隐私说明必须指向可配置的 llm 段，证明「可换本地模型」。"""
    assert "config/api.yaml" in _text()
