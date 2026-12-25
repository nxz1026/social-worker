"""docs/ 与 README 严禁出现真实人名、社区、地名、机构名与编号前缀。

词表从环境变量 SOCIALWORK_PRIVACY_WORDS（逗号分隔）或仓库根 .privacy-words.txt 读取，
避免仓库内明文保存真实名称；未配置时跳过。
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load_privacy_words() -> list[str]:
    raw = os.environ.get("SOCIALWORK_PRIVACY_WORDS", "").strip()
    if raw:
        return [w.strip() for w in raw.split(",") if w.strip()]
    f = ROOT / ".privacy-words.txt"
    if f.is_file():
        return [ln.strip() for ln in f.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
    return []


def _doc_files() -> list[Path]:
    files = list((ROOT / "docs").rglob("*.md"))
    files.append(ROOT / "README.md")
    return files


def test_docs_have_no_real_names():
    """所有 md 文档与 README 不得携带真实名称或可定位项目编号。"""
    forbidden = load_privacy_words()
    if not forbidden:
        pytest.skip("未配置 SOCIALWORK_PRIVACY_WORDS 或 .privacy-words.txt")
    for p in _doc_files():
        text = p.read_text(encoding="utf-8")
        low = text.lower()
        for token in forbidden:
            assert token.lower() not in low, f"{p} 包含真实名称/敏感标识：{token}"
