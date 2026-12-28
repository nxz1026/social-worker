#!/usr/bin/env python3
"""说人话（去 AI 味）10 题黄金评测集：覆盖 5 类社工文书与关键事实/状态护栏。"""
from __future__ import annotations

from typing import Any

GOLDEN_CASES: list[dict[str, str]] = [
    {
        "id": "g01_brief_money_people",
        "doc_type": "brief",
        "text": (
            "2026年11月12日，项目 CDYJR2026005-C-16010018 在幸福社区开展长者防跌倒小组活动，"
            "共 28 位居民参加，支出 1560.00 元。现场气氛热烈非凡，大家纷纷表示受益匪浅，"
            "活动取得了圆满成功。"
        ),
    },
    {
        "id": "g02_plan_planned_state",
        "doc_type": "plan",
        "text": (
            "计划于2026年12月5日开展入户走访，拟走访 15 户独居老人，预计发放宣传材料 60 份，"
            "尚未确认志愿者人数。后续将适时开展需求评估并进一步加强沟通。"
        ),
    },
    {
        "id": "g03_summary_negation",
        "doc_type": "summary",
        "text": (
            "2026年10月18日，中心组织 3 场亲子沟通活动，服务 42 人次，"
            "其中 2 名家长因临时加班未能到场。值得一提的是，活动赋能基层治理，"
            "显著提升了居民的幸福感。"
        ),
    },
    {
        "id": "g04_notice_negation",
        "doc_type": "notice",
        "text": (
            "通知对象：社区志愿者。定于2026年12月20日上午9点在社区活动室开展培训，"
            "名额 20 人，未报名者不得入场，报名截止12月18日。"
        ),
    },
    {
        "id": "g05_case_uncertain",
        "doc_type": "case_record",
        "text": (
            "2026年9月3日上门探访时，服务对象表示近期未按时服药，家属尚未确认其就医安排。"
            "该对象属于典型问题老人，配合度极差，并非不愿意配合，而是沟通方式需要调整。"
        ),
    },
    {
        "id": "g06_brief_cliche",
        "doc_type": "brief",
        "text": (
            "2026年8月15日，社工在阳光小区开展垃圾分类宣传，共 36 名居民参与，"
            "发放宣传册 80 份，未发现乱投放现象。说白了，这不是一次简单的宣传，"
            "而是打造精细化服务闭环的关键一步。"
        ),
    },
    {
        "id": "g07_plan_pending",
        "doc_type": "plan",
        "text": (
            "拟于2026年12月22日组织 10 名志愿者为 12 户高龄老人上门核对用药清单，"
            "预计投入经费 800 元，具体时间待确认。"
        ),
    },
    {
        "id": "g08_summary_date_range",
        "doc_type": "summary",
        "text": (
            "2026年7月6日至7月8日，项目开展暑期安全课堂 4 场，服务 56 人次，"
            "支出 2300 元，无人员受伤。综上所述，本次活动意义在于：赋能基层治理，注入新动能。"
        ),
    },
    {
        "id": "g09_notice_deadline",
        "doc_type": "notice",
        "text": (
            "请各楼栋长于2026年11月30日前反馈独居老人名单，预计走访 25 户，"
            "尚未完成名单核对的楼栋需在12月2日前补交。"
        ),
    },
    {
        "id": "g10_case_followup",
        "doc_type": "case_record",
        "text": (
            "2026年10月10日访谈中，服务对象称已收到 2 次临时救助，共 1500 元，"
            "但对后续政策尚不清楚。督导指出应进一步跟进，全面复盘了工作不足。"
        ),
    },
]


def run_golden_eval(*, run_llm: bool = False) -> dict[str, Any]:
    """对 10 条黄金样例执行检测（可选 LLM 改写）并汇总得分与护栏回退率。"""
    from .ai_tone import detect_ai_tone, rewrite_ai_tone

    items: list[dict[str, Any]] = []
    before_scores: list[float] = []
    after_scores: list[float] = []
    sent_lens: list[float] = []
    revert_count = 0

    for case in GOLDEN_CASES:
        dt = case["doc_type"]
        text = case["text"]
        rep = detect_ai_tone(text, dt)
        before_score = float(rep.get("weighted_score") or 0.0)
        metrics = rep.get("metrics") or {}
        avg_sent_len = float(metrics.get("avg_sent_len") or 0.0)
        before_scores.append(before_score)
        sent_lens.append(avg_sent_len)

        item: dict[str, Any] = {
            "id": case["id"],
            "doc_type": dt,
            "before_score": round(before_score, 2),
            "issue_count": int(rep.get("issue_count") or 0),
            "avg_sent_len": avg_sent_len,
            "long_sent_count": int(metrics.get("long_sent_count") or 0),
            "after_score": None,
            "guardrail_reverted": False,
        }
        if run_llm:
            res = rewrite_ai_tone(text, dt, rep["findings"], enforce_facts=True)
            after_score = float((res.get("after_report") or {}).get("weighted_score") or 0.0)
            reverted = bool(res.get("guardrail_reverted"))
            after_scores.append(after_score)
            if reverted:
                revert_count += 1
            item["after_score"] = round(after_score, 2)
            item["guardrail_reverted"] = reverted
            item["reverted_reasons"] = res.get("reverted_reasons") or []
        items.append(item)

    total = len(GOLDEN_CASES)
    avg_before = round(sum(before_scores) / total, 2) if total else 0.0
    avg_after = round(sum(after_scores) / total, 2) if (run_llm and total) else None
    avg_sent = round(sum(sent_lens) / total, 2) if total else 0.0
    revert_rate = round(revert_count / total, 4) if total else 0.0

    return {
        "total_cases": total,
        "run_llm": bool(run_llm),
        "avg_before_score": avg_before,
        "avg_after_score": avg_after,
        "avg_sent_len": avg_sent,
        "revert_count": revert_count,
        "revert_rate": revert_rate,
        "items": items,
    }
