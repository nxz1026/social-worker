"""docs/ 与 README 严禁出现真实人名、社区、地名、机构名与编号前缀。

与 test_landing_contract.test_landing_has_no_real_names 同一套红线，但覆盖
全部仓库文档（API 说明会被 `api/app.py` 原文吐出到公开端点，必须同等保护）。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

FORBIDDEN = (
    "益嘉仁", "花都", "惠民", "分水", "惠和", "昱辰",
    "七彩花都", "朝阳时代", "尚西花郡", "温江", "成都", "民乐北巷",
    "亲邻惠里", "陈妍洁", "赖敏", "刘佳", "聂聃", "张阿姨",
    "huimin", "huadu", "yijiaren", "fenshui", "yuchen",
    "%E6%83%A0%E6%B0%91", "%E8%8A%B1%E9%83%BD", "%E7%9B%8A%E5%98%89%E4%BB%81",
    "CDYJR", "CDYC",
)


def _doc_files() -> list[Path]:
    files = list((ROOT / "docs").rglob("*.md"))
    files.append(ROOT / "README.md")
    return files


def test_docs_have_no_real_names():
    """所有 md 文档与 README 不得携带真实名称或可定位项目编号。"""
    for p in _doc_files():
        text = p.read_text(encoding="utf-8")
        low = text.lower()
        for token in FORBIDDEN:
            assert token.lower() not in low, f"{p} 包含真实名称/敏感标识：{token}"
