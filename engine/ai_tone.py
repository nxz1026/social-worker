#!/usr/bin/env python3
"""社工公文去 AI 味检测、最小改写、事实零篡改护栏与 .docx 原位改写引擎 v2。

能力：
1. 7 类社工文书差异化规则与权重：plan / brief / summary / supervision / case_record / notice / report；
2. 反馈驱动自动降权：根据 ai_tone_feedback 统计的高误报规则自动跳过或降级；
3. 事实零篡改护栏：校验改写前后数字、金额、日期、项目编号一致性，被篡改/丢失自动回退原文；
4. .docx 原位去 AI 味：复用 engine/fill.py 保护图片、页眉页脚与首 run 格式，写入前防膨胀备份；
5. 受控进化：反馈复用 PostgreSQL ai_tone_feedback（无 DB 回退内存），并联动 user_copilot_skills。
"""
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

from .feature_flags import is_ai_tone_enabled
from .llm_client import _chat

log = logging.getLogger("socialwork.ai_tone")

REPO_ROOT = Path(__file__).resolve().parent.parent
RULES_PATH = REPO_ROOT / "config" / "ai_tone_rules.yaml"

VALID_DOC_TYPES = {
    "plan",
    "brief",
    "summary",
    "supervision",
    "case_record",
    "notice",
    "report",
}
DOC_TYPE_LABELS = {
    "plan": "活动计划书",
    "brief": "活动简报",
    "summary": "活动总结",
    "supervision": "督导记录",
    "case_record": "个案/访谈记录",
    "notice": "活动通知/推文",
    "report": "中期/结项报告",
}

_HANZI_RE = re.compile(r"[\u4e00-\u9fff]")
_SENT_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")
_HEADING_RE = re.compile(r"^\s*(?:#{1,6}\s+|[一二三四五六七八九十]+、)")

# 事实提取正则：项目编号、日期、金额、百分比/带单位关键数字
_PROJ_CODE_RE = re.compile(r"\b[A-Z]{2,}[A-Z0-9]*-\d{4}-\d+|\b[A-Z]{2,}\d{4}[A-Z0-9-]*\b")
_DATE_RE = re.compile(r"\d{4}[-年/.]\d{1,2}[-月/.]\d{1,2}日?")
_MONEY_RE = re.compile(r"(?:[¥￥]\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?\s*(?:元|万元|块))")
_NUM_UNIT_RE = re.compile(r"\d+(?:\.\d+)?\s*(?:%|人次|位|名|人|户|份|辆|场|次|箱|个|张|天|小时|分钟|分)")

_FB_LOCK = threading.Lock()
_MEM_FEEDBACK: list[dict[str, Any]] = []
_MAX_MEM_FEEDBACK = 500


def _load_rules_config(path: Path | None = None) -> dict[str, Any]:
    p = path or RULES_PATH
    if not p.is_file():
        return {"colon_whitelist": [], "doc_type_weights": {}, "rules": [], "few_shot_examples": []}
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {"colon_whitelist": [], "doc_type_weights": {}, "rules": [], "few_shot_examples": []}
    except Exception as exc:
        log.warning("读取去 AI 味规则库失败 %s: %s", p, exc)
        return {"colon_whitelist": [], "doc_type_weights": {}, "rules": [], "few_shot_examples": []}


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


def _high_reject_rules(days: int = 30) -> set[str]:
    """返回近 N 天误报拒绝率 >= 70%（且命中 >= 3 次）的规则名集合。"""
    try:
        summary = summarize_feedback(days=days)
        return {
            str(it.get("rule") or "")
            for it in (summary.get("false_positive_candidates") or [])
            if it.get("rule")
        }
    except Exception:
        return set()


def _normalize_token(s: str) -> str:
    return re.sub(r"\s+", "", s.replace("￥", "¥").replace("块", "元"))


def _extract_facts(text: str) -> dict[str, set[str]]:
    src = text or ""
    return {
        "codes": {_normalize_token(m) for m in _PROJ_CODE_RE.findall(src)},
        "dates": {_normalize_token(m) for m in _DATE_RE.findall(src)},
        "money": {_normalize_token(m) for m in _MONEY_RE.findall(src)},
        "numbers": {_normalize_token(m) for m in _NUM_UNIT_RE.findall(src)},
    }


