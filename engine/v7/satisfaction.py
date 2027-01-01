"""v7 满意度测评统计、05 汇总表渲染与扫描件（签到表 / 满意度调查表）识别引擎。

核心能力：
1. 完整迁移 v6 满意度统计口径（五档等第、分数段、5 维度均分、多选收获、主观意见摘要、Top 8 明细）；
2. 优先填充套系 `满意度测评汇总表.docx` 模板，缺失时自动回退至程序化 A4 Word 版式；
3. 支持纯图像 1-bit 扫描 PDF / 照片：
   - 首页 OCR 文本提取 `extract_pdf_page1_ocr`（优先内嵌文本层，不足时 RapidOCR）；
   - 签到表人数识别 `scan_signin_bytes`（纠偏 + 表格网格去线 + 姓名列墨迹判定，无网格回退 OCR）；
   - 满意度调查表识别 `scan_satisfaction_bytes`（优先 5 题打勾 OMR 0-LLM；若为空则仅裁切底部
     「总计：___ 分」去隐私条带，每批 ≤16 张拼图交 OpenAI 兼容 VLM 识别，失效/未配置降级本地 OCR）；
4. 单一真相源落库：`extra_facts["satisfaction_entries"]` + `questionnaire_count` / `satisfaction_score`
   + `satisfaction_summary` 交付物（遵循 `source='wps_edited'` 精修保护锁）。
"""
from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import tempfile
import urllib.request
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

from engine import fill as _fill
from engine import llm_client as _llm_client
from engine import suites
from engine.url_guard import read_response_bounded, safe_urlopen
from . import blob_store as _blobs
from . import local_ocr as _local_ocr
from . import repo as _repo

log = logging.getLogger("socialwork.v7.satisfaction")

SATISFACTION_SUMMARY_KEY = "satisfaction_summary"
SATISFACTION_SUMMARY_FILENAME = "05-满意度测评汇总表.docx"
SATISFACTION_RAW_KEY = "satisfaction_raw"
SIGNIN_KEY = "signin"

DIMENSIONS: tuple[str, ...] = ("活动主题", "活动环节", "时间安排", "现场氛围", "人员态度")
DIMENSION_FULL = 20.0
SURVEY_GAINS: tuple[str, ...] = (
    "放松心情，开心快乐",
    "认识新朋友/新邻居",
    "了解社区政策/服务信息",
    "学知识/长技能",
    "参与了社区发展建设",
)
SCORE_BANDS: tuple[tuple[str, int, int], ...] = (
    ("<60", 0, 60),
    ("60-69", 60, 70),
    ("70-79", 70, 80),
    ("80-89", 80, 90),
    ("90-100", 90, 101),
)
GRADE_BANDS: tuple[tuple[str, int], ...] = (
    ("优秀", 90),
    ("良好", 80),
    ("一般", 70),
    ("合格", 60),
    ("不合格", 0),
)
SATISFIED_SCORE = 80
SCORE_COLS: tuple[int, ...] = (20, 17, 15, 8, 1)
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
_SIGNIN_COUNT_RE = re.compile(r"签到人数\s*[:：]\s*(\d{1,4})")
_NUM_0_100_RE = re.compile(r"\b(\d{1,3})\b")


class SatisfactionWpsLockError(ValueError):
    """尝试覆盖处于 wps_edited 精修锁状态的满意度汇总表但未显式传 force=True。"""

    def __init__(self, message: str, *, current_asset_id: str | None, current_sha256: str) -> None:
        super().__init__(message)
        self.current_asset_id = current_asset_id
        self.current_sha256 = current_sha256


def _mask_pii(text: str) -> str:
    if not text:
        return ""
    try:
        from .inbox_pipeline import mask_high_risk_pii

        return mask_high_risk_pii(text)
    except Exception:
        return text


def _snapshot_of(facts: dict[str, Any]) -> dict[str, Any]:
    return {
        "occurred_date": str(facts.get("occurred_date") or ""),
        "location": str(facts.get("location") or ""),
        "actual_count": facts.get("actual_count"),
        "expected_count": facts.get("expected_count"),
        "questionnaire_count": facts.get("questionnaire_count"),
        "settled_amount": facts.get("settled_amount"),
    }


# --------------------------------------------------------------------------
# A. 满意度统计口径（迁移自 v6 engine/satisfaction.py）
# --------------------------------------------------------------------------

def grade(average: float | None) -> str:
    if average is None:
        return ""
    if average >= 90:
        return "优秀"
    if average >= 80:
        return "良好"
    if average >= 70:
        return "一般"
    if average >= 60:
        return "合格"
    return "不合格"


def _score_of(entry: dict[str, Any]) -> float | None:
    if entry.get("blank"):
        return None
    value = entry.get("score")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    if math.isnan(val) or math.isinf(val) or val < 0 or val > 100:
        return None
    return val


def _satisfied(entry: dict[str, Any], score: float) -> bool:
    sat = entry.get("satisfied")
    if isinstance(sat, bool):
        return sat
    return score >= SATISFIED_SCORE


def _score_bands(scores: list[float]) -> list[dict[str, Any]]:
    total = len(scores) or 1
    out: list[dict[str, Any]] = []
    for label, low, high in SCORE_BANDS:
        n = sum(1 for s in scores if low <= s < high)
        out.append({"标签": label, "份数": n, "占比": n / total})
    return out


def _grade_counts(scores: list[float]) -> list[dict[str, Any]]:
    total = len(scores) or 1
    counts = {label: 0 for label, _ in GRADE_BANDS}
    for s in scores:
        for label, low in GRADE_BANDS:
            if s >= low:
                counts[label] += 1
                break
    return [{"标签": label, "份数": counts[label], "占比": counts[label] / total} for label, _ in GRADE_BANDS]


def _median(scores: list[float]) -> float | None:
    if not scores:
        return None
    ordered = sorted(scores)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return round((ordered[mid - 1] + ordered[mid]) / 2, 2)


def _stdev(scores: list[float]) -> float | None:
    if len(scores) < 2:
        return None
    mean = sum(scores) / len(scores)
    return round((sum((s - mean) ** 2 for s in scores) / len(scores)) ** 0.5, 2)


def _gain_counts(valid: list[tuple[dict[str, Any], float]]) -> list[list[Any]]:
    total = len(valid) or 1
    rows: list[list[Any]] = []
    for label in SURVEY_GAINS:
        picked = sum(
            1
            for entry, _ in valid
            if any(str(g).strip() == label for g in (entry.get("gains") or []))
        )
        rows.append([label, round(picked / total * 100, 1), picked])
    return rows


def _satisfied_basis(valid: list[tuple[dict[str, Any], float]]) -> str:
    explicit = sum(1 for entry, _ in valid if isinstance(entry.get("satisfied"), bool))
    if explicit == len(valid) and all(entry.get("satisfied") is True for entry, _ in valid):
        return f"分数≥{SATISFIED_SCORE} 视同满意（{len(valid)} 份）"
    if explicit == len(valid):
        return f"按「三题满意」勾选（{len(valid)} 份）"
    if explicit == 0:
        return f"分数≥{SATISFIED_SCORE} 视同满意（{len(valid)} 份）"
    return f"勾选 {explicit} 份 + 分数≥{SATISFIED_SCORE} 推定 {len(valid) - explicit} 份"


