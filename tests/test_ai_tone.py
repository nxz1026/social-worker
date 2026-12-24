"""测试去 AI 味检测与改写引擎及双层 API 路由。"""
from __future__ import annotations

import os
os.environ.setdefault("SOCIALWORK_DB_DSN", "postgresql://test:test@localhost/test")

import pytest

from api.routes import ai_tone as ai_tone_routes
from engine import ai_tone


def test_detect_ai_tone_filters_social_work_whitelist():
    text = (
        "# 一、活动目标\n"
        "活动时间：2026年5月1日\n"
        "具体如下：本次活动不仅提升了社区凝聚力，而且赋能了基层治理。\n"
        "说白了，这不是技术问题，而是认知问题。\n"
    )
    res = ai_tone.detect_ai_tone(text, doc_type="plan")
    assert res["doc_type"] == "plan"
    assert res["hanzi_count"] > 0
    rules = {f["rule"] for f in res["findings"]}
    # 翻案腔、起手式应被检出
    assert "翻案腔" in rules
    assert "起手式" in rules
    # 序数词小标题(已否决) 与 社工白名单冒号前缀不应出现在 findings
    assert "序数词小标题(已否决)" not in rules
    for f in res["findings"]:
        assert not f["excerpt"].startswith("活动时间：")
        assert not f["excerpt"].startswith("具体如下：")


def test_detect_invalid_doc_type():
    with pytest.raises(ValueError):
        ai_tone.detect_ai_tone("测试文本", doc_type="unknown")


def test_rewrite_ai_tone_mocks_llm(monkeypatch):
    monkeypatch.setattr(
        ai_tone,
        "_chat",
        lambda prompt: "# 一、活动目标\n本次活动于5月1日开展，共有30位居民参与。",
    )
    res = ai_tone.rewrite_ai_tone(
        "说白了，这不仅是活动，而是社区赋能的闭环。",
        doc_type="brief",
    )
    assert res["doc_type"] == "brief"
    assert "rewritten" in res and "30位居民" in res["rewritten"]
    assert res["before_report"]["issue_count"] >= res["after_report"]["issue_count"]


def test_ai_tone_api_endpoints(monkeypatch):
    monkeypatch.setattr(ai_tone, "_chat", lambda prompt: "活动共有25名老人参加。")
    user = {"username": "tester", "role": "admin"}

    # 1. 单点 API: detect & rewrite
    r1 = ai_tone_routes.api_ai_tone_detect(
        ai_tone_routes.DetectRequest(text="说白了，这很重要。", doc_type="summary"),
        _user=user,
    )
    assert r1["issue_count"] >= 1

    r2 = ai_tone_routes.api_ai_tone_rewrite(
        ai_tone_routes.RewriteRequest(text="说白了，这很重要。", doc_type="summary"),
        _user=user,
    )
    assert r2["rewritten"] == "活动共有25名老人参加。"

    # 2. 工作台封装 API: detect, rewrite, adopt
    r3 = ai_tone_routes.api_materials_ai_tone_detect(
        ai_tone_routes.MaterialDetectRequest(
            text="说白了，这很重要。", doc_type="plan", project="p1", activity="a1"
        ),
        _user=user,
    )
    assert r3["project"] == "p1"

    r4 = ai_tone_routes.api_materials_ai_tone_adopt(
        ai_tone_routes.MaterialAdoptRequest(
            choice="rewritten", text="活动共有25名老人参加。", doc_type="plan"
        ),
        _user=user,
    )
    assert r4["adopted"] == "rewritten"


def test_ai_tone_feedback_summary_flags_false_positives(monkeypatch):
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    ai_tone._MEM_FEEDBACK.clear()
    ai_tone.record_feedback(doc_type="brief", choice="original", rules=["套话衔接"], issue_count=1)
    ai_tone.record_feedback(doc_type="brief", choice="original", rules=["套话衔接"], issue_count=1)
    ai_tone.record_feedback(doc_type="brief", choice="original", rules=["套话衔接"], issue_count=1)
    ai_tone.record_feedback(doc_type="brief", choice="rewritten", rules=["起手式"], issue_count=1)

    s = ai_tone.summarize_feedback(days=30)
    assert s["total_decisions"] == 4
    assert s["adopted_rewritten"] == 1
    assert s["acceptance_rate"] == 0.25
    fp_rules = {item["rule"] for item in s["false_positive_candidates"]}
    assert "套话衔接" in fp_rules
    assert "起手式" not in fp_rules
