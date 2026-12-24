#!/usr/bin/env python3
"""决算表/报销单不生成、支出证明不入库（用户 2026-11-24 要求）。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
os.environ.setdefault("SOCIAL_WORK_ROOT", "/srv/social-work")
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")


def test_juesuan_and_baoxiao_not_generatable():
    """决算表与报销单必须人工按实际票据填，不进生成列表。"""
    from api.routes.misc import _NO_GENERATE
    assert "决算表" in _NO_GENERATE
    assert "报销单" in _NO_GENERATE
    # 支出证明单仍然可生成（只存档）
    assert "支出证明单" not in _NO_GENERATE


def test_templates_endpoint_marks_fillable():
    """端点返回 fillable 标记，前端据此过滤。"""
    from api.routes.misc import api_templates

    class FakeUser:
        id = 1
        role = "admin"

    class Req:
        client = type("C", (), {"host": "127.0.0.1"})

    items = api_templates(FakeUser())
    by_name = {t["name"]: t for t in items}
    if "决算表" in by_name:
        assert by_name["决算表"]["fillable"] is False
        assert by_name["决算表"]["reason"]
    if "报销单" in by_name:
        assert by_name["报销单"]["fillable"] is False
    # 其余模板默认可生成
    for name, t in by_name.items():
        if name not in ("决算表", "报销单"):
            assert t["fillable"] is True, f"{name} 应可生成"