def _dim_averages(valid: list[tuple[dict[str, Any], float]]) -> tuple[list[float] | None, str]:
    buckets: list[list[float]] = [[] for _ in DIMENSIONS]
    for entry, _ in valid:
        dims = entry.get("dims")
        if isinstance(dims, dict):
            for idx, name in enumerate(DIMENSIONS):
                val = dims.get(name)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    buckets[idx].append(float(val))
        elif isinstance(dims, (list, tuple)):
            for idx, val in enumerate(dims[: len(DIMENSIONS)]):
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    buckets[idx].append(float(val))
    if all(buckets):
        return [round(sum(b) / len(b), 2) for b in buckets], "逐题统计"
    if any(buckets):
        return [round(sum(b) / len(b), 2) if b else 0.0 for b in buckets], "部分逐题"
    return None, "总分等比分摊"


def _short_file(file_name: Any) -> str:
    raw = str(file_name or "").strip()
    if not raw:
        return "—"
    if "#p" in raw:
        stem, ptag = raw.rsplit("#p", 1)
        short = Path(stem).stem
        if len(short) > 6:
            short = f"{short[:6]}…"
        return f"{short}#p{ptag}"
    name = Path(raw).stem
    if not name:
        return "—"
    return name if len(name) <= 10 else f"{name[:10]}…"


def _weakest_dim(dims: Any) -> str:
    if isinstance(dims, dict):
        pairs = [
            (str(name), float(value))
            for name, value in dims.items()
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        ]
    elif isinstance(dims, (list, tuple)):
        pairs = [
            (DIMENSIONS[idx] if idx < len(DIMENSIONS) else f"维度{idx + 1}", float(value))
            for idx, value in enumerate(dims)
            if isinstance(value, (int, float)) and not isinstance(value, bool)
        ]
    else:
        pairs = []
    if not pairs:
        return "—"
    return min(pairs, key=lambda item: item[1])[0]


def _opinion_of(entry: dict[str, Any]) -> str:
    for key in ("opinion", "opinions", "comment", "comments", "suggestion", "suggestions", "feedback", "意见", "建议"):
        raw = entry.get(key)
        if raw is None:
            continue
        if isinstance(raw, list):
            text = "；".join(str(x).strip() for x in raw if str(x).strip())
        else:
            text = str(raw).strip()
        if text and text not in ("无", "暂无", "没有", "—", "-"):
            return " ".join(text.split())
    return ""


def _short_opinion(text: str, limit: int = 18) -> str:
    if not text:
        return "—"
    return text if len(text) <= limit else f"{text[:limit]}…"


def _summarize_opinions(entries: list[dict[str, Any]], total_valid: int = 0, max_items: int = 5) -> tuple[int, str]:
    found: list[tuple[str, str]] = []
    for entry in entries:
        text = _opinion_of(entry)
        if text:
            found.append((_short_file(entry.get("file")), text))
    count = len(found)
    if not count:
        return 0, "本次回收问卷均未填写主观意见或建议。"
    grouped: dict[str, list[str]] = {}
    for src, text in found:
        grouped.setdefault(text, []).append(src)
    denom = max(total_valid, count, 1)
    pct = round(count / denom * 100)
    lines = [f"共收集有效主观意见 {count} 条（占回收问卷 {pct}%）："]
    items = list(grouped.items())
    for idx, (text, srcs) in enumerate(items[:max_items], start=1):
        tag = f"{len(srcs)} 份提及" if len(srcs) > 1 else srcs[0]
        lines.append(f"{idx}. {text}（{tag}）")
    if len(items) > max_items:
        lines.append(f"……其余 {len(items) - max_items} 类意见详见原始问卷及明细。")
    return count, "\n".join(lines)


def _rank_text(grade_bands: list[dict[str, Any]]) -> str:
    nonzero = [b for b in grade_bands if int(b.get("份数") or 0) > 0]
    if not nonzero:
        return "暂无有效评定分布数据"
    top = max(nonzero, key=lambda b: int(b.get("份数") or 0))
    return f"其中「{top['标签']}」档占比最高（{int(top['份数'])} 份，{float(top['占比']) * 100:.1f}%）"


def _num_text(value: Any) -> str:
    if value in (None, ""):
        return "—"
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:.2f}"


def detail_rows(entries: list[dict[str, Any]], limit: int = 8) -> list[dict[str, str]]:
    valid = [(entry, _score_of(entry)) for entry in entries]
    valid = [(entry, score) for entry, score in valid if score is not None]
    valid.sort(key=lambda pair: pair[1], reverse=True)
    avg = round(sum(s for _, s in valid) / len(valid), 2) if valid else None
    out: list[dict[str, str]] = []
    for entry, score in valid[:limit]:
        diff = f"{score - avg:+.2f}" if avg is not None else "—"
        out.append(
            {
                "文件": _short_file(entry.get("file")),
                "得分": _num_text(score),
                "等第": grade(score),
                "差值": diff,
                "短板": _weakest_dim(entry.get("dims")),
                "意见": _short_opinion(_opinion_of(entry)),
            }
        )
    return out


def summarize(entries: list[dict[str, Any]]) -> dict[str, Any]:
    valid_pairs = [(entry, _score_of(entry)) for entry in entries]
    valid = [(entry, score) for entry, score in valid_pairs if score is not None]
    skipped = len(entries) - len(valid)
    issues: list[str] = []
    if skipped:
        issues.append(f"{skipped} 条未录分数或为空白页，已跳过")
    if not valid:
        opinion_count, opinion_summary = _summarize_opinions(entries, 0)
        return {
            "份数": 0,
            "总得分": None,
            "平均分": None,
            "满意率": "",
            "评定等级": "",
            "issues": issues or ["没有可统计的分数"],
            "分数段": _score_bands([]),
            "定级": _grade_counts([]),
            "最高分": None,
            "最低分": None,
            "中位数": None,
            "标准差": None,
            "极差": None,
            "未录分数": skipped,
            "口径": "",
            "收获": [[label, 0.0, 0] for label in SURVEY_GAINS],
            "收获份数": 0,
            "维度": None,
            "维度口径": "—",
            "意见条数": opinion_count,
            "意见摘要": opinion_summary,
        }
    scores = [score for _, score in valid]
    total = round(sum(scores), 2)
    count = len(valid)
    average = round(total / count, 2)
    hit = sum(1 for entry, score in valid if _satisfied(entry, score))
    rate = f"{hit / count * 100:.0f}%（{hit}/{count}）"
    gains = _gain_counts(valid)
    dim_avgs, dim_note = _dim_averages(valid)
    opinion_count, opinion_summary = _summarize_opinions(entries, count)
    return {
        "份数": count,
        "总得分": total,
        "平均分": average,
        "满意率": rate,
        "评定等级": grade(average),
        "issues": issues,
        "分数段": _score_bands(scores),
        "定级": _grade_counts(scores),
        "最高分": max(scores),
        "最低分": min(scores),
        "中位数": _median(scores),
        "标准差": _stdev(scores),
        "极差": round(max(scores) - min(scores), 2),
        "未录分数": skipped,
        "口径": _satisfied_basis(valid),
        "收获": gains,
        "收获份数": sum(1 for entry, _ in valid if entry.get("gains")),
        "维度": dim_avgs,
        "维度口径": dim_note,
        "意见条数": opinion_count,
        "意见摘要": opinion_summary,
    }


