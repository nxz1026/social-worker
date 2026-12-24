"""去 AI 味引擎 v2 单元测试：7 类文书、事实零篡改回退、.docx 原位改写、反馈降权与 Skill 联动。"""
from __future__ import annotations

from pathlib import Path

import pytest
from docx import Document
from docx.shared import Pt

from engine import ai_tone


def test_seven_doc_types_and_specific_rules(monkeypatch):
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    ai_tone._MEM_FEEDBACK.clear()

    assert ai_tone.VALID_DOC_TYPES == {
        "plan", "brief", "summary", "supervision", "case_record", "notice", "report"
    }
    # 简报专属规则
    r_brief = ai_tone.detect_ai_tone("现场气氛热烈非凡，大家纷纷表示受益匪浅。", "brief")
    assert any(f["rule"] == "简报空泛形容" for f in r_brief["findings"])
    assert r_brief["weighted_score"] > 0

    # 计划书专属规则
    r_plan = ai_tone.detect_ai_tone("后续将适时开展入户走访并进一步加强沟通。", "plan")
    assert any(f["rule"] == "计划书模糊承诺" for f in r_plan["findings"])

    # 督导记录专属规则
    r_sup = ai_tone.detect_ai_tone("本次督导全面复盘了工作不足。", "supervision")
    assert any(f["rule"] == "督导机械总结" for f in r_sup["findings"])

    # 个案记录专属规则
    r_case = ai_tone.detect_ai_tone("该对象属于典型问题老人，配合度极差。", "case_record")
    assert any(f["rule"] == "个案标签化表述" for f in r_case["findings"])

    # 结项报告专属规则
    r_rep = ai_tone.detect_ai_tone("以党建为引领，以服务为抓手，推动工作。", "report")
    assert any(f["rule"] == "报告排比口号" for f in r_rep["findings"])


def test_fact_preservation_guardrail_reverts(monkeypatch):
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    original = (
        "2026年12月20日，项目 CDYJR2026005-C-16010018 开展活动，共 32 人参与，"
        "支出 1280.50 元。值得一提的是，赋能基层治理。"
    )
    # 模拟模型篡改了人数（32 -> 35）和金额
    monkeypatch.setattr(
        ai_tone,
        "_chat",
        lambda prompt: "2026年12月20日，项目 CDYJR2026005-C-16010018 开展活动，共 35 人参与，支出 1200 元。",
    )
    res = ai_tone.rewrite_ai_tone(original, "brief", enforce_facts=True)
    assert res["guardrail_reverted"] is True
    assert res["rewritten"] == original
    assert res["reverted_reasons"]

    # 模拟模型完整保留全部事实
    monkeypatch.setattr(
        ai_tone,
        "_chat",
        lambda prompt: "2026年12月20日，项目 CDYJR2026005-C-16010018 开展活动，共 32 人参与，支出 1280.50 元。",
    )
    res_ok = ai_tone.rewrite_ai_tone(original, "brief", enforce_facts=True)
    assert res_ok["guardrail_reverted"] is False
    assert "值得一提的是" not in res_ok["rewritten"]


def test_docx_in_place_rewrite_preserves_font_and_table(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    docx_path = tmp_path / "活动总结.docx"
    doc = Document()
    p = doc.add_paragraph()
    r = p.add_run("说白了，本次活动共有 25 位居民参加。")
    r.font.size = Pt(14)
    r.bold = True
    tbl = doc.add_table(rows=1, cols=2)
    tbl.cell(0, 0).text = "成效"
    tbl.cell(0, 1).text = "值得一提的是，共服务 25 位居民。"
    doc.save(str(docx_path))

    def fake_chat(prompt: str) -> str:
        tail = prompt.split("原文：")[-1]
        if "说白了" in tail:
            return "本次活动共有 25 位居民参加。"
        return "共服务 25 位居民。"

    monkeypatch.setattr(ai_tone, "_chat", fake_chat)
    res = ai_tone.rewrite_docx_in_place(docx_path, "summary", backup=False)
    assert res["paragraphs_rewritten"] == 2
    assert res["paragraphs_reverted"] == 0

    reloaded = Document(str(docx_path))
    assert reloaded.paragraphs[0].text == "本次活动共有 25 位居民参加。"
    assert reloaded.paragraphs[0].runs[0].bold is True
    assert reloaded.tables[0].cell(0, 1).text == "共服务 25 位居民。"


def test_feedback_demotion_and_skill_link(monkeypatch):
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    ai_tone._MEM_FEEDBACK.clear()

    skill_calls = []
    from engine.copilot import user_skills as _usk
    monkeypatch.setattr(
        _usk,
        "evolve_user_skill_after_turn",
        lambda uid, **kw: skill_calls.append((uid, kw)),
    )

    for _ in range(3):
        ai_tone.record_feedback(
            doc_type="summary",
            choice="original",
            rules=["套话衔接"],
            issue_count=1,
            user_id=99,
        )
    assert len(skill_calls) == 3
    assert skill_calls[0][0] == 99

    rep = ai_tone.detect_ai_tone("值得一提的是，今天来了 12 位居民。", "summary")
    assert "套话衔接" in rep["demoted_rules"]
    assert all(f["rule"] != "套话衔接" for f in rep["findings"])


def test_polish_generated_fields_graceful_degrade(monkeypatch):
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    ai_tone._MEM_FEEDBACK.clear()
    monkeypatch.setattr(ai_tone, "_chat", lambda prompt: (_ for _ in ()).throw(RuntimeError("boom")))
    data = {"标题": "短", "正文": "值得一提的是，这次活动共有 20 名居民到场参与并完成签到。"}
    out, stats = ai_tone.polish_generated_fields(data, "brief")
    assert out["正文"] == data["正文"]
    assert stats["errors"] == 1
