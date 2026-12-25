"""官网示例与能力描述必须和 v7 代码对得上。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LANDING = ROOT / "landing" / "index.html"


def _text() -> str:
    return LANDING.read_text(encoding="utf-8")


def test_from_docx_example_uses_v7_and_bearer_token():
    text = _text()
    start = text.index("/api/v7/projects/from-docx")
    block = text[start: text.index("/packs/post_pack")]
    assert "Authorization: Bearer" in block
    assert "X-Api-Key" not in block
    assert "editor / admin" in text


def test_post_pack_example_uses_v7_route_and_de_ai():
    text = _text()
    idx = text.index("/packs/post_pack")
    block = text[idx: idx + 500]
    assert "Authorization: Bearer" in block
    assert '"de_ai":true' in block


def test_landing_does_not_promise_absolute_data_isolation():
    text = _text()
    for bad in ("数据不出机构", "不把未脱敏内容发给第三方模型"):
        assert bad not in text, f"官网仍有绝对化承诺：{bad}"


def test_llm_endpoint_is_configurable():
    text = _text()
    assert "自建或本地模型" in text or "config/api.yaml" in text


def test_landing_has_no_real_names():
    import pytest
    from tests.test_docs_privacy import load_privacy_words

    forbidden = load_privacy_words()
    if not forbidden:
        pytest.skip("未配置 SOCIALWORK_PRIVACY_WORDS 或 .privacy-words.txt")
    for rel in ("landing/index.html", "landing/en/index.html"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        low = text.lower()
        for token in forbidden:
            assert token.lower() not in low, f"{rel} 包含真实名称/敏感标识：{token}"