def synthesize_stats_from_facts(facts: dict[str, Any]) -> dict[str, Any] | None:
    """当未录入逐份明细但事实卡已有 questionnaire_count / satisfaction_score 时合成统计口径。"""
    q_cnt = facts.get("questionnaire_count")
    avg_raw = facts.get("satisfaction_score")
    if not q_cnt or avg_raw is None:
        return None
    count = int(q_cnt)
    avg = round(float(avg_raw), 2)
    if count <= 0:
        return None
    total = round(avg * count, 2)
    scores = [avg] * count
    return {
        "份数": count,
        "总得分": total,
        "平均分": avg,
        "满意率": f"100%（{count}/{count}）" if avg >= SATISFIED_SCORE else "—",
        "评定等级": grade(avg),
        "issues": ["当前基于事实卡汇总值生成（暂无逐份明细）"],
        "分数段": _score_bands(scores),
        "定级": _grade_counts(scores),
        "最高分": avg,
        "最低分": avg,
        "中位数": avg,
        "标准差": 0.0 if count > 1 else None,
        "极差": 0.0,
        "未录分数": 0,
        "口径": "依据事实卡均分与份数汇总（无逐份明细）",
        "收获": [[label, 0.0, 0] for label in SURVEY_GAINS],
        "收获份数": 0,
        "维度": None,
        "维度口径": "总分等比分摊",
        "意见条数": 0,
        "意见摘要": "本次回收问卷均未填写主观意见或建议。",
    }


