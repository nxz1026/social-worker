#!/usr/bin/env python3
"""社工公文去 AI 味检测、最小改写与受控进化反馈引擎（100% 自主可控，无外部仓库依赖）。"""
from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from pathlib import Path
from typing import Any

import yaml

from .llm_client import _chat

log = logging.getLogger("socialwork.ai_tone")

REPO_ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = REPO_ROOT / "config" / "ai_tone_rules.yaml"

VALID_DOC_TYPES = {"plan", "brief", "summary"}
DOC_TYPE_LABELS = {
    "plan": "活动计划书",
    "brief": "活动简报",
    "summary": "活动总结",
}

_HANZI_RE = re.compile(r"[\u4e00-\u9fff]")
_SENT_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_HEADING_RE = re.compile(r"^\s*(?:#{1,6}\s+|[一二三四五六七八九十]+、)")

_FB_LOCK = threading.Lock()
_MEM_FEEDBACK: list[dict[str, Any]] = []
_MAX_MEM_FEEDBACK = 500


def _load_rules_config(path: Path | None = None) -> dict[str, Any]:
    p = path or RULES_PATH
    if not p.is_file():
        return {"colon_whitelist": [], "rules": [], "few_shot_examples": []}
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {"colon_whitelist": [], "rules": [], "few_shot_examples": []}
    except Exception as exc:
        log.warning("读取去 AI 味规则库失败 %s: %s", p, exc)
        return {"colon_whitelist": [], "rules": [], "few_shot_examples": []}


def _validate_doc_type(doc_type: str) -> str:
    dt = (doc_type or "summary").strip().lower()
    if dt not in VALID_DOC_TYPES:
        raise ValueError(f"不支持的文书类型: {doc_type}，可选: {', '.join(sorted(VALID_DOC_TYPES))}")
    return dt


def _cv(values: list[int]) -> float | None:
    if len(values) < 2:
        return None
    mean = sum(values) / len(values)
    if mean <= 0:
        return None
    var = sum((v - mean) ** 2 for v in values) / len(values)
    return round(math.sqrt(var) / mean, 3)


def _filter_findings_with_decision(
    findings: list[dict[str, Any]], doc_type: str, *, min_confidence: float = 0.8
) -> tuple[list[dict[str, Any]], int]:
    """用决策模型过滤正则误报（区分真 AI 腔 vs 规范社工政务措辞），失效时原样保留。"""
    if not findings:
        return findings, 0
    try:
        from .llm_client import decide

        sample = findings[:15]
        questions = {
            f"f_{idx}": {
                "type": "choice",
                "instructions": (
                    f"在社工{DOC_TYPE_LABELS.get(doc_type, '公文')}语境下，"
                    f"判断片段「{it.get('excerpt', '')}」（规则：{it.get('rule', '')}）"
                    "是生硬 AI 套话还是规范政务/社工表述？"
                ),
                "criteria": {
                    "ai_tone": "明显生硬的 AI 腔调或空洞套话，需要改写",
                    "formal_ok": "社工/政府购买服务材料中的正常规范措辞，属于误报",
                },
            }
            for idx, it in enumerate(sample)
        }
        resp = decide({"doc_type": doc_type}, questions, allow_fallback=True)
        answers = resp.get("answers") or {}
        kept: list[dict[str, Any]] = []
        dropped = 0
        for idx, it in enumerate(findings):
            if idx < len(sample):
                ans = answers.get(f"f_{idx}") or {}
                try:
                    conf = float(ans.get("confidence") or 0)
                except (TypeError, ValueError):
                    conf = 0.0
                if ans.get("choice") == "formal_ok" and conf >= min_confidence:
                    dropped += 1
                    continue
            kept.append(it)
        return kept, dropped
    except Exception as exc:
        log.warning("去 AI 味决策误报过滤失败，保留全部正则命中：%s", exc)
        return findings, 0


