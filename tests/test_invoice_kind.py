from __future__ import annotations

from pathlib import Path
from engine.invoice import _from_name


def test_invoice_kind_pupiao():
    res = _from_name(Path("2026-12-03_普票_160元_成都某公司_12345678901234567890.jpg"))
    assert res["merchant"] == "成都某公司"
    assert "普票" not in res["item"]


def test_invoice_kind_zhuanpiao():
    res = _from_name(Path("2026-12-03_专票_500元_四川某科技公司_办公用品_12345678901234567890.pdf"))
    assert res["merchant"] == "四川某科技公司"
    assert "专票" not in res["item"]
    assert "办公用品" in res["item"]


def test_invoice_kind_dianzi_fapiao():
    res = _from_name(Path("2026-12-03_电子发票_88.5元_某超市_日用品_12345678901234567890.pdf"))
    assert res["merchant"] == "某超市"
    assert "电子发票" not in res["item"]
    assert "日用品" in res["item"]


def test_invoice_kind_dinge_8digits():
    res = _from_name(Path("2026-12-03_定额发票_50元_某停车场_12345678.jpg"))
    assert res["merchant"] == "某停车场"
    assert "定额发票" not in res["item"]


def test_invoice_item_contains_fapiao_not_stripped():
    res = _from_name(Path("2026-12-03_100元_某文具店_购买发票_12345678901234567890.jpg"))
    assert res["merchant"] == "某文具店"
    assert "购买发票" in res["item"]