def summary_data(
    stats: dict[str, Any],
    facts: dict[str, Any],
    entries: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    empty = "—"
    data: dict[str, Any] = {
        "项目名称": facts.get("项目名称") or empty,
        "活动名称": facts.get("活动名称") or empty,
        "活动时间": facts.get("活动时间") or empty,
        "活动地点": facts.get("活动地点") or empty,
        "项目社工": facts.get("项目社工") or empty,
        "执行社工": facts.get("执行社工") or facts.get("项目社工") or empty,
        "年月日": facts.get("年月日") or facts.get("活动时间") or empty,
        "测评人数": str(stats.get("份数") or 0),
        "实际人数": facts.get("实际人数") or empty,
        "总得分": f"{stats['总得分']:g} 分" if stats.get("总得分") is not None else empty,
        "平均分": f"{stats['平均分']:.2f}" if stats.get("平均分") is not None else empty,
        "最高分": _num_text(stats.get("最高分")),
        "最低分": _num_text(stats.get("最低分")),
        "中位数": _num_text(stats.get("中位数")),
        "标准差": _num_text(stats.get("标准差")),
        "极差": _num_text(stats.get("极差")),
        "未录分数": str(stats.get("未录分数") or 0),
        "口径": stats.get("口径") or "无",
        "满意率": stats.get("满意率") or empty,
        "评定等级": stats.get("评定等级") or empty,
        "图述": _rank_text(stats.get("定级") or []),
        "平均得分": f"{stats['平均分']:.2f}" if stats.get("平均分") is not None else "",
        "回收问卷份数": f"{stats.get('份数') or 0} 份",
        "收获率": f"{stats.get('收获份数') or 0}/{stats.get('份数') or 0}",
        "收获条数": str(len(SURVEY_GAINS)),
        "收获份数": str(stats.get("收获份数") or 0),
        "意见条数": str(stats.get("意见条数") or 0),
        "意见摘要": stats.get("意见摘要") or "本次回收问卷均未填写主观意见或建议。",
    }

    cum_band = 0.0
    bands = stats.get("分数段") or _score_bands([])
    for idx in range(len(SCORE_BANDS)):
        b = bands[idx] if idx < len(bands) else {"份数": 0, "占比": 0.0}
        n = int(b.get("份数") or 0)
        pct = float(b.get("占比") or 0.0)
        cum_band += pct
        data[f"分数段_{idx}_份数"] = str(n)
        data[f"分数段_{idx}_占比"] = f"{pct * 100:.1f}%"
        data[f"分数段_{idx}_累计"] = f"{min(cum_band * 100, 100.0):.1f}%"

    cum_grade = 0.0
    grades = stats.get("定级") or _grade_counts([])
    for idx in range(len(GRADE_BANDS)):
        g = grades[idx] if idx < len(grades) else {"份数": 0, "占比": 0.0}
        n = int(g.get("份数") or 0)
        pct = float(g.get("占比") or 0.0)
        cum_grade += pct
        data[f"等第_{idx}_份数"] = str(n)
        data[f"等第_{idx}_占比"] = f"{pct * 100:.1f}%"
        data[f"等第_{idx}_累计"] = f"{min(cum_grade * 100, 100.0):.1f}%"

    dims = stats.get("维度")
    dim_note = stats.get("维度口径") or "总分等比分摊"
    avg = stats.get("平均分")
    for idx in range(len(DIMENSIONS)):
        if dims and idx < len(dims):
            val: float | None = float(dims[idx])
        elif avg is not None:
            val = round(float(avg) / 100.0 * DIMENSION_FULL, 2)
        else:
            val = None
        if val is None:
            data[f"维度_{idx}_均分"] = empty
            data[f"维度_{idx}_得分率"] = empty
        else:
            data[f"维度_{idx}_均分"] = f"{val:.2f}"
            data[f"维度_{idx}_得分率"] = f"{val / DIMENSION_FULL * 100:.1f}%"
        data[f"维度_{idx}_备注"] = dim_note if val is not None else empty

    gains = stats.get("收获") or [[label, 0.0, 0] for label in SURVEY_GAINS]
    for idx in range(len(SURVEY_GAINS)):
        row = gains[idx] if idx < len(gains) else [SURVEY_GAINS[idx], 0.0, 0]
        data[f"收获_{idx}_份数"] = str(int(row[2]))
        data[f"收获_{idx}_占比"] = f"{float(row[1]):.1f}%"

    rows = detail_rows(entries or [], limit=8)
    for index in range(1, 9):
        row = rows[index - 1] if index <= len(rows) else {}
        for field in ("文件", "得分", "等第", "差值", "短板", "意见"):
            data[f"明细{index}{field}"] = row.get(field) or empty
    valid_count = int(stats.get("份数") or 0)
    if not entries and valid_count > 0:
        data["明细提示"] = f"注：共 {valid_count} 份有效问卷（当前依据事实卡汇总值生成，待补充逐份明细）。"
    elif valid_count > 8:
        data["明细提示"] = f"注：共 {valid_count} 份有效问卷，此处按得分降序展示前 8 份，完整数据见接口明细。"
    else:
        data["明细提示"] = f"注：共 {valid_count} 份有效问卷，已按得分从高到低全部列出。"
    return data


def _resolve_summary_template(
    suite_name: str,
    template_resolver: Callable[[str, str], Path] | None = None,
) -> Path | None:
    profile = suites.suite_unit_profile(suite_name, unit_kind="activity")
    spec = next((s for s in (profile.get("deliverables") or []) if s.get("key") == SATISFACTION_SUMMARY_KEY), None)
    tpl_filename = str((spec or {}).get("template") or "满意度测评汇总表.docx").strip() or "满意度测评汇总表.docx"
    if template_resolver is not None:
        p = template_resolver(suite_name, tpl_filename)
        return Path(p) if p and Path(p).is_file() else None
    try:
        cand = suites.find_template(Path(tpl_filename).stem, suite=suite_name)
        return cand if cand and cand.is_file() else None
    except Exception:
        return None


def _build_summary_docx_fallback(
    stats: dict[str, Any],
    facts: dict[str, Any],
    entries: list[dict[str, Any]] | None = None,
) -> bytes:
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm

    d = summary_data(stats, facts, entries)
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p.add_run("服务对象满意度测评汇总表").bold = True
    p2 = doc.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p2.add_run(f"{d['项目名称']} — {d['活动名称']}")

    doc.add_paragraph("一、基本信息")
    t0 = doc.add_table(rows=2, cols=4)
    t0.style = "Table Grid"
    t0.rows[0].cells[0].text, t0.rows[0].cells[1].text = "活动时间", str(d["活动时间"])
    t0.rows[0].cells[2].text, t0.rows[0].cells[3].text = "活动地点", str(d["活动地点"])
    t0.rows[1].cells[0].text, t0.rows[1].cells[1].text = "执行社工", str(d["执行社工"])
    t0.rows[1].cells[2].text, t0.rows[1].cells[3].text = "参与 / 回收", f"实际 {d['实际人数']} 人 / 回收 {d['测评人数']} 份"

    doc.add_paragraph("二、核心测评指标")
    t1 = doc.add_table(rows=2, cols=5)
    t1.style = "Table Grid"
    for ci, h in enumerate(("回收有效问卷", "总得分", "平均分（满分100）", "满意率", "评定等级")):
        t1.rows[0].cells[ci].text = h
    for ci, v in enumerate((f"{d['测评人数']} 份", d["总得分"], d["平均分"], d["满意率"], d["评定等级"])):
        t1.rows[1].cells[ci].text = str(v)

    doc.add_paragraph("三、分数段与评定等第分布")
    t2 = doc.add_table(rows=6, cols=4)
    t2.style = "Table Grid"
    for ci, h in enumerate(("分数段", "份数", "占比", "累计占比")):
        t2.rows[0].cells[ci].text = h
    for idx, (label, _lo, _hi) in enumerate(SCORE_BANDS):
        t2.rows[idx + 1].cells[0].text = label
        t2.rows[idx + 1].cells[1].text = d[f"分数段_{idx}_份数"]
        t2.rows[idx + 1].cells[2].text = d[f"分数段_{idx}_占比"]
        t2.rows[idx + 1].cells[3].text = d[f"分数段_{idx}_累计"]

    doc.add_paragraph("四、问卷分数明细")
    doc.add_paragraph(d["明细提示"])
    t3 = doc.add_table(rows=9, cols=6)
    t3.style = "Table Grid"
    for ci, h in enumerate(("序号", "问卷编号", "得分", "等第", "较均值差", "最低维度")):
        t3.rows[0].cells[ci].text = h
    for idx in range(1, 9):
        t3.rows[idx].cells[0].text = str(idx)
        t3.rows[idx].cells[1].text = d[f"明细{idx}文件"]
        t3.rows[idx].cells[2].text = d[f"明细{idx}得分"]
        t3.rows[idx].cells[3].text = d[f"明细{idx}等第"]
        t3.rows[idx].cells[4].text = d[f"明细{idx}差值"]
        t3.rows[idx].cells[5].text = d[f"明细{idx}短板"]

    doc.add_paragraph("五、测评结论")
    doc.add_paragraph(
        f"本次活动共回收有效问卷 {d['测评人数']} 份，总得分 {d['总得分']}，平均分 {d['平均分']} 分，"
        f"评定等级为【{d['评定等级']}】；{d['图述']}。"
    )
    doc.add_paragraph(f"日期：{d['年月日']}")

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def render_summary_docx(
    stats: dict[str, Any],
    fill_facts: dict[str, Any],
    entries: list[dict[str, Any]] | None = None,
    *,
    suite_name: str = suites.DEFAULT_SUITE_NAME,
    template_resolver: Callable[[str, str], Path] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    data = summary_data(stats, fill_facts, entries)
    tpl_path = _resolve_summary_template(suite_name, template_resolver=template_resolver)
    if tpl_path is not None and tpl_path.is_file():
        fd, tmp_name = tempfile.mkstemp(prefix="sw-v7-sat-", suffix=".docx")
        os.close(fd)
        out_path = Path(tmp_name)
        try:
            res = _fill.render_docx(tpl_path, out_path, data)
            return out_path.read_bytes(), {"template": tpl_path.name, "render_stats": res}
        except Exception as exc:
            log.warning("满意度汇总表模板渲染失败 (%s)，回退程序化生成: %s", tpl_path, exc)
        finally:
            out_path.unlink(missing_ok=True)
    return _build_summary_docx_fallback(stats, fill_facts, entries), {"template": "builtin:满意度测评汇总表.docx"}


# --------------------------------------------------------------------------
# B. 扫描 PDF / 图片识别（签到人数 + 满意度 OMR / 手写总分 VLM 拼图）
# --------------------------------------------------------------------------

def _load_scan_modules():
    import cv2
    import numpy as np

    return cv2, np


def _iter_scan_pages(data: bytes, filename: str = "scan.pdf", *, dpi: int = 200) -> list[Any]:
    cv2, np = _load_scan_modules()
    ext = Path(str(filename or "")).suffix.lower()
    pages: list[Any] = []
    if ext == ".pdf" or data[:5] == b"%PDF-":
        import pymupdf

        doc = pymupdf.open(stream=data, filetype="pdf")
        try:
            for page in doc:
                pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width).copy()
                pages.append(arr)
        finally:
            doc.close()
        return pages

    buf = np.frombuffer(data, dtype=np.uint8)
    img = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
    if img is not None:
        pages.append(img)
    return pages


def _deskew_gray(img: Any) -> tuple[Any, Any]:
    cv2, np = _load_scan_modules()
    _, bw = cv2.threshold(img, 200, 255, cv2.THRESH_BINARY_INV)
    h, w = bw.shape
    scale = 4 if max(h, w) >= 1600 else 2
    small = cv2.resize(bw, (max(1, w // scale), max(1, h // scale)), interpolation=cv2.INTER_AREA)
    sh, sw = small.shape
    best_angle, best_score = 0.0, -1.0
    for ang in np.linspace(-3.0, 3.0, 31):
        mat = cv2.getRotationMatrix2D((sw / 2, sh / 2), float(ang), 1.0)
        rot = cv2.warpAffine(small, mat, (sw, sh), flags=cv2.INTER_NEAREST)
        score = float(np.var(np.sum(rot > 127, axis=1).astype(np.float64)))
        if score > best_score:
            best_score, best_angle = score, float(ang)
    if abs(best_angle) < 0.05:
        return img, bw
    mat = cv2.getRotationMatrix2D((w / 2, h / 2), best_angle, 1.0)
    return (
        cv2.warpAffine(img, mat, (w, h), borderValue=255),
        cv2.warpAffine(bw, mat, (w, h), flags=cv2.INTER_NEAREST),
    )


def _cluster_coords(arr: Any, gap: int = 12) -> list[int]:
    if len(arr) == 0:
        return []
    groups: list[list[int]] = [[int(arr[0])]]
    for v in arr[1:]:
        iv = int(v)
        if iv - groups[-1][-1] <= gap:
            groups[-1].append(iv)
        else:
            groups.append([iv])
    return [int(sum(g) / len(g)) for g in groups]


def _find_table_grid(bw_inv: Any) -> tuple[list[int], list[int], Any, Any]:
    cv2, np = _load_scan_modules()
    h, w = bw_inv.shape
    dil = cv2.dilate(bw_inv, np.ones((3, 3), np.uint8), iterations=1)
    hlines = cv2.morphologyEx(dil, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(10, w // 8), 1)))
    vlines = cv2.morphologyEx(dil, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (1, max(10, h // 18))))
    ys = np.where(np.sum(hlines > 0, axis=1) > w * 0.25)[0]
    xs = np.where(np.sum(vlines > 0, axis=0) > h * 0.12)[0]
    return _cluster_coords(ys, 12), _cluster_coords(xs, 12), hlines, vlines


def extract_pdf_page1_ocr(
    data: bytes,
    filename: str = "doc.pdf",
    *,
    ocr_fn: Callable[[bytes], str] | None = None,
) -> str:
    """提取 PDF 第 1 页文本：优先内嵌文本层，不足 10 字时 150dpi 渲染并调本地 OCR。"""
    if not data:
        return ""
    try:
        import pymupdf

        doc = pymupdf.open(stream=data, filetype="pdf")
    except Exception as exc:
        log.debug("打开 PDF 提取首页文本失败 (%s): %s", filename, exc)
        return ""
    try:
        if len(doc) == 0:
            return ""
        page = doc[0]
        embedded = str(page.get_text("text") or "").strip()
        if len(embedded) >= 10:
            return embedded
        pix = page.get_pixmap(dpi=150)
        png = pix.tobytes("png")
    except Exception as exc:
        log.debug("渲染 PDF 首页失败 (%s): %s", filename, exc)
        return ""
    finally:
        doc.close()

    do_ocr = ocr_fn or (lambda b: _local_ocr.recognize_image_bytes(b, filename=f"{Path(filename).stem}_p1.png"))
    try:
        return str(do_ocr(png) or "").strip()
    except Exception as exc:
        log.debug("PDF 首页 OCR 失败 (%s): %s", filename, exc)
        return ""


def _image_bytes_ocr(data: bytes, filename: str, ocr_fn: Callable[[bytes], str] | None = None) -> str:
    ext = Path(str(filename or "")).suffix.lower()
    if ext == ".pdf" or data[:5] == b"%PDF-":
        return extract_pdf_page1_ocr(data, filename, ocr_fn=ocr_fn)
    do_ocr = ocr_fn or (lambda b: _local_ocr.recognize_image_bytes(b, filename=filename))
    try:
        return str(do_ocr(data) or "").strip()
    except Exception:
        return ""


def scan_signin_bytes(
    data: bytes,
    filename: str = "signin.pdf",
    *,
    ocr_fn: Callable[[bytes], str] | None = None,
) -> dict[str, Any]:
    """识别签到表扫描件（PDF 或照片）的累计签到人数。"""
    cv2, np = _load_scan_modules()
    raw_page1_ocr = _image_bytes_ocr(data, filename, ocr_fn=ocr_fn)
    masked_ocr = _mask_pii(raw_page1_ocr)

    pages = _iter_scan_pages(data, filename, dpi=200)
    per_page: list[int] = []
    grid_ok = False

    for gray in pages:
        h, _w = gray.shape
        _g_rot, bw = _deskew_gray(gray)
        ry, cx, hlines, vlines = _find_table_grid(bw)
        table_ys = [y for y in ry if y > int(h * 0.17)]
        if len(cx) < 4 or len(table_ys) < 3:
            per_page.append(0)
            continue
        grid_ok = True
        clean = bw.copy()
        clean[cv2.dilate(hlines, np.ones((7, 7), np.uint8)) > 0] = 0
        clean[cv2.dilate(vlines, np.ones((7, 7), np.uint8)) > 0] = 0

        filled = 0
        x0, x1 = cx[1] + 8, cx[2] - 8
        if x1 <= x0:
            per_page.append(0)
            continue
        for ri in range(1, len(table_ys) - 1):
            y0, y1 = table_ys[ri], table_ys[ri + 1]
            if y1 - y0 < 30:
                continue
            pad_y = max(5, int((y1 - y0) * 0.12))
            roi = clean[y0 + pad_y : y1 - pad_y, x0:x1]
            if roi.size == 0:
                continue
            name_ink = int(np.sum(roi > 0))
            thresh = max(280, int(roi.size * 0.02))
            if name_ink >= thresh:
                filled += 1
        per_page.append(filled)

    if grid_ok and sum(per_page) > 0:
        return {
            "page_count": len(pages),
            "per_page_counts": per_page,
            "detected_count": int(sum(per_page)),
            "method": "grid_ink",
            "page1_ocr": masked_ocr,
        }

    # 无网格兜底：匹配「签到人数：XX」或统计非空序号
    fallback_count = 0
    m = _SIGNIN_COUNT_RE.search(raw_page1_ocr)
    if m:
        fallback_count = int(m.group(1))
    return {
        "page_count": len(pages),
        "per_page_counts": per_page,
        "detected_count": fallback_count,
        "method": "ocr_fallback",
        "page1_ocr": masked_ocr,
    }


def _make_total_strip_sheet(strips: list[tuple[int, Any]]) -> bytes:
    """将最多 16 个已去隐私的「总计：___ 分」条带拼成 2 列带 Pxx 角标的 PNG 拼图。"""
    from PIL import Image, ImageDraw

    cell_w, cell_h = 460, 140
    cols = 2
    rows = max(1, math.ceil(len(strips) / cols))
    sheet = Image.new("RGB", (cols * cell_w + 20, rows * cell_h + 20), (255, 255, 255))
    draw = ImageDraw.Draw(sheet)
    for idx, (pno, arr) in enumerate(strips):
        r, c = divmod(idx, cols)
        x0, y0 = 10 + c * cell_w, 10 + r * cell_h
        im = Image.fromarray(arr).convert("RGB")
        im.thumbnail((cell_w - 80, cell_h - 10), Image.Resampling.LANCZOS)
        sheet.paste(im, (x0 + 70, y0 + (cell_h - im.height) // 2))
        draw.rectangle([x0 + 2, y0 + 2, x0 + 64, y0 + 36], fill=(20, 30, 50))
        draw.text((x0 + 10, y0 + 12), f"P{pno:02d}", fill=(255, 255, 255))
        draw.rectangle([x0, y0, x0 + cell_w - 4, y0 + cell_h - 4], outline=(200, 200, 200))
    buf = BytesIO()
    sheet.save(buf, format="PNG")
    return buf.getvalue()


def _extract_json_dict(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    if not text:
        return {}
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", text, re.S)
    if fence:
        text = fence.group(1)
    else:
        s, e = text.find("{"), text.rfind("}")
        if s >= 0 and e > s:
            text = text[s : e + 1]
    try:
        parsed = json.loads(text)
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def _resolve_vlm_cfg(llm_cfg: dict[str, Any] | None = None) -> dict[str, str]:
    if isinstance(llm_cfg, dict) and llm_cfg.get("base_url") and llm_cfg.get("model_id"):
        return {
            "base_url": str(llm_cfg["base_url"]).strip(),
            "api_key": str(llm_cfg.get("api_key") or "").strip(),
            "model_id": str(llm_cfg["model_id"]).strip().split("/")[-1],
        }
    try:
        base = _llm_client._llm_settings()
    except Exception:
        return {}
    if base.get("base_url") and base.get("model_id"):
        return {
            "base_url": str(base["base_url"]).strip(),
            "api_key": str(base.get("api_key") or "").strip(),
            "model_id": str(base["model_id"]).strip().split("/")[-1],
        }
    return {}


def _call_vlm_for_strip_sheet(png_bytes: bytes, cfg: dict[str, str]) -> dict[str, int | None]:
    b64 = base64.b64encode(png_bytes).decode("ascii")
    payload = {
        "model": cfg["model_id"],
        "temperature": 0,
        "max_tokens": 2000,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "text",
                        "text": (
                            "这是一张拼图，每个格子左上角标有页码 P01、P02...，里面是满意度调查表「总计：___ 分」区域的手写分数。\n"
                            "请逐格识别每个格子里的手写分数（0-100 整数）；如果该格子「总计：」和「分」之间完全空白没有写数字，填 null。\n"
                            "注意区分手写 9 与 7/8（9 左上有圆圈）。只返回纯 JSON 对象，key 为页码（如 \"P01\"），value 为整数或 null。"
                        ),
                    },
                    {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{b64}"}},
                ],
            }
        ],
    }
    headers = {"Content-Type": "application/json"}
    if cfg.get("api_key"):
        headers["Authorization"] = f"Bearer {cfg['api_key']}"
    req = urllib.request.Request(
        cfg["base_url"].rstrip("/") + "/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with safe_urlopen(req, timeout=60, allow_local=True) as resp:
        data = json.loads(read_response_bounded(resp).decode("utf-8", "replace"))
    msg = ((data.get("choices") or [{}])[0].get("message") or {})
    content = str(msg.get("content") or msg.get("reasoning_content") or "")
    parsed = _extract_json_dict(content)
    out: dict[str, int | None] = {}
    for k, v in parsed.items():
        if v is None:
            out[str(k)] = None
        elif isinstance(v, (int, float)) and not isinstance(v, bool) and 0 <= float(v) <= 100:
            out[str(k)] = int(round(float(v)))
    return out


def _try_omr_5_questions(clean_bw: Any, table_ys: list[int], cx: list[int]) -> list[int] | None:
    """尝试按标准 5 题×5 列打勾表识别每题得分；有效命中 >= 3 行返回 5 元列表。"""
    import numpy as np

    if len(cx) < 8 or len(table_ys) < 11:
        return None
    heights = [table_ys[i + 1] - table_ys[i] for i in range(len(table_ys) - 1)]
    search_end = min(len(heights) - 5, 7)
    if search_end <= 0:
        return None
    hdr_idx = max(range(search_end), key=lambda i: heights[i])
    q_start = hdr_idx + 1
    if q_start + 5 >= len(table_ys):
        return None
    opt_xs = cx[-6:]
    q_scores: list[int | None] = []
    hits = 0
    for qi in range(5):
        y0, y1 = table_ys[q_start + qi], table_ys[q_start + qi + 1]
        pad_y = max(6, int((y1 - y0) * 0.12))
        row_inks: list[int] = []
        for ci in range(5):
            x0, x1 = opt_xs[ci], opt_xs[ci + 1]
            pad_x = max(6, int((x1 - x0) * 0.10))
            roi = clean_bw[y0 + pad_y : y1 - pad_y, x0 + pad_x : x1 - pad_x]
            row_inks.append(int(np.sum(roi > 0)) if roi.size else 0)
        order = sorted(range(5), key=lambda i: row_inks[i], reverse=True)
        best_i, second_i = order[0], order[1]
        best_val, second_val = row_inks[best_i], row_inks[second_i]
        if best_val >= 45 and best_val >= max(second_val * 2, second_val + 30):
            q_scores.append(SCORE_COLS[best_i])
            hits += 1
        else:
            q_scores.append(None)
    if hits < 3:
        return None
    return [int(s if s is not None else 0) for s in q_scores]


def _ocr_strip_score(strip_gray: Any, ocr_fn: Callable[[bytes], str] | None = None) -> int | None:
    cv2, np = _load_scan_modules()
    _, bw = cv2.threshold(strip_gray, 200, 255, cv2.THRESH_BINARY_INV)
    h, w = bw.shape
    dil = cv2.dilate(bw, np.ones((3, 3), np.uint8), iterations=1)
    hlines = cv2.morphologyEx(dil, cv2.MORPH_OPEN, cv2.getStructuringElement(cv2.MORPH_RECT, (max(10, w // 3), 1)))
    bw[hlines > 0] = 0
    clean = cv2.copyMakeBorder(255 - bw, 20, 20, 20, 20, cv2.BORDER_CONSTANT, value=255)
    ok, png = cv2.imencode(".png", clean)
    if not ok:
        return None
    do_ocr = ocr_fn or (lambda b: _local_ocr.recognize_image_bytes(b, filename="score_strip.png"))
    try:
        txt = str(do_ocr(png.tobytes()) or "").strip()
    except Exception:
        return None
    for m in _NUM_0_100_RE.findall(txt):
        val = int(m)
        if 0 <= val <= 100:
            return val
    return None


def scan_satisfaction_bytes(
    data: bytes,
    filename: str = "satisfaction.pdf",
    *,
    use_vlm: bool = True,
    llm_cfg: dict[str, Any] | None = None,
    vlm_fn: Callable[[bytes, list[int]], dict[str, int | None]] | None = None,
    ocr_fn: Callable[[bytes], str] | None = None,
) -> dict[str, Any]:
    """识别满意度调查表（PDF 或照片）：OMR 打勾优先，否则裁切总计条带交 VLM 拼图，最后降级 OCR。"""
    cv2, np = _load_scan_modules()
    raw_page1_ocr = _image_bytes_ocr(data, filename, ocr_fn=ocr_fn)
    masked_ocr = _mask_pii(raw_page1_ocr)

    pages = _iter_scan_pages(data, filename, dpi=200)
    is_multi = len(pages) > 1 or Path(str(filename or "")).suffix.lower() == ".pdf" or data[:5] == b"%PDF-"
    stem = Path(str(filename or "satisfaction")).stem

    entries: list[dict[str, Any]] = []
    pending_strips: list[tuple[int, int, Any]] = []  # (entry_idx, pno, strip_gray)
    warnings: list[str] = []

    for pi, gray in enumerate(pages, start=1):
        entry_file = f"{stem}#p{pi:02d}" if is_multi else str(filename or f"{stem}.jpg")
        g_rot, bw = _deskew_gray(gray)
        h, w = g_rot.shape
        ry, cx, hlines, vlines = _find_table_grid(bw)
        table_ys = [y for y in ry if y < int(h * 0.65)]
        clean = bw.copy()
        clean[cv2.dilate(hlines, np.ones((7, 7), np.uint8)) > 0] = 0
        clean[cv2.dilate(vlines, np.ones((7, 7), np.uint8)) > 0] = 0

        dims = _try_omr_5_questions(clean, table_ys, cx)
        if dims is not None:
            tot = int(sum(dims))
            entries.append(
                {
                    "file": entry_file,
                    "page": pi,
                    "score": tot,
                    "satisfied": tot >= SATISFIED_SCORE,
                    "dims": dims,
                    "gains": [],
                    "opinion": "",
                    "blank": False,
                    "method": "omr_grid",
                }
            )
            continue

        # 仅裁切底部「总计：___ 分」条带（不含顶部填表人姓名等 PII）
        if len(table_ys) >= 2:
            y0, y1 = table_ys[-2], table_ys[-1]
        else:
            y0, y1 = int(h * 0.42), int(h * 0.48)
        strip = g_rot[max(0, y0 - 20) : min(h, y1 + 40), int(w * 0.40) : int(w * 0.66)]
        idx = len(entries)
        entries.append(
            {
                "file": entry_file,
                "page": pi,
                "score": None,
                "satisfied": None,
                "dims": None,
                "gains": [],
                "opinion": "",
                "blank": False,
                "method": "pending",
            }
        )
        pending_strips.append((idx, pi, strip))

    if pending_strips:
        resolved_vlm: dict[int, int | None] = {}
        vlm_cfg = _resolve_vlm_cfg(llm_cfg) if (use_vlm and vlm_fn is None) else {}
        if use_vlm and (vlm_fn is not None or vlm_cfg):
            for start in range(0, len(pending_strips), 16):
                batch = pending_strips[start : start + 16]
                batch_pnos = [pno for _idx, pno, _arr in batch]
                sheet_png = _make_total_strip_sheet([(pno, arr) for _idx, pno, arr in batch])
                try:
                    raw_map = (
                        vlm_fn(sheet_png, batch_pnos)
                        if vlm_fn is not None
                        else _call_vlm_for_strip_sheet(sheet_png, vlm_cfg)
                    )
                    # 上游多模态偶尔返回空/非 JSON，自动重试 1 次
                    if not isinstance(raw_map, dict) or not raw_map:
                        raw_map = (
                            vlm_fn(sheet_png, batch_pnos)
                            if vlm_fn is not None
                            else _call_vlm_for_strip_sheet(sheet_png, vlm_cfg)
                        )
                    if isinstance(raw_map, dict):
                        missing_keys: list[str] = []
                        for _idx, pno, _arr in batch:
                            key = f"P{pno:02d}"
                            if key in raw_map:
                                val = raw_map[key]
                                if val is None:
                                    resolved_vlm[pno] = None
                                elif isinstance(val, (int, float)) and not isinstance(val, bool) and 0 <= float(val) <= 100:
                                    resolved_vlm[pno] = int(round(float(val)))
                            else:
                                missing_keys.append(key)
                        if missing_keys:
                            warnings.append(f"VLM 拼图未返回以下页码分数，已降级本地 OCR：{', '.join(missing_keys)}")
                except Exception as exc:
                    warnings.append(f"VLM 拼图识别失败，已降级本地 OCR：{exc}")
                    break
        elif use_vlm:
            warnings.append("未配置可用多模态模型，手写总分降级本地 OCR（建议人工复核）")

        for idx, pno, strip in pending_strips:
            if pno in resolved_vlm:
                val = resolved_vlm[pno]
                if val is None:
                    entries[idx]["score"] = None
                    entries[idx]["blank"] = True
                    entries[idx]["method"] = "vlm_total"
                else:
                    entries[idx]["score"] = val
                    entries[idx]["satisfied"] = val >= SATISFIED_SCORE
                    entries[idx]["blank"] = False
                    entries[idx]["method"] = "vlm_total"
                continue

            ocr_val = _ocr_strip_score(strip, ocr_fn=ocr_fn)
            if ocr_val is not None:
                entries[idx]["score"] = ocr_val
                entries[idx]["satisfied"] = ocr_val >= SATISFIED_SCORE
                entries[idx]["blank"] = False
                entries[idx]["method"] = "ocr_total"
            else:
                entries[idx]["score"] = None
                entries[idx]["blank"] = False
                entries[idx]["method"] = "ocr_unreadable"

    stats = summarize(entries)
    blanks = sum(1 for e in entries if e.get("blank"))
    return {
        "page_count": len(pages),
        "entries": entries,
        "valid_count": int(stats["份数"]),
        "blank_count": blanks,
        "stats": stats,
        "page1_ocr": masked_ocr,
        "warnings": warnings,
    }


# --------------------------------------------------------------------------
# C. PG 唯一真相源持久化与单元级编排
# --------------------------------------------------------------------------

def _normalize_entry(raw: dict[str, Any]) -> dict[str, Any]:
    score_raw = raw.get("score")
    score: float | int | None = None
    if not isinstance(score_raw, bool) and isinstance(score_raw, (int, float)):
        fv = float(score_raw)
        if not math.isnan(fv) and not math.isinf(fv) and 0 <= fv <= 100:
            score = int(fv) if fv.is_integer() else round(fv, 2)
    sat_raw = raw.get("satisfied")
    satisfied: bool | None = sat_raw if isinstance(sat_raw, bool) else (score >= SATISFIED_SCORE if score is not None else None)
    return {
        "file": str(raw.get("file") or "").strip(),
        "page": int(raw["page"]) if isinstance(raw.get("page"), (int, float)) and not isinstance(raw.get("page"), bool) else None,
        "score": score,
        "satisfied": satisfied,
        "dims": list(raw["dims"]) if isinstance(raw.get("dims"), (list, tuple)) else None,
        "gains": [str(g).strip() for g in (raw.get("gains") or []) if str(g).strip()],
        "opinion": str(raw.get("opinion") or "").strip(),
        "blank": bool(raw.get("blank", False)),
        "method": str(raw.get("method") or "manual").strip() or "manual",
    }


def get_unit_satisfaction_entries(conn: Any, unit_id: str) -> list[dict[str, Any]]:
    facts = _repo.get_unit_facts(conn, unit_id) or {}
    extra = facts.get("extra_facts") if isinstance(facts.get("extra_facts"), dict) else {}
    raw = extra.get("satisfaction_entries")
    if not isinstance(raw, list):
        return []
    return [_normalize_entry(item) for item in raw if isinstance(item, dict)]


def save_unit_satisfaction_entries(
    conn: Any,
    unit_id: str,
    entries: list[dict[str, Any]],
    *,
    updated_by: str = "",
) -> dict[str, Any]:
    normalized = [_normalize_entry(item) for item in entries if isinstance(item, dict)]
    stats = summarize(normalized)
    facts = _repo.ensure_unit_facts(conn, unit_id)
    extra = dict(facts.get("extra_facts") or {}) if isinstance(facts.get("extra_facts"), dict) else {}
    extra["satisfaction_entries"] = normalized
    patch: dict[str, Any] = {"extra_facts": extra}
    if int(stats["份数"]) > 0:
        patch["questionnaire_count"] = int(stats["份数"])
        patch["satisfaction_score"] = float(stats["平均分"])
    res = _repo.update_unit_facts(conn, unit_id, patch, updated_by=updated_by)
    return {"entries": normalized, "stats": stats, "facts": res["facts"], "changed": res["changed"]}


def _locate_unit_scan_asset(conn: Any, unit_id: str, deliverable_key: str, asset_id: str | None) -> dict[str, Any]:
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    if asset_id:
        asset = _blobs.get_asset(conn, asset_id)
        if asset is None or str(asset.get("project_id") or "") != str(unit["project_id"]):
            raise FileNotFoundError(f"未找到所属资产：{asset_id}")
        return asset
    dlv = _repo.get_deliverable(conn, unit["project_id"], deliverable_key, unit_id=unit_id)
    aid = (dlv or {}).get("current_asset_id") or (dlv or {}).get("signed_asset_id")
    if not aid:
        raise FileNotFoundError(f"尚未上传 {deliverable_key} 扫描件")
    asset = _blobs.get_asset(conn, aid)
    if asset is None:
        raise FileNotFoundError(f"资产不存在：{aid}")
    return asset


def _update_asset_scan_meta(conn: Any, asset_id: str, *, ocr_text: str, meta_patch: dict[str, Any]) -> None:
    from . import db as _db

    asset = _blobs.get_asset(conn, asset_id)
    if not asset:
        return
    meta = dict(asset.get("extracted_meta") or {})
    meta.update(meta_patch)
    if ocr_text:
        _db.execute_write(
            conn,
            "UPDATE v7_assets SET ocr_text = %s, extracted_meta = %s WHERE id = %s",
            (ocr_text, _db.json_dumps(meta), asset_id),
        )
    else:
        _db.execute_write(
            conn,
            "UPDATE v7_assets SET extracted_meta = %s WHERE id = %s",
            (_db.json_dumps(meta), asset_id),
        )
    conn.commit()


def fill_unit_satisfaction_summary(
    conn: Any,
    unit_id: str,
    *,
    force: bool = False,
    template_resolver: Callable[[str, str], Path] | None = None,
    blobs_root: Path | str | None = None,
    uploaded_by: str = "",
) -> dict[str, Any]:
    """根据已保存的满意度明细（或事实卡均分/份数）渲染并落库 `05-满意度测评汇总表.docx`。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    pid = unit["project_id"]
    proj = _repo.get_project(conn, pid) or {}
    suite_name = str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME)

    existing = _repo.get_deliverable(conn, pid, SATISFACTION_SUMMARY_KEY, unit_id=unit_id)
    if existing and existing.get("source") == "wps_edited" and not force:
        cur_aid = existing.get("current_asset_id")
        cur_asset = _blobs.get_asset(conn, cur_aid) if cur_aid else None
        raise SatisfactionWpsLockError(
            "当前满意度测评汇总表为 WPS 人工精修稿，为防误覆盖请显式传 force: true",
            current_asset_id=cur_aid,
            current_sha256=str((cur_asset or {}).get("sha256") or ""),
        )

    entries = get_unit_satisfaction_entries(conn, unit_id)
    facts = _repo.ensure_unit_facts(conn, unit_id)
    stats = summarize(entries) if entries else None
    if not stats or int(stats["份数"]) <= 0:
        stats = synthesize_stats_from_facts(facts)
    if not stats or int(stats["份数"]) <= 0:
        raise ValueError("暂无有效满意度分数明细或事实卡分值，请先扫描问卷或录入分数")

    from .pack_generator import build_fill_data_from_facts

    fill_facts = build_fill_data_from_facts(conn, unit_id, include_plan_materials=False)
    docx_bytes, render_meta = render_summary_docx(
        stats,
        fill_facts,
        entries,
        suite_name=suite_name,
        template_resolver=template_resolver,
    )
    asset, dlv = _blobs.store_generated_deliverable(
        conn,
        docx_bytes,
        project_id=pid,
        unit_id=unit_id,
        deliverable_key=SATISFACTION_SUMMARY_KEY,
        filename=SATISFACTION_SUMMARY_FILENAME,
        media_kind="docx",
        uploaded_by=uploaded_by,
        extracted_meta={
            "deliverable_key": SATISFACTION_SUMMARY_KEY,
            "questionnaire_count": int(stats["份数"]),
            "satisfaction_score": stats["平均分"],
            **render_meta,
        },
        based_on_facts_rev=int(facts.get("facts_rev") or 1),
        facts_snapshot=_snapshot_of(facts),
        blobs_root=blobs_root,
    )
    return {
        "deliverable_key": SATISFACTION_SUMMARY_KEY,
        "filename": SATISFACTION_SUMMARY_FILENAME,
        "asset": asset,
        "deliverable": dlv,
        "stats": stats,
        "detail_rows": detail_rows(entries, limit=8),
        "render_meta": render_meta,
    }


def scan_unit_satisfaction(
    conn: Any,
    unit_id: str,
    *,
    asset_id: str | None = None,
    use_vlm: bool = True,
    overwrite_manual: bool = False,
    auto_fill: bool = True,
    force_fill: bool = False,
    blobs_root: Path | str | None = None,
    uploaded_by: str = "",
    llm_cfg: dict[str, Any] | None = None,
    vlm_fn: Callable[[bytes, list[int]], dict[str, int | None]] | None = None,
    ocr_fn: Callable[[bytes], str] | None = None,
    template_resolver: Callable[[str, str], Path] | None = None,
) -> dict[str, Any]:
    asset = _locate_unit_scan_asset(conn, unit_id, SATISFACTION_RAW_KEY, asset_id)
    raw = _blobs.read_blob(asset["blob_rel_path"], blobs_root=blobs_root)
    scan_res = scan_satisfaction_bytes(
        raw,
        filename=str(asset.get("orig_filename") or "satisfaction.pdf"),
        use_vlm=use_vlm,
        llm_cfg=llm_cfg,
        vlm_fn=vlm_fn,
        ocr_fn=ocr_fn,
    )

    warnings = list(scan_res.get("warnings") or [])
    new_entries = list(scan_res["entries"])
    if not overwrite_manual:
        old_entries = get_unit_satisfaction_entries(conn, unit_id)
        manual_map = {(e["file"], e["page"]): e for e in old_entries if e.get("method") == "manual"}
        for idx, item in enumerate(new_entries):
            key = (item["file"], item["page"])
            if key in manual_map:
                new_entries[idx] = manual_map[key]

    saved = save_unit_satisfaction_entries(conn, unit_id, new_entries, updated_by=uploaded_by)
    stats = saved["stats"]

    _update_asset_scan_meta(
        conn,
        asset["id"],
        ocr_text=str(scan_res.get("page1_ocr") or ""),
        meta_patch={
            "page_count": scan_res["page_count"],
            "valid_count": int(stats["份数"]),
            "blank_count": scan_res["blank_count"],
            "avg_score": stats["平均分"],
            "scan_kind": "satisfaction_raw",
        },
    )

    summary_result: dict[str, Any] | None = None
    if auto_fill and int(stats["份数"]) > 0:
        try:
            summary_result = fill_unit_satisfaction_summary(
                conn,
                unit_id,
                force=force_fill,
                template_resolver=template_resolver,
                blobs_root=blobs_root,
                uploaded_by=uploaded_by,
            )
        except SatisfactionWpsLockError as exc:
            warnings.append(str(exc))

    return {
        "unit_id": unit_id,
        "asset_id": asset["id"],
        "page_count": scan_res["page_count"],
        "valid_count": int(stats["份数"]),
        "blank_count": scan_res["blank_count"],
        "entries": saved["entries"],
        "stats": stats,
        "facts": saved["facts"],
        "summary_result": summary_result,
        "warnings": warnings,
    }


def scan_unit_signin(
    conn: Any,
    unit_id: str,
    *,
    asset_id: str | None = None,
    apply_to_facts: bool = True,
    blobs_root: Path | str | None = None,
    uploaded_by: str = "",
    ocr_fn: Callable[[bytes], str] | None = None,
) -> dict[str, Any]:
    asset = _locate_unit_scan_asset(conn, unit_id, SIGNIN_KEY, asset_id)
    raw = _blobs.read_blob(asset["blob_rel_path"], blobs_root=blobs_root)
    scan_res = scan_signin_bytes(
        raw,
        filename=str(asset.get("orig_filename") or "signin.pdf"),
        ocr_fn=ocr_fn,
    )
    _update_asset_scan_meta(
        conn,
        asset["id"],
        ocr_text=str(scan_res.get("page1_ocr") or ""),
        meta_patch={
            "page_count": scan_res["page_count"],
            "per_page_counts": scan_res["per_page_counts"],
            "detected_signin_count": scan_res["detected_count"],
            "scan_kind": "signin",
            "scan_method": scan_res["method"],
        },
    )

    facts_updated = False
    facts = _repo.get_unit_facts(conn, unit_id) or {}
    if apply_to_facts and int(scan_res["detected_count"]) > 0:
        res = _repo.update_unit_facts(
            conn,
            unit_id,
            {"actual_count": int(scan_res["detected_count"])},
            updated_by=uploaded_by,
        )
        facts = res["facts"]
        facts_updated = bool(res["changed"])

    return {
        "unit_id": unit_id,
        "asset_id": asset["id"],
        "page_count": scan_res["page_count"],
        "per_page_counts": scan_res["per_page_counts"],
        "detected_count": int(scan_res["detected_count"]),
        "method": scan_res["method"],
        "facts_updated": facts_updated,
        "facts": facts,
    }
