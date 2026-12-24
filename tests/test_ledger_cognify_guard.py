#!/usr/bin/env python3
"""照片台账的建图受 ``cognify_enabled`` 控制（2026-12-07）。

背景：``index_photo_ledger`` 原来只看 ``wait``，不看配置，照片一有变化就
cognify；在「只做向量入库、不建图」的环境里这会在后台偷偷跑 GLiNER 抽取。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"


def _load():
    spec = importlib.util.spec_from_file_location(
        "sw_index_cognee_guard", REPO / "engine" / "cognee_sync.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["sw_index_cognee_guard"] = mod
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def ic():
    return _load()


@pytest.fixture()
def stubs(monkeypatch, ic):
    """挡住真 HTTP，并记录 cognify 是否被调用。"""
    calls = []
    monkeypatch.setattr(ic.cognee_index, "ensure_dataset", lambda *a, **k: None)
    monkeypatch.setattr(ic.cognee_index, "add_text", lambda *a, **k: None)
    monkeypatch.setattr(ic.cognee_index, "cognify",
                        lambda *a, **k: calls.append((a, k)))
    return calls


def _items(ic):
    return [ic.Item(project="样例项目", rel="活动/A1", kind="活动图片清单",
                    activity="活动/A1",
                    images=["20261207_001.jpg", "20261207_002.jpg"])]


def _config(ic, monkeypatch, enabled):
    monkeypatch.setattr(ic, "load_config",
                        lambda: SimpleNamespace(cognify_enabled=enabled))


def test_关闭建图时不调用cognify(ic, stubs, monkeypatch, tmp_path, capsys):
    _config(ic, monkeypatch, False)
    n = ic.index_photo_ledger(tmp_path, _items(ic), wait=True)
    assert n == 2                      # 条目照常入库
    assert stubs == []                 # 但没有建图
    assert "建图已停用" in capsys.readouterr().out


def test_开启建图时调用一次cognify(ic, stubs, monkeypatch, tmp_path):
    _config(ic, monkeypatch, True)
    n = ic.index_photo_ledger(tmp_path, _items(ic), wait=True)
    assert n == 2
    assert len(stubs) == 1
    args, kwargs = stubs[0]
    assert args == (tmp_path, ic.LEDGER_DATASET)
    assert kwargs.get("wait") is True
