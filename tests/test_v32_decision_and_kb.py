"""v3.2 单元测试：kb_backend 连接池、checks 中文元数据、督导 AI 预审门禁、去 AI 味决策误报过滤。"""
from __future__ import annotations

import contextlib
from pathlib import Path

import yaml

from api import db as api_db
from engine import ai_tone, checks, kb_backend, llm_client


def test_kb_backend_uses_pg_pool(monkeypatch):
    used_pool = []

    class _FakeCur:
        def __enter__(self):
            return self
        def __exit__(self, *a):
            return False
        def execute(self, sql, params=None):
            pass
        def fetchall(self):
            return [("标题", "doc.md", "正文片段", 0.91)]

    class _FakeConn:
        def cursor(self):
            return _FakeCur()

    @contextlib.contextmanager
    def _fake_get_conn(dsn):
        used_pool.append(dsn)
        yield _FakeConn()

    monkeypatch.setattr(api_db, "get_conn", _fake_get_conn)
    monkeypatch.setattr(kb_backend, "embed_texts", lambda texts, cfg=None: [[0.1, 0.2]])

    rows = kb_backend._pg_vector_search("postgresql://test/db", "走访", "A社区", 5, {})
    assert used_pool == ["postgresql://test/db"]
    assert len(rows) == 1 and rows[0]["score"] == 0.91


def test_decide_missing_items_passes_chinese_activity_meta(tmp_path: Path, monkeypatch):
    adir = tmp_path / "11-志愿服务-第一期"
    adir.mkdir()
    (adir / "activity.yaml").write_text(
        yaml.safe_dump({
            "活动时间": "2026-12-14",
            "执行社工": "社工A",
            "服务对象": "社区居民",
            "预算": 0,
        }, allow_unicode=True),
        encoding="utf-8",
    )

    captured_state: dict = {}

    def _fake_decide(state, questions, allow_fallback=True):
        captured_state.update(state)
        return {
            "answers": {"item_12": {"choice": "na", "confidence": 0.95, "reason": "零预算志愿活动无需发票"}},
            "_meta": {"source": "decision_llm:openai", "fallback": False},
        }

    monkeypatch.setattr(llm_client, "decide", _fake_decide)

    res = {
        "items": [{"no": 12, "name": "发票", "status": "missing", "detail": "未找到"}],
        "ok_count": 0, "partial_count": 0, "missing_count": 1, "na_count": 0, "complete": False,
    }
    out = checks.decide_missing_items(adir, res)
    assert captured_state["activity_meta"]["活动时间"] == "2026-12-14"
    assert captured_state["activity_meta"]["执行社工"] == "社工A"
    assert captured_state["activity_meta"]["预算"] == 0
    assert out["items"][0]["status"] == "na"
    assert out["complete"] is True


def test_precheck_for_review_and_ai_tone_decision_filter(tmp_path: Path, monkeypatch):
    adir = tmp_path / "01-测试活动"
    adir.mkdir()

    def _fake_decide(state, questions, allow_fallback=True):
        if "ready_for_supervisor" in questions:
            return {
                "answers": {"ready_for_supervisor": {"choice": "warn", "confidence": 0.9, "reason": "缺少活动简报"}},
                "_meta": {"source": "decision_llm:openai", "fallback": False},
            }
        # 去 AI 味误报过滤：第 0 条判 formal_ok，第 1 条判 ai_tone
        return {
            "answers": {
                "f_0": {"choice": "formal_ok", "confidence": 0.92},
                "f_1": {"choice": "ai_tone", "confidence": 0.95},
            },
            "_meta": {"source": "decision_llm:openai", "fallback": False},
        }

    monkeypatch.setattr(llm_client, "decide", _fake_decide)

    pre = checks.precheck_for_review(
        adir,
        {"ok_count": 5, "items": [{"no": 7, "name": "简报", "status": "missing"}]},
    )
    assert pre["verdict"] == "warn"
    assert any("缺少活动简报" in x for x in pre["issues"])

    rep = ai_tone.detect_ai_tone(
        "说白了，这不仅提升了凝聚力，而且赋能基层治理。",
        doc_type="brief",
        use_decision=True,
    )
    assert rep["filtered_false_positives"] == 1
    assert rep["issue_count"] >= 1
