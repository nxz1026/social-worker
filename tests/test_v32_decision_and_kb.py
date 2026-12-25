"""v3.2 单元测试：kb_backend 连接池、去 AI 味决策误报过滤。"""
from __future__ import annotations

import contextlib

from api import db as api_db
from engine import ai_tone, kb_backend, llm_client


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


def test_ai_tone_decision_filter(monkeypatch):
    def _fake_decide(state, questions, allow_fallback=True):
        return {
            "answers": {
                "f_0": {"choice": "formal_ok", "confidence": 0.92},
                "f_1": {"choice": "ai_tone", "confidence": 0.95},
            },
            "_meta": {"source": "decision_llm:openai", "fallback": False},
        }

    monkeypatch.setattr(llm_client, "decide", _fake_decide)
    rep = ai_tone.detect_ai_tone(
        "说白了，这不仅提升了凝聚力，而且赋能基层治理。",
        doc_type="brief",
        use_decision=True,
    )
    assert rep["filtered_false_positives"] == 1
    assert rep["issue_count"] >= 1