# 确定程度与完成状态保护（吸收自 Humanizer-zh 保真原则）
_UNCERTAINTY_RE = re.compile(r"(?:尚未确认|暂未确认|待确认|待核实|可能|或许|疑似|据称)")
_PLANNED_RE = re.compile(r"(?:计划|拟于|拟在|拟开展|预计|尚未完成|仍在开发|待开展|待推进)")
_COMPLETED_RE = re.compile(r"(?:已全部完成|已经完成|已落实|已确认|已经确认|圆满完成)")


def _verify_fact_preservation(original: str, rewritten: str) -> tuple[bool, list[str]]:
    """事实零篡改护栏：原文出现的关键编号/日期/金额/带单位数字不得丢失或被修改，且不弱化/强化确定程度。"""
    orig = _extract_facts(original)
    rew = _extract_facts(rewritten)
    reasons: list[str] = []
    labels = {
        "codes": "项目编号",
        "dates": "日期",
        "money": "金额",
        "numbers": "关键数字",
    }
    for key, label in labels.items():
        missing = sorted(orig[key] - rew[key])
        if missing:
            reasons.append(f"{label}缺失或变更: {', '.join(missing[:5])}")

    if _UNCERTAINTY_RE.search(original or "") and not _UNCERTAINTY_RE.search(rewritten or ""):
        if _COMPLETED_RE.search(rewritten or ""):
            reasons.append("确定程度被擅自强化（原文含不确定/待确认表述）")
    if _PLANNED_RE.search(original or "") and not _PLANNED_RE.search(rewritten or ""):
        if _COMPLETED_RE.search(rewritten or ""):
            reasons.append("完成状态被擅自篡改（原文含计划/拟/预计/尚未完成表述）")

    return (len(reasons) == 0), reasons


def _filter_findings_with_decision(
    findings: list[dict[str, Any]], doc_type: str, *, min_confidence: float = 0.8
) -> tuple[list[dict[str, Any]], int]:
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
    text: str,
    doc_type: str = "summary",
    *,
    use_decision: bool = False,
    apply_feedback_demotion: bool = True,
) -> dict[str, Any]:
    """基于规则库做纯本地检测，支持 7 类文书权重与高误报规则自动降权。"""
    dt = _validate_doc_type(doc_type)
    content = (text or "").strip()
    if not content:
        return {
            "doc_type": dt,
            "hanzi_count": 0,
            "issue_count": 0,
            "weighted_score": 0.0,
            "demoted_rules": [],
            "findings": [],
            "fingerprints": {"dash_per_1k": 0.0, "semicolon_per_1k": 0.0},
            "metrics": {"avg_sent_len": 0.0, "long_sent_count": 0},
        }

    cfg = _load_rules_config()
    whitelist = tuple(str(w) for w in (cfg.get("colon_whitelist") or []))
    dt_weight = float((cfg.get("doc_type_weights") or {}).get(dt, 1.0))
    rules = cfg.get("rules") or []
    demoted_set = _high_reject_rules() if apply_feedback_demotion else set()
    demoted_hit: set[str] = set()

    try:
        from . import ai_tone_corpus as _corpus

        custom_ban_rules = [
            r for r in (_corpus.load_corpus().get("custom_rules") or [])
            if isinstance(r, dict) and r.get("kind") == "ban" and r.get("enabled")
        ]
    except Exception as exc:  # noqa: BLE001 - 语料库异常不影响基础检测
        log.debug("读取自定义禁用规则跳过：%s", exc)
        custom_ban_rules = []

    compiled_custom_bans: list[tuple[str, re.Pattern[str], float, str]] = []
    for cr in custom_ban_rules:
        allowed_types = cr.get("doc_types")
        if allowed_types and dt not in allowed_types:
            continue
        cr_name = str(cr.get("name") or cr.get("id") or "自定义禁用词").strip()
        cr_pattern = str(cr.get("pattern") or "")
        if not cr_name or not cr_pattern or len(cr_pattern) > 200:
            continue
        try:
            cr_compiled = re.compile(cr_pattern)
        except re.error as exc:
            log.warning("自定义禁用规则正则非法 (%s): %s", cr_name, exc)
            continue
        try:
            cr_weight = float(cr.get("weight", 1.0)) * dt_weight
        except (TypeError, ValueError):
            cr_weight = dt_weight
        compiled_custom_bans.append((cr_name, cr_compiled, cr_weight, str(cr.get("advice") or "")))

    lines = content.splitlines()
    findings: list[dict[str, Any]] = []
    weighted_score = 0.0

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
            allowed_types = rule.get("doc_types")
            if allowed_types and dt not in allowed_types:
                continue
            if not rname or not pattern or level == "X":
                continue
            if rname in demoted_set:
                try:
                    if re.search(pattern, stripped):
                        demoted_hit.add(rname)
                except re.error:
                    pass
                continue
            r_weight = float(rule.get("weight", 1.0)) * dt_weight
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
                        "weight": round(r_weight, 2),
                        "line": line_no,
                        "excerpt": excerpt,
                        "advice": advice,
                    })
                    weighted_score += r_weight
            except re.error as exc:
                log.warning("去 AI 味规则正则非法 (%s): %s", rname, exc)

        for cr_name, cr_compiled, cr_weight, cr_advice in compiled_custom_bans:
            for m in cr_compiled.finditer(stripped):
                start = max(0, m.start() - 6)
                end = min(len(stripped), m.end() + 18)
                findings.append({
                    "rule": cr_name,
                    "level": "B",
                    "weight": round(cr_weight, 2),
                    "line": line_no,
                    "excerpt": stripped[start:end],
                    "advice": cr_advice,
                })
                weighted_score += cr_weight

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
        "weighted_score": round(weighted_score, 2),
        "demoted_rules": sorted(demoted_hit),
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
            "avg_sent_len": round(sum(sent_lens) / len(sent_lens), 2) if sent_lens else 0.0,
            "long_sent_count": sum(1 for n in sent_lens if n > 35),
        },
    }


