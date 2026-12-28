"""去 AI 味引擎 v2 单元测试：7 类文书、事实零篡改回退、.docx 原位改写、反馈降权与 Skill 联动。"""
from __future__ import annotations

import io
from pathlib import Path

import pytest
from docx import Document
from docx.shared import Pt
from fastapi import HTTPException

from api.routes import ai_tone as ai_tone_routes
from engine import ai_tone, ai_tone_corpus, ai_tone_eval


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


def test_humanizer_zh_rules_and_no_fabricated_examples(monkeypatch):
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    ai_tone._MEM_FEEDBACK.clear()

    # 新增中文检查点
    r = ai_tone.detect_ai_tone(
        "随着社会的发展，我们对问题进行了沟通，也许可能被社区反馈后被转介，充分体现了专业担当。以下是改写后的内容：",
        "summary",
    )
    rules = {f["rule"] for f in r["findings"]}
    assert "万能背景铺垫" in rules
    assert "进行加动词" in rules
    assert "限定词堆叠" in rules
    assert "被字句堆叠" in rules
    assert "句尾拔高尾巴" in rules
    assert "草稿与客服腔残留" in rules

    # 规则库示例不得编造原文没有的数字
    cfg = ai_tone._load_rules_config()
    for ex in cfg.get("few_shot_examples") or []:
        before_facts = ai_tone._extract_facts(ex["before"])
        after_facts = ai_tone._extract_facts(ex["after"])
        assert after_facts["numbers"] <= before_facts["numbers"], f"示例疑似编造数字: {ex}"
        assert after_facts["money"] <= before_facts["money"], f"示例疑似编造金额: {ex}"


def test_uncertainty_and_planned_status_guardrail_reverts(monkeypatch):
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    ai_tone._MEM_FEEDBACK.clear()

    # 计划/尚未确认 不得被改写为 已完成/已确认
    orig = "该问题可能与设施老化有关，原因尚未确认，计划下周进行排查。"
    captured_prompts: list[str] = []

    def fake_bad(prompt: str) -> str:
        captured_prompts.append(prompt)
        return "该问题原因已经确认，下周排查已全部完成。"

    monkeypatch.setattr(ai_tone, "_chat", fake_bad)
    res = ai_tone.rewrite_ai_tone(orig, "summary", enforce_facts=True)
    assert res["guardrail_reverted"] is True
    assert res["rewritten"] == orig
    assert any("确定程度" in r or "完成状态" in r for r in res["reverted_reasons"])
    assert "严禁编造细节" in captured_prompts[0]
    assert "原样保留" in captured_prompts[0]

    # 保留不确定性与计划状态则通过
    monkeypatch.setattr(ai_tone, "_chat", lambda _p: "该问题可能与设施老化有关，原因尚未确认，计划下周排查。")
    res_ok = ai_tone.rewrite_ai_tone(orig, "summary", enforce_facts=True)
    assert res_ok["guardrail_reverted"] is False


# --------------------------------------------------------------------------
# 说人话模块 v2 升级：语料库、动态样例、硬指标、Diff 采集、黄金评测与开关
# --------------------------------------------------------------------------

def _docx_bytes(paragraphs: list[str]) -> bytes:
    doc = Document()
    for text in paragraphs:
        doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