def detect_ai_tone(
    text: str, doc_type: str = "summary", *, use_decision: bool = False
) -> dict[str, Any]:
    """基于仓库自主维护的社工公文规则库做纯本地检测（支持宿主机与容器环境）。"""
    dt = _validate_doc_type(doc_type)
    content = (text or "").strip()
    if not content:
        return {
            "doc_type": dt,
            "hanzi_count": 0,
            "issue_count": 0,
            "findings": [],
            "fingerprints": {"dash_per_1k": 0.0, "semicolon_per_1k": 0.0},
            "metrics": {},
        }

    cfg = _load_rules_config()
    whitelist = tuple(str(w) for w in (cfg.get("colon_whitelist") or []))
    rules = cfg.get("rules") or []

    lines = content.splitlines()
    findings: list[dict[str, Any]] = []
    for line_no, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue
        for rule in rules:
            if not isinstance(rule, dict):
                continue
            rname = str(rule.get("name") or "").strip()
            level = str(rule.get("level") or "B").strip()
            pattern = str(rule.get("pattern") or "")
            advice = str(rule.get("advice") or "")
            if not rname or not pattern or level == "X":
                continue
            try:
                for m in re.finditer(pattern, stripped):
                    start = max(0, m.start() - 6)
                    end = min(len(stripped), m.end() + 18)
                    excerpt = stripped[start:end]
                    if rname == "提示语冒号" and any(stripped.startswith(w) for w in whitelist):
                        continue
                    findings.append({
                        "rule": rname,
                        "level": level,
                        "line": line_no,
                        "excerpt": excerpt,
                        "advice": advice,
                    })
            except re.error as exc:
                log.warning("去 AI 味规则正则非法 (%s): %s", rname, exc)

    hanzi_count = len(_HANZI_RE.findall(content))
    k = max(hanzi_count / 1000.0, 0.001)
    dash_count = content.count("——") + content.count("—")
    semi_count = content.count("；") + content.count(";")

    sents = [s.strip() for s in _SENT_SPLIT_RE.split(content) if len(s.strip()) >= 4]
    sent_lens = [len(_HANZI_RE.findall(s)) for s in sents if _HANZI_RE.findall(s)]
    paras = [p.strip() for p in content.splitlines() if p.strip()]
    para_lens = [len(_HANZI_RE.findall(p)) for p in paras if _HANZI_RE.findall(p)]
    head_cnt = sum(1 for p in paras if _HEADING_RE.match(p))

    filtered_out = 0
    if use_decision and findings:
        findings, filtered_out = _filter_findings_with_decision(findings, dt)

    return {
        "doc_type": dt,
        "hanzi_count": hanzi_count,
        "issue_count": len(findings),
        "filtered_false_positives": filtered_out,
        "findings": findings,
        "fingerprints": {
            "dash_per_1k": round(dash_count / k, 2),
            "semicolon_per_1k": round(semi_count / k, 2),
        },
        "metrics": {
            "sent_cv": _cv(sent_lens),
            "sect_cv": _cv(para_lens),
            "head_per_1k": round(head_cnt / k, 2),
            "iso2_per_100p": 0.0,
        },
    }