def rewrite_ai_tone(
    text: str,
    doc_type: str = "summary",
    findings: list[dict[str, Any]] | None = None,
    *,
    enforce_facts: bool = True,
) -> dict[str, Any]:
    """最小去 AI 味改写 + 事实零篡改护栏（破坏事实时自动回退原文）。"""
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
    corpus: dict[str, Any] = {}
    dynamic_examples: list[dict[str, Any]] = []
    try:
        from . import ai_tone_corpus as _corpus

        corpus = _corpus.load_corpus()
        dynamic_examples = _corpus.select_dynamic_examples(original, dt, top_k=4)
    except Exception as exc:  # noqa: BLE001 - 语料库异常降级为静态样例
        log.debug("读取动态语料样例跳过：%s", exc)

    example_pairs: list[tuple[str, str]] = []
    for ex in dynamic_examples:
        if isinstance(ex, dict) and ex.get("before") and ex.get("after"):
            example_pairs.append((str(ex["before"]), str(ex["after"])))
        if len(example_pairs) >= 4:
            break
    if len(example_pairs) < 4:
        for ex in ex_list:
            if len(example_pairs) >= 4:
                break
            if isinstance(ex, dict) and ex.get("before") and ex.get("after"):
                pair = (str(ex["before"]), str(ex["after"]))
                if pair not in example_pairs:
                    example_pairs.append(pair)
    example_pairs = example_pairs[:4]

    ex_block = ""
    if example_pairs:
        ex_lines = [f"  改前：{b}\n  改后：{a}" for b, a in example_pairs]
        ex_block = "\n参考改写风格（改前 → 改后）：\n" + "\n".join(ex_lines) + "\n"

    prefer_lines: list[str] = []
    for cr in corpus.get("custom_rules") or []:
        if not isinstance(cr, dict):
            continue
        if cr.get("kind") != "prefer" or not cr.get("enabled"):
            continue
        allowed_types = cr.get("doc_types")
        if allowed_types and dt not in allowed_types:
            continue
        pat = str(cr.get("pattern") or "").strip()
        adv = str(cr.get("advice") or "").strip()
        if pat or adv:
            line = f"- 偏好表达：{pat}"
            if adv:
                line += f"（{adv}）"
            prefer_lines.append(line)

    style_lines: list[str] = []
    profiles = [
        p for p in (corpus.get("style_profiles") or [])
        if isinstance(p, dict) and p.get("doc_type") == dt
    ]
    if profiles:
        latest = sorted(profiles, key=lambda p: str(p.get("created_at") or ""))[-1]
        avg_len = latest.get("avg_sent_len")
        verbs = latest.get("preferred_verbs") or []
        line = f"- 均句长约 {avg_len} 字"
        if verbs:
            line += f"，高频动词：{'、'.join(str(v) for v in verbs[:8])}"
        style_lines.append(line)
        notes = str(latest.get("structure_notes") or "").strip()
        if notes:
            style_lines.append(f"- 结构概要：{notes}")

    aux_parts: list[str] = []
    if prefer_lines:
        aux_parts.append("用户偏好表达（自然融入，不改变事实）：\n" + "\n".join(prefer_lines[:10]))
    if style_lines:
        aux_parts.append("优秀范文风格画像：\n" + "\n".join(style_lines))
    aux_block = ("\n" + "\n".join(aux_parts) + "\n") if aux_parts else ""

    doc_label = DOC_TYPE_LABELS[dt]
    prompt = f"""你是一位资深社工督导兼文字编辑。请对下面这篇【{doc_label}】做「最小去 AI 味改写」。

硬性约束（按优先级执行）：
1. 保留全部事实与确定程度：必须完整保留原文的数字、金额、日期、项目编号、人名、地点、服务对象信息及社工专业术语；同时保留否定、条件、归因、范围和完成状态（「可能」不得改成「确定」，「计划/拟/预计」不得改成「已完成」，「尚未确认」不得删去）。
2. 严禁编造细节：原文没有提供的人数、金额、时间、居民原话或成效，一律不得为了显得具体而自行补充；没有细节时可以直接删除空话并保持概括。
3. 尊重文体与结构：保留原文的公文结构与「一、二、三」等小标题，不得擅自删减段落、口语化正式术语或打乱结构。
4. 最小修改：下列检查点只是线索而非词语黑名单；本来通顺、准确的句子直接原样保留，不要为了体现改动而强行重写。
5. 直接输出改写后的完整正文，不要加任何开场白、解释、命中清单或总结。
{ex_block}{aux_block}
检测出的问题：
{issue_lines}

原文：
{original}
"""
    candidate = _chat(prompt).strip()
    guardrail_reverted = False
    reverted_reasons: list[str] = []
    if not candidate:
        rewritten = original
        guardrail_reverted = True
        reverted_reasons = ["上游模型返回空内容"]
    elif enforce_facts:
        ok, reasons = _verify_fact_preservation(original, candidate)
        if not ok:
            rewritten = original
            guardrail_reverted = True
            reverted_reasons = reasons
        else:
            rewritten = candidate
    else:
        rewritten = candidate

    after_report = detect_ai_tone(rewritten, dt)
    return {
        "doc_type": dt,
        "original": original,
        "rewritten": rewritten,
        "guardrail_reverted": guardrail_reverted,
        "reverted_reasons": reverted_reasons,
        "before_report": before_report,
        "after_report": after_report,
    }


