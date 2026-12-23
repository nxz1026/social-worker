"""统一智能接口 /api/sw/classify 与 /api/sw/ask 的单元测试。"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

from api.routes import agent as agent_routes  # noqa: E402
from engine.llm_client import LLMError  # noqa: E402

ADMIN = {"id": 1, "username": "admin", "role": "admin",
         "projects": {}, "auth_type": "api_key"}
USER_A = {"id": 2, "username": "a", "role": "editor",
          "projects": {"项目A": "readonly"}, "auth_type": "api_key"}


@pytest.fixture(autouse=True)
def _offline_llm(monkeypatch):
    def _fail(*args, **kwargs):
        raise LLMError("测试环境未配置 LLM")
    monkeypatch.setattr(agent_routes._llm_client, "_chat", _fail)


# ---------------- classify ----------------

def test_classify_photo_invoice():
    out = agent_routes.api_sw_classify(
        agent_routes.SwClassifyBody(
            kind="photo", filename="IMG_001.jpg",
            ocr_text="增值税电子普通发票 价税合计 100.00"),
        user=ADMIN,
    )
    assert out["ok"] is True
    assert out["kind"] == "photo"
    assert out["category"] == "invoice"
    assert out["subdir"] == "12-发票"
    assert out["source"] == "rule"
    assert 0 <= out["confidence"] <= 1


def test_classify_photo_supplies():
    out = agent_routes.api_sw_classify(
        agent_routes.SwClassifyBody(
            kind="photo", caption="活动物资签收清单现场照片"),
        user=ADMIN,
    )
    assert out["category"] == "supplies"
    assert out["subdir"] == "10-物资照片资料"
    assert out["source"] == "rule"


def test_classify_photo_activity_default():
    out = agent_routes.api_sw_classify(
        agent_routes.SwClassifyBody(
            kind="photo", filename="现场.jpg", caption="居民围坐交流"),
        user=ADMIN,
    )
    assert out["category"] == "activity_photo"
    assert out["subdir"] == "11-活动照片资料"
    assert out["source"] == "rule"


def test_classify_document_rules():
    cases = [
        ("2026签到表.pdf", "03-签到表"),
        ("满意度调查问卷.xlsx", "04-满意度调查表资料"),
        ("活动报销决算表.pdf", "12-发票"),
        ("项目计划书.docx", "01-活动计划书"),
        ("活动通知.docx", "02-活动通知"),
        ("活动简报.docx", "05-活动简报"),
        ("活动总结.docx", "06-活动总结"),
        ("志愿者招募海报.pdf", "13-其他佐证"),
    ]
    for filename, expected_subdir in cases:
        out = agent_routes.api_sw_classify(
            agent_routes.SwClassifyBody(kind="document", filename=filename),
            user=ADMIN,
        )
        assert out["ok"] is True
        assert out["kind"] == "document"
        assert out["subdir"] == expected_subdir, filename
        assert out["source"] == "rule"


def test_classify_use_decision_success_and_fallback(monkeypatch):
    monkeypatch.setattr(
        agent_routes._llm_client, "decide",
        lambda state, questions, **kw: {
            "answers": {"subdir": {"choice": "11-活动照片资料",
                                   "confidence": 0.88}},
            "_meta": {"source": "decision_llm:openai", "fallback": False},
        },
    )
    out = agent_routes.api_sw_classify(
        agent_routes.SwClassifyBody(
            kind="photo", filename="现场.jpg", caption="居民交流",
            use_decision=True),
        user=ADMIN,
    )
    assert out["subdir"] == "11-活动照片资料"
    assert out["category"] == "activity_photo"
    assert out["source"] == "decision_llm"
    assert out["confidence"] == pytest.approx(0.88)

    monkeypatch.setattr(
        agent_routes._llm_client, "decide",
        lambda *a, **k: (_ for _ in ()).throw(RuntimeError("决策模型不可用")),
    )
    out = agent_routes.api_sw_classify(
        agent_routes.SwClassifyBody(
            kind="photo", filename="发票.jpg", use_decision=True),
        user=ADMIN,
    )
    assert out["subdir"] == "12-发票"
    assert out["source"] == "rule"


def test_capabilities_lists_new_endpoints():
    paths = {item["path"] for item in agent_routes.api_sw_capabilities()["endpoints"]}
    assert "/api/sw/classify" in paths
    assert "/api/sw/ask" in paths


# ---------------- ask ----------------

def test_ask_empty_retrieval(monkeypatch):
    monkeypatch.setattr(
        agent_routes._kb_backend, "search_kb",
        lambda query, *, project="", top_k=5, **kw: {"hits": []},
    )
    out = agent_routes.api_sw_ask(
        agent_routes.SwAskBody(question="项目预算多少", project="项目A"),
        user=USER_A,
    )
    assert out == {"ok": True, "answer": "未在知识库中找到相关记录",
                   "sources": [], "source": "empty"}


def test_ask_extractive_and_max_chars(monkeypatch):
    long_snippet = "项目预算总额为十二万元，" + "用于社区活动与物资采购。" * 20
    monkeypatch.setattr(
        agent_routes._kb_backend, "search_kb",
        lambda query, *, project="", top_k=5, **kw: {
            "hits": [{"title": "项目书", "snippet": long_snippet,
                      "score": 0.9}],
        },
    )
    out = agent_routes.api_sw_ask(
        agent_routes.SwAskBody(question="预算多少", project="项目A",
                               max_chars=50),
        user=USER_A,
    )
    assert out["ok"] is True
    assert out["source"] == "extractive"
    assert out["sources"][0]["title"] == "项目书"
    assert len(out["answer"]) <= 50
    assert "项目预算总额" in out["answer"]


def test_ask_llm_used_when_available(monkeypatch):
    monkeypatch.setattr(
        agent_routes._kb_backend, "search_kb",
        lambda query, *, project="", top_k=5, **kw: {
            "hits": [{"title": "项目书", "snippet": "预算十二万元",
                      "score": 0.9}],
        },
    )
    monkeypatch.setattr(
        agent_routes._llm_client, "_chat",
        lambda prompt, max_tokens=None: "结论：预算十二万元。" + "很长的补充" * 30,
    )
    out = agent_routes.api_sw_ask(
        agent_routes.SwAskBody(question="预算多少", project="项目A",
                               max_chars=50),
        user=USER_A,
    )
    assert out["source"] == "llm"
    assert out["answer"].startswith("结论：预算十二万元")
    assert len(out["answer"]) <= 50


def test_ask_permission_isolation(monkeypatch):
    seen: list[str] = []

    def fake_search(query, *, project="", top_k=5, **kw):
        seen.append(project)
        return {"hits": [{"title": f"{project}-资料",
                          "snippet": f"{project} 的说明", "score": 1.0}]}

    monkeypatch.setattr(agent_routes._kb_backend, "search_kb", fake_search)

    # 显式传无权项目 → 403
    with pytest.raises(Exception) as exc:
        agent_routes.api_sw_ask(
            agent_routes.SwAskBody(question="问题", project="项目B"),
            user=USER_A,
        )
    assert getattr(exc.value, "status_code", None) == 403
    assert seen == []

    # 不传 project → 只检索有权项目与公共知识库，不碰项目B
    out = agent_routes.api_sw_ask(
        agent_routes.SwAskBody(question="问题"), user=USER_A)
    assert out["ok"] is True
    assert "项目A" in seen
    assert "共享参考资料" in seen
    assert "项目B" not in seen
    assert all("项目B" not in s["title"] for s in out["sources"])