def test_corpus_add_rule_exemplar_and_rollback(tmp_path, monkeypatch):
    monkeypatch.setenv("SW_AI_TONE_CORPUS_PATH", str(tmp_path / "nested" / "corpus.json"))

    ex = ai_tone_corpus.add_example(
        doc_type="brief",
        before="改前原文",
        after="改后文本",
    )
    assert ex["source"] == "manual" and ex["status"] == "active"
    assert ai_tone_corpus.load_corpus()["examples"][0]["id"] == ex["id"]

    rule = ai_tone_corpus.add_rule(
        name="禁用赋能",
        kind="ban",
        pattern="赋能基层治理",
        advice="改写成具体动作",
    )
    assert rule["kind"] == "ban" and rule["enabled"] is True

    prof = ai_tone_corpus.add_exemplar(
        name="简报范文",
        doc_type="brief",
        text="社工上门走访独居老人并核对用药清单。\n随后协调志愿者发放宣传材料。",
    )
    assert prof["para_count"] == 2
    assert prof["avg_sent_len"] > 0
    assert "走访" in prof["preferred_verbs"] and "协调" in prof["preferred_verbs"]
    assert prof["structure_notes"]

    data = ai_tone_corpus.load_corpus()
    assert len(data["snapshots"]) == 3
    first_snap = data["snapshots"][0]["id"]
    restored = ai_tone_corpus.rollback_snapshot(first_snap)
    assert restored["examples"] == []
    assert restored["custom_rules"] == []
    assert restored["style_profiles"] == []
    with pytest.raises(KeyError):
        ai_tone_corpus.rollback_snapshot("snap_not_exist")


def test_select_dynamic_examples_top_k_and_status_filter(tmp_path, monkeypatch):
    monkeypatch.setenv("SW_AI_TONE_CORPUS_PATH", str(tmp_path / "corpus.json"))

    text = "本次活动组织居民参与社区环境整治，共服务 30 人。"
    best = ai_tone_corpus.add_example(
        doc_type="brief",
        before="社区环境整治",
        after="本次活动组织居民参与社区环境整治，共服务 30 人。",
    )
    plan = ai_tone_corpus.add_example(
        doc_type="plan",
        before="居民参与",
        after="计划组织居民参与社区活动。",
    )
    pending = ai_tone_corpus.add_example(
        doc_type="brief",
        before="本次活动组织居民参与社区环境整治",
        after="本次活动组织居民参与社区环境整治，共服务 30 人。",
        status="pending",
    )
    archived = ai_tone_corpus.add_example(
        doc_type="brief",
        before="本次活动组织居民参与社区环境整治",
        after="本次活动组织居民参与社区环境整治，共服务 30 人。",
        status="archived",
    )
    extras = [
        ai_tone_corpus.add_example(
            doc_type="brief",
            before=f"无关样例{i}",
            after=f"普通社区通知内容{i}。",
        )
        for i in range(3)
    ]

    res = ai_tone_corpus.select_dynamic_examples(text, "brief", top_k=4)
    assert len(res) == 4
    assert res[0]["id"] == best["id"]
    assert plan["id"] in {r["id"] for r in res}
    ids = {r["id"] for r in res}
    assert pending["id"] not in ids and archived["id"] not in ids
    assert all(r["status"] == "active" for r in res)
    assert {e["id"] for e in extras} & ids


def test_custom_ban_rule_detected_and_sentence_metrics(tmp_path, monkeypatch):
    monkeypatch.setenv("SW_AI_TONE_CORPUS_PATH", str(tmp_path / "corpus.json"))
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    ai_tone._MEM_FEEDBACK.clear()

    ai_tone_corpus.add_rule(
        name="自定义禁用词",
        kind="ban",
        pattern="赋能基层治理",
        advice="改具体动作",
    )
    text = (
        "本次活动由社工组织社区志愿者在幸福小区开展环境整治并上门走访独居老人"
        "共服务三十位居民并发放宣传材料共计八十份。\n"
        "赋能基层治理。"
    )
    rep = ai_tone.detect_ai_tone(text, "brief")
    assert any(f["rule"] == "自定义禁用词" for f in rep["findings"])
    metrics = rep["metrics"]
    assert isinstance(metrics["avg_sent_len"], float)
    assert metrics["avg_sent_len"] > 0
    assert isinstance(metrics["long_sent_count"], int)
    assert metrics["long_sent_count"] >= 1