def harvest_wps_diff_candidates(
    old_docx_bytes: bytes,
    new_docx_bytes: bytes,
    doc_type: str = "brief",
) -> list[dict[str, Any]]:
    """对比 WPS 回传前后 .docx 段落差异，将事实未变的改写对作为待审样例入库。"""
    try:
        import difflib
        import io

        from docx import Document

        if not old_docx_bytes or not new_docx_bytes:
            return []
        old_doc = Document(io.BytesIO(old_docx_bytes))
        new_doc = Document(io.BytesIO(new_docx_bytes))
        old_paras = [p.text.strip() for p in old_doc.paragraphs if (p.text or "").strip()]
        new_paras = [p.text.strip() for p in new_doc.paragraphs if (p.text or "").strip()]

        matcher = difflib.SequenceMatcher(None, old_paras, new_paras)
        from . import ai_tone_corpus as _corpus

        added: list[dict[str, Any]] = []
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag != "replace":
                continue
            for old_p, new_p in zip(old_paras[i1:i2], new_paras[j1:j2]):
                if old_p == new_p:
                    continue
                if not (15 <= len(old_p) <= 300 and 15 <= len(new_p) <= 300):
                    continue
                ok, _reasons = _verify_fact_preservation(old_p, new_p)
                if not ok:
                    continue
                item = _corpus.add_example(
                    doc_type=doc_type,
                    before=old_p,
                    after=new_p,
                    source="wps_diff",
                    status="pending",
                )
                added.append(item)
                if len(added) >= 5:
                    return added
        return added
    except Exception as exc:  # noqa: BLE001 - 采集失败不得影响主线
        log.debug("WPS 差异语料采集跳过：%s", exc)
        return []


def polish_generated_fields(
    generated: dict[str, Any],
    doc_type: str = "summary",
) -> tuple[dict[str, Any], dict[str, Any]]:
    """生成落盘前轻度去 AI 味后处理：仅处理命中规则的长文本字段，异常静默回退原文。"""
    if not is_ai_tone_enabled():
        return generated, {"checked": 0, "rewritten": 0, "reverted": 0, "errors": 0, "skipped_disabled": True}
    stats = {"checked": 0, "rewritten": 0, "reverted": 0, "errors": 0}
    if not isinstance(generated, dict):
        return generated, stats
    out = dict(generated)
    for key, val in generated.items():
        if not isinstance(val, str) or len(val.strip()) < 20:
            continue
        stats["checked"] += 1
        try:
            rep = detect_ai_tone(val, doc_type)
            if rep["issue_count"] <= 0:
                continue
            res = rewrite_ai_tone(val, doc_type, rep["findings"], enforce_facts=True)
            if res["guardrail_reverted"]:
                stats["reverted"] += 1
            elif res["rewritten"] and res["rewritten"] != val.strip():
                out[key] = res["rewritten"]
                stats["rewritten"] += 1
        except Exception as exc:  # noqa: BLE001 - 后处理绝不阻断出件
            log.warning("生成字段去 AI 味降级跳过 (%s): %s", key, exc)
            stats["errors"] += 1
    return out, stats