def rewrite_ai_tone(
    text: str,
    doc_type: str = "summary",
    findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """基于检测命中项与社工优质对照样例做最小改写，并自动复测前后指标。"""
    dt = _validate_doc_type(doc_type)
    original = (text or "").strip()
    if not original:
        raise ValueError("待改写文本不能为空")

    before_report = detect_ai_tone(original, dt)
    active_findings = findings if findings is not None else before_report["findings"]

    if active_findings:
        issue_lines = "\n".join(
            f"- 第{f.get('line', '?')}行 [{f.get('rule', '')}] 「{f.get('excerpt', '')}」：{f.get('advice', '')}"
            for f in active_findings[:20]
        )
    else:
        issue_lines = "- 未命中硬性套话规则，请仅做轻度语感顺滑，去掉生硬连接词与冗余修饰。"

    cfg = _load_rules_config()
    ex_list = cfg.get("few_shot_examples") or []
    ex_block = ""
    if ex_list:
        ex_lines = []
        for ex in ex_list[:4]:
            if isinstance(ex, dict) and ex.get("before") and ex.get("after"):
                ex_lines.append(f"  改前：{ex['before']}\n  改后：{ex['after']}")
        if ex_lines:
            ex_block = "\n参考改写风格（改前 → 改后）：\n" + "\n".join(ex_lines) + "\n"

    doc_label = DOC_TYPE_LABELS[dt]
    prompt = f"""你是一位资深社工督导兼文字编辑。请对下面这篇【{doc_label}】做「最小去 AI 味改写」。

硬性约束：
1. 必须保留原文的所有事实、数字、日期、人名、地点、服务对象信息及社工专业术语，严禁编造任何原文没有的内容。
2. 必须保留原文的公文结构与「一、二、三」等小标题，不得擅自删减段落或打乱结构。
3. 只针对下方列出的问题片段做最小幅度改写，其余本来通顺的句子尽量保持原样。
4. 直接输出改写后的完整正文，不要加任何开场白、解释或总结。
{ex_block}
检测出的问题：
{issue_lines}

原文：
{original}
"""
    rewritten = _chat(prompt).strip()
    after_report = detect_ai_tone(rewritten, dt)

    return {
        "doc_type": dt,
        "original": original,
        "rewritten": rewritten,
        "before_report": before_report,
        "after_report": after_report,
    }


# --------------------------------------------------------------------------
# 受控进化反馈采集与统计（Human-in-the-loop）
# --------------------------------------------------------------------------

def _pg_dsn() -> str | None:
    try:
        from api.db import is_postgres_dsn
        from api.settings import SETTINGS

        return SETTINGS.db_dsn if is_postgres_dsn(SETTINGS.db_dsn) else None
    except Exception:
        return None


def record_feedback(
    *,
    doc_type: str,
    choice: str,
    rules: list[str],
    issue_count: int = 0,
    project: str = "",
    activity: str = "",
    excerpt: str = "",
) -> None:
    """记录社工采纳/保留选择，用于统计采纳率与识别高误报规则。"""
    rec = {
        "doc_type": str(doc_type or "summary"),
        "project": str(project or ""),
        "activity": str(activity or ""),
        "choice": str(choice or "rewritten"),
        "rules": [str(r) for r in (rules or [])],
        "issue_count": int(issue_count or 0),
        "excerpt": str(excerpt or "")[:200],
        "ts": time.time(),
    }
    dsn = _pg_dsn()
    if not dsn:
        with _FB_LOCK:
            _MEM_FEEDBACK.append(rec)
            if len(_MEM_FEEDBACK) > _MAX_MEM_FEEDBACK:
                del _MEM_FEEDBACK[: len(_MEM_FEEDBACK) - _MAX_MEM_FEEDBACK]
        return
    try:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO ai_tone_feedback
                        (doc_type, project, activity, choice, rules_json, issue_count, excerpt)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        rec["doc_type"], rec["project"], rec["activity"], rec["choice"],
                        json.dumps(rec["rules"], ensure_ascii=False),
                        rec["issue_count"], rec["excerpt"],
                    ),
                )
            conn.commit()
    except Exception as exc:
        log.warning("写入 ai_tone_feedback 失败：%s", exc)


def summarize_feedback(days: int = 30) -> dict[str, Any]:
    """汇总去 AI 味采纳率与高误报候选规则（供管理员审批微调规则库）。"""
    days = max(1, min(365, int(days or 30)))
    dsn = _pg_dsn()
    rows: list[dict[str, Any]] = []
    if not dsn:
        cutoff = time.time() - days * 86400
        with _FB_LOCK:
            rows = [dict(r) for r in _MEM_FEEDBACK if r.get("ts", 0) >= cutoff]
    else:
        try:
            from api.db import get_conn

            with get_conn(dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT choice, rules_json
                        FROM ai_tone_feedback
                        WHERE created_at >= now() - (%s || ' days')::interval
                        """,
                        (str(days),),
                    )
                    for ch, rj in cur.fetchall():
                        try:
                            rlist = json.loads(rj or "[]")
                        except Exception:
                            rlist = []
                        rows.append({"choice": ch, "rules": rlist})
        except Exception as exc:
            log.warning("查询 ai_tone_feedback 失败：%s", exc)

    total = len(rows)
    adopted = sum(1 for r in rows if r.get("choice") == "rewritten")
    rule_stats: dict[str, dict[str, int]] = {}
    for r in rows:
        for rname in set(r.get("rules") or []):
            st = rule_stats.setdefault(rname, {"hits": 0, "adopted": 0, "kept_original": 0})
            st["hits"] += 1
            if r.get("choice") == "rewritten":
                st["adopted"] += 1
            else:
                st["kept_original"] += 1

    # 命中 >= 3 次且保留原文占比 >= 70% 标为高误报候选
    false_positive_candidates = [
        {"rule": k, **v, "reject_rate": round(v["kept_original"] / v["hits"], 3)}
        for k, v in sorted(rule_stats.items())
        if v["hits"] >= 3 and (v["kept_original"] / v["hits"]) >= 0.7
    ]
    return {
        "days": days,
        "total_decisions": total,
        "adopted_rewritten": adopted,
        "acceptance_rate": round(adopted / total, 4) if total else 0.0,
        "rule_stats": rule_stats,
        "false_positive_candidates": false_positive_candidates,
    }