def test_harvest_wps_diff_candidates_keeps_fact_safe_pairs(tmp_path, monkeypatch):
    monkeypatch.setenv("SW_AI_TONE_CORPUS_PATH", str(tmp_path / "corpus.json"))

    old_p1 = "2026年12月5日，社工走访 12 户独居老人，发放宣传册 30 份，并记录居民需求。"
    new_p1 = "2026年12月5日，社工上门走访 12 户独居老人，发放宣传册 30 份，同时记录居民需求。"
    old_p2 = "2026年12月6日，活动共 32 人参与，支出 1280 元，用于购买活动物资。"
    new_p2 = "2026年12月6日，活动共 35 人参与，支出 1200 元，用于购买活动物资。"

    added = ai_tone.harvest_wps_diff_candidates(
        _docx_bytes([old_p1, old_p2]),
        _docx_bytes([new_p1, new_p2]),
        doc_type="brief",
    )
    assert len(added) == 1
    item = added[0]
    assert item["before"] == old_p1 and item["after"] == new_p1
    assert item["source"] == "wps_diff" and item["status"] == "pending"
    assert ai_tone_corpus.load_corpus()["examples"][0]["id"] == item["id"]


def test_run_golden_eval_without_llm(tmp_path, monkeypatch):
    monkeypatch.setenv("SW_AI_TONE_CORPUS_PATH", str(tmp_path / "corpus.json"))
    monkeypatch.setattr(ai_tone, "_pg_dsn", lambda: None)
    ai_tone._MEM_FEEDBACK.clear()

    res = ai_tone_eval.run_golden_eval(run_llm=False)
    assert res["total_cases"] == 10
    assert res["run_llm"] is False
    assert len(res["items"]) == 10
    assert res["avg_before_score"] > 0
    assert res["avg_after_score"] is None
    assert res["revert_count"] == 0
    assert res["revert_rate"] == 0.0
    assert {it["doc_type"] for it in res["items"]} >= {
        "brief", "plan", "summary", "notice", "case_record"
    }


def test_new_ai_tone_routes_return_503_when_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("SW_AI_TONE_CORPUS_PATH", str(tmp_path / "corpus.json"))
    monkeypatch.setenv("SW_ENABLE_AI_TONE", "0")
    user = {"id": 1, "username": "tester", "role": "admin", "auth_type": "session"}

    calls = [
        lambda: ai_tone_routes.api_materials_ai_tone_corpus(_user=user),
        lambda: ai_tone_routes.api_materials_ai_tone_feed_example(
            ai_tone_routes.FeedExampleRequest(doc_type="brief", before="改前", after="改后"),
            _user=user,
        ),
        lambda: ai_tone_routes.api_materials_ai_tone_feed_rule(
            ai_tone_routes.FeedRuleRequest(name="禁用", kind="ban", pattern="赋能"),
            _admin=user,
        ),
        lambda: ai_tone_routes.api_materials_ai_tone_feed_exemplar(
            ai_tone_routes.FeedExemplarRequest(name="范文", doc_type="brief", text="社工上门走访。"),
            _admin=user,
        ),
        lambda: ai_tone_routes.api_materials_ai_tone_corpus_review(
            ai_tone_routes.CorpusReviewRequest(target="example", id="ex_x", status="active"),
            _admin=user,
        ),
        lambda: ai_tone_routes.api_materials_ai_tone_corpus_rollback(
            ai_tone_routes.CorpusRollbackRequest(snapshot_id="snap_x"),
            _admin=user,
        ),
        lambda: ai_tone_routes.api_materials_ai_tone_eval(
            ai_tone_routes.EvalRequest(run_llm=False),
            _user=user,
        ),
    ]
    for call in calls:
        with pytest.raises(HTTPException) as ei:
            call()
        assert ei.value.status_code == 503


def test_ai_tone_governance_routes_require_admin():
    from api.deps import require_admin

    admin_paths = {
        "/api/materials/ai-tone/feed/rule",
        "/api/materials/ai-tone/feed/exemplar",
        "/api/materials/ai-tone/corpus/review",
        "/api/materials/ai-tone/corpus/rollback",
    }
    found = set()
    for route in ai_tone_routes.router.routes:
        if getattr(route, "path", None) in admin_paths:
            dep_calls = {d.call for d in route.dependant.dependencies}
            assert require_admin in dep_calls, f"{route.path} 必须绑定 require_admin"
            found.add(route.path)
    assert found == admin_paths