def rewrite_docx_in_place(
    src_path: str | Path,
    doc_type: str = "summary",
    *,
    backup: bool = True,
    enforce_facts: bool = True,
    only_hit_paragraphs: bool = True,
) -> dict[str, Any]:
    """对 .docx 文件原位去 AI 味改写，完整保留图片、页眉页脚、表格边框与首 run 字体格式。"""
    from docx import Document
    from .fill import _rewrite_para, _run_has_object

    path = Path(src_path)
    if not path.is_file() or path.suffix.lower() != ".docx":
        raise ValueError(f"仅支持存在的 .docx 文件：{path}")
    dt = _validate_doc_type(doc_type)

    if backup:
        try:
            import shutil
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak"))
        except Exception as exc:  # noqa: BLE001
            log.warning("ai_tone 备份跳过 (%s): %s", path.name, exc)

    doc = Document(str(path))
    paras_scanned = 0
    paras_rewritten = 0
    paras_reverted = 0

    def _process_para(para) -> None:
        nonlocal paras_scanned, paras_rewritten, paras_reverted
        text = (para.text or "").strip()
        if len(text) < 12:
            return
        # 若整段全是图片/对象且无文本，跳过
        if para.runs and all(_run_has_object(r) for r in para.runs):
            return
        paras_scanned += 1
        rep = detect_ai_tone(text, dt)
        if only_hit_paragraphs and rep["issue_count"] <= 0:
            return
        res = rewrite_ai_tone(text, dt, rep["findings"], enforce_facts=enforce_facts)
        if res["guardrail_reverted"]:
            paras_reverted += 1
            return
        new_text = res["rewritten"]
        if new_text and new_text != text:
            _rewrite_para(para, new_text)
            paras_rewritten += 1

    for para in doc.paragraphs:
        _process_para(para)

    # 按物理 w:tc 遍历表格，避免合并单元格重复改写
    seen_tc: set[int] = set()
    for table in doc.tables:
        for row in table.rows:
            for tc in row._tr.findall("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}tc"):
                if id(tc) in seen_tc:
                    continue
                seen_tc.add(id(tc))
                from docx.table import _Cell
                cell = _Cell(tc, table)
                for para in cell.paragraphs:
                    _process_para(para)

    tmp_path = path.with_suffix(".docx.aitone.tmp")
    doc.save(str(tmp_path))
    tmp_path.replace(path)

    return {
        "path": str(path),
        "doc_type": dt,
        "paragraphs_scanned": paras_scanned,
        "paragraphs_rewritten": paras_rewritten,
        "paragraphs_reverted": paras_reverted,
    }


# --------------------------------------------------------------------------
# 受控进化反馈采集与统计（复用 PostgreSQL ai_tone_feedback + 联动 user_copilot_skills）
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
    user_id: int | None = None,
) -> None:
    """记录社工采纳/保留选择，写入 ai_tone_feedback 并联动个人 Copilot Skill 自进化。"""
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
    else:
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

    # 联动用户隔离 Skill 自进化（失败静默不阻断反馈主链路）
    if user_id:
        try:
            from .copilot import user_skills as _usk
            hint = (
                f"文书({rec['doc_type']})偏好保留原文风格（规则:{','.join(rec['rules'][:3])}）"
                if rec["choice"] == "original"
                else f"文书({rec['doc_type']})认可去 AI 味精简改写"
            )
            _usk.evolve_user_skill_after_turn(
                int(user_id),
                user_message=hint,
                assistant_reply=f"ai_tone_feedback:{rec['choice']}",
                tool_calls=[],
                use_llm=False,
            )
        except Exception as exc:  # noqa: BLE001
            log.debug("ai_tone 联动 user_skills 跳过：%s", exc)


def summarize_feedback(days: int = 30) -> dict[str, Any]:
    """汇总去 AI 味采纳率与高误报候选规则。"""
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
