#!/usr/bin/env python3
"""满意度汇总：先列照片录分数，再统计并填 05-满意度测评汇总表。

用法：
    # 1. 列照片清单，生成/更新 scores.json（分数留空等你手填）
    python3 scripts/satisfaction.py --activity A社区保障资金项目/11-共治行动-第一期 --list

    # 2. 改完 scores.json 后统计并填汇总表
    python3 scripts/satisfaction.py --activity ... --fill
    python3 scripts/satisfaction.py --activity ... --fill --out /tmp/汇总.docx

为什么不做 OCR：问卷是手写体，识别不可靠，宁可让社工对着照片逐个录分。

scores.json 是数组，一条对应一张问卷照片：
    [{"file": "微信图片_xxx.jpg", "score": 92, "satisfied": true}, ...]
- score：问卷第 9 题「满意度（0-100 分）」的分数，必须填
- satisfied：可选，「主题/内容」「服务形式」「社工表现」三题是否都选了满意及以上；
  不填时按 score >= 80（良好及以上）视同三题均满意，统计时会说明口径
"""
from __future__ import annotations

import argparse
import io
import json
import re
import sys
import tempfile
from pathlib import Path

from docx import Document
from docx.image.image import Image as _DocxImage
from docx.table import _Cell
from PIL import Image, ImageDraw, ImageFont

REPO = Path(__file__).resolve().parent.parent
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from engine import activity as activity_engine  # noqa: E402
from engine import activity_facts  # noqa: E402
from engine import fill  # noqa: E402

# 问卷照片目录 / 分数文件 / 汇总表模板
SURVEY_SUBDIR = "04-满意度调查表资料"
SCORES_NAME = "scores.json"
# 与模板库实际落盘位置一致（api_sat_fill 会按项目套名显式传 template，
# 这条只在 CLI 直跑、没传模板时兜底，路径错会直接 FileNotFoundError）
SUMMARY_TEMPLATE = Path(
    "/srv/social-work/templates/library/益嘉仁/满意度测评汇总表.docx")
SUMMARY_NAME = "05-满意度测评汇总表_已填.docx"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
# 未单独录入 satisfied 时，这个分数及以上视同「三题均满意」
SATISFIED_SCORE = 80


# --------------------------------------------------------------------------
# 清单与分数
# --------------------------------------------------------------------------

def list_photos(act_dir: Path) -> list[Path]:
    """问卷照片：<活动>/04-满意度调查表资料/ 下的图片，按文件名排序。"""
    folder = Path(act_dir) / SURVEY_SUBDIR
    if not folder.is_dir():
        return []
    return sorted(path for path in folder.rglob("*")
                  if path.is_file() and not path.name.startswith(".")
                  and path.suffix.lower() in IMAGE_EXTS)


def scores_path(act_dir: Path) -> Path:
    """分数文件固定在问卷资料目录，和照片放一起。"""
    return Path(act_dir) / SURVEY_SUBDIR / SCORES_NAME


def _read_scores(path: Path) -> list[dict]:
    """读已有的 scores.json；文件不存在或格式不对返回空列表。"""
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict)]


def build_scores(act_dir: Path) -> list[dict]:
    """按当前照片生成清单，保留已录入的分数。

    已存在 scores.json 时以它为准：老条目的分数不覆盖，新照片补在末尾，
    照片已删除的条目也保留（避免误删手录数据，统计时按文件是否还在过滤）。
    """
    existing = {str(item.get("file")): item for item in _read_scores(scores_path(act_dir))}
    entries: list[dict] = []
    for photo in list_photos(act_dir):
        old = existing.pop(photo.name, None)
        entries.append(old or {"file": photo.name, "score": None, "satisfied": None})
    # 已不在目录里的老条目放回末尾，提示用户核对
    entries.extend(existing.values())
    return entries


def write_scores(act_dir: Path) -> tuple[list[dict], Path]:
    """写 scores.json 并返回清单与路径。"""
    entries = build_scores(act_dir)
    path = scores_path(act_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return entries, path


def load_scores(act_dir: Path) -> list[dict]:
    """读 scores.json；不存在返回空列表。"""
    return _read_scores(scores_path(act_dir))


# --------------------------------------------------------------------------
# 统计
# --------------------------------------------------------------------------

def grade(average: float | None) -> str:
    """评定等级。口径与模板脚注一致（五档）：
    优秀 90-100、良好 80-89、一般 70-79、合格 60-69、不合格 60 分以下。
    """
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


def _score_of(entry: dict) -> float | None:
    """取一条的有效分数：非数字 / 布尔 / 空值都不算。"""
    value = entry.get("score")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _short_file(file) -> str:
    """明细列的文件名：去扩展名，超过 10 个字符截断加「…」（列宽只有 1.7cm）。"""
    name = Path(str(file or "")).stem
    if not name:
        return "—"
    return name if len(name) <= 10 else f"{name[:10]}…"


def _weakest_dim(dims) -> str:
    """取一条问卷的最低维度名；没有逐题分数时写「—」（只录总分的问卷）。"""
    if isinstance(dims, dict):
        pairs = [(str(name), value) for name, value in dims.items()
                 if isinstance(value, (int, float)) and not isinstance(value, bool)]
    elif isinstance(dims, (list, tuple)):
        pairs = [(DIMENSIONS[index] if index < len(DIMENSIONS) else f"维度{index + 1}",
                  value)
                 for index, value in enumerate(dims)
                 if isinstance(value, (int, float)) and not isinstance(value, bool)]
    else:
        pairs = []
    if not pairs:
        return "—"
    return min(pairs, key=lambda item: item[1])[0]


def _opinion_of(entry: dict) -> str:
    """提取一条问卷的主观意见/建议文本（兼容常见字段名）。"""
    for key in ("opinion", "opinions", "comment", "comments",
                "suggestion", "suggestions", "feedback", "意见", "建议"):
        raw = entry.get(key)
        if raw is None:
            continue
        if isinstance(raw, list):
            parts = [str(item).strip() for item in raw if str(item).strip()]
            text = "；".join(parts)
        else:
            text = str(raw).strip()
        if text and text not in ("无", "暂无", "没有", "—", "-"):
            return " ".join(text.split())
    return ""


def _short_opinion(text: str, limit: int = 18) -> str:
    """明细表里的意见摘录：过长截断加省略号，避免撑高行高。"""
    if not text:
        return "—"
    return text if len(text) <= limit else f"{text[:limit]}…"


def _summarize_opinions(entries: list[dict], total_valid: int = 0,
                        max_items: int = 5) -> tuple[int, str]:
    """汇总主观意见/建议，生成置于统计表上方的简洁摘要文本。"""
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
        if len(srcs) > 1:
            tag = f"{len(srcs)} 份提及"
        else:
            tag = srcs[0]
        lines.append(f"{idx}. {text}（{tag}）")
    if len(items) > max_items:
        rest = len(items) - max_items
        lines.append(f"……其余 {rest} 类意见详见原始问卷及 scores.json。")
    return count, "\n".join(lines)


def _dim_averages(valid: list[tuple[dict, float]]) -> tuple[list[float] | None, str]:
    """汇总 5 个评价维度的逐题平均分；未录逐题分时返回 None 并注明等比分摊。"""
    buckets: list[list[float]] = [[] for _ in DIMENSIONS]
    for entry, _ in valid:
        dims = entry.get("dims")
        if isinstance(dims, dict):
            for idx, name in enumerate(DIMENSIONS):
                val = dims.get(name)
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    buckets[idx].append(float(val))
        elif isinstance(dims, (list, tuple)):
            for idx, val in enumerate(dims[:len(DIMENSIONS)]):
                if isinstance(val, (int, float)) and not isinstance(val, bool):
                    buckets[idx].append(float(val))
    if all(buckets):
        return [round(sum(b) / len(b), 2) for b in buckets], "逐题统计"
    if any(buckets):
        return ([round(sum(b) / len(b), 2) if b else 0.0 for b in buckets],
                "部分逐题")
    return None, "总分等比分摊"


def detail_rows(entries: list[dict], limit: int = 4) -> list[dict]:
    """分数明细：有有效分数的条目按得分从高到低取前 limit 条。

    返回 [{"文件","得分","等第","差值","短板","意见"}, ...]；差值 = 该份得分 −
    本批平均分，带正负号保留两位；本批没有平均分（理论上不会走到）写「—」。
    """
    valid = [(entry, _score_of(entry)) for entry in entries]
    valid = [(entry, score) for entry, score in valid if score is not None]
    valid.sort(key=lambda pair: pair[1], reverse=True)
    average = round(sum(score for _, score in valid) / len(valid), 2) if valid else None

    rows: list[dict] = []
    for entry, score in valid[:limit]:
        rows.append({
            "文件": _short_file(entry.get("file")),
            "得分": f"{score:g}",
            "等第": grade(score),
            "差值": f"{score - average:+.2f}" if average is not None else "—",
            "短板": _weakest_dim(entry.get("dims")),
            "意见": _short_opinion(_opinion_of(entry)),
        })
    return rows


def _satisfied(entry: dict, score: float) -> bool:
    """三题是否均满意：显式给了 satisfied 就用它，否则按分数 ≥80 推定。"""
    flag = entry.get("satisfied")
    if isinstance(flag, bool):
        return flag
    return score >= SATISFIED_SCORE


def summarize(entries: list[dict]) -> dict:
    """统计总得分 / 份数 / 平均分 / 满意率 / 评定等级。

    只统计录了有效分数的条目；一份都没录时各值为 None 并给出 issues。
    除上面五个基础值外，还给出 05 汇总表画图要用的派生量：
    分数段分布、定级比例、最高最低、中位数、标准差、取值口径。
    """
    valid = [(entry, _score_of(entry)) for entry in entries]
    valid = [(entry, score) for entry, score in valid if score is not None]

    issues: list[str] = []
    skipped = len(entries) - len(valid)
    if skipped:
        issues.append(f"{skipped} 条未录分数，已跳过")
    if not valid:
        opinion_count, opinion_summary = _summarize_opinions(entries, 0)
        return {"份数": 0, "总得分": None, "平均分": None,
                "满意率": "", "评定等级": "", "issues": issues or ["没有可统计的分数"],
                "分数段": _score_bands([]), "定级": _grade_counts([]),
                "最高分": None, "最低分": None, "中位数": None,
                "标准差": None, "极差": None, "未录分数": skipped, "口径": "",
                "收获": [[label, 0.0, 0] for label in SURVEY_GAINS],
                "收获份数": 0,
                "维度": None, "维度口径": "—",
                "意见条数": opinion_count, "意见摘要": opinion_summary}

    total = round(sum(score for _, score in valid), 2)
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
        "分数段": _score_bands([score for _, score in valid]),
        "定级": _grade_counts([score for _, score in valid]),
        "最高分": max(score for _, score in valid),
        "最低分": min(score for _, score in valid),
        "中位数": _median([score for _, score in valid]),
        "标准差": _stdev([score for _, score in valid]),
        "极差": round(max(score for _, score in valid)
                    - min(score for _, score in valid), 2),
        "未录分数": skipped,
        "口径": _satisfied_basis(valid),
        "收获": gains,
        "收获份数": sum(1 for entry, _ in valid if entry.get("gains")),
        "维度": dim_avgs,
        "维度口径": dim_note,
        "意见条数": opinion_count,
        "意见摘要": opinion_summary,
    }


# 05 汇总表「分数段分布」的分箱；标签即图上横轴文字。
SCORE_BANDS = (("<60", 0, 60), ("60-69", 60, 70), ("70-79", 70, 80),
               ("80-89", 80, 90), ("90-100", 90, 101))
# 定级五档，与 grade() 的口径一致（含门槛值与品牌色，0 份也占一行）。
GRADE_BANDS = (("优秀", 90), ("良好", 80), ("一般", 70), ("合格", 60), ("不合格", 0))


def _score_bands(scores: list[float]) -> list[dict]:
    """按 SCORE_BANDS 分箱，返回 [{标签, 份数, 占比}]，含 0 份的箱。"""
    total = len(scores) or 1
    out: list[dict] = []
    for label, low, high in SCORE_BANDS:
        n = sum(1 for score in scores if low <= score < high)
        out.append({"标签": label, "份数": n, "占比": n / total})
    return out


def _grade_counts(scores: list[float]) -> list[dict]:
    """按 GRADE_BANDS 统计各档份数与占比（顺序固定，0 份也返回）。

    档位 = 第一个满足 score >= 门槛 的档，判定顺序与 grade() 一致。
    """
    total = len(scores) or 1
    counts = {label: 0 for label, _ in GRADE_BANDS}
    for score in scores:
        for label, low in GRADE_BANDS:
            if score >= low:
                counts[label] += 1
                break
    return [{"标签": label, "份数": counts[label], "占比": counts[label] / total}
            for label, _ in GRADE_BANDS]


def _median(scores: list[float]) -> float | None:
    """中位数；偶数份取中间两个的平均。"""
    if not scores:
        return None
    ordered = sorted(scores)
    mid = len(ordered) // 2
    if len(ordered) % 2:
        return float(ordered[mid])
    return round((ordered[mid - 1] + ordered[mid]) / 2, 2)


def _stdev(scores: list[float]) -> float | None:
    """总体标准差（描述这一批问卷的离散度，不是抽样推断）。"""
    if len(scores) < 2:
        return None
    mean = sum(scores) / len(scores)
    return round((sum((score - mean) ** 2 for score in scores) / len(scores)) ** 0.5, 2)


def _gain_counts(valid: list[tuple[dict, float]]) -> list[list]:
    """问卷二「收获有哪些」（多选）：返回 [[选项, 勾选率, 勾选份数], ...]。

    写真问卷的人很少，所以这里只算「写了的问卷里各选项被勾的比例」；
    一份都没写就返回全 0，汇总表据此换一行提示文字，不编造比例。
    """
    total = len(valid) or 1
    rows = []
    for label in SURVEY_GAINS:
        picked = sum(1 for entry, _ in valid
                     if any(str(g).strip() == label for g in entry.get("gains") or []))
        rows.append([label, round(picked / total * 100, 1), picked])
    return rows


def _satisfied_basis(valid: list[tuple[dict, float]]) -> str:
    """满意率取值口径：显式勾选 / 按分数推定 各多少份，写进概览表避免误读。

    2026-12 起问卷换成「服务对象满意度调查表」：五题各 20 分，没有「三题满意」
    的勾选栏。每条都被 API 写成 satisfied=True（= 全卷都有分、已录入）时，
    100% 是灌出来的，不是真勾选，所以这种情况一律按分数口径表述。
    """
    explicit = sum(1 for entry, _ in valid if isinstance(entry.get("satisfied"), bool))
    if explicit == len(valid) and all(entry.get("satisfied") is True
                                      for entry, _ in valid):
        return f"分数≥{SATISFIED_SCORE} 视同满意（{len(valid)} 份）"
    if explicit == len(valid):
        return f"按「三题满意」勾选（{len(valid)} 份）"
    if explicit == 0:
        return f"分数≥{SATISFIED_SCORE} 视同满意（{len(valid)} 份）"
    return (f"勾选 {explicit} 份 + 分数≥{SATISFIED_SCORE} 推定 "
            f"{len(valid) - explicit} 份")


# --------------------------------------------------------------------------
# 填汇总表
# --------------------------------------------------------------------------

def _facts(act_dir: Path) -> dict:
    """汇总表抬头：优先活动目录里的计划书，缺的用 activity.build_data 兜底。"""
    facts = activity_facts.build_summary_facts(act_dir)
    project_name = activity_facts.project_name(act_dir)
    if project_name:
        try:
            # 传模板名：汇总表的「年月日」是测评（活动）日期，不是打印日期
            base = activity_engine.build_data(project_name, str(act_dir),
                                              template="满意度测评汇总表")
        except (FileNotFoundError, ValueError):
            base = {}
        for key in ("项目名称", "活动名称", "活动时间", "活动地点",
                    "项目社工", "执行社工", "实际人数", "年月日"):
            if not facts.get(key) and base.get(key):
                facts[key] = base[key]
    return facts


# 05 汇总表版面上所有占位符（引擎扫描用；缺一个就是模板被人改坏了）
SUMMARY_KEYS = (
    "项目名称", "活动名称", "活动时间", "活动地点", "项目社工", "执行社工",
    "测评人数", "实际人数", "总得分", "平均分", "最高分", "最低分",
    "中位数", "标准差", "极差", "未录分数", "口径", "满意率", "评定等级",
    "图:分数段", "图:等第", "图:维度", "图述", "年月日", "平均得分", "回收问卷份数",
    "收获率", "收获条数", "收获份数",
)


def _num_text(value) -> str:
    """数值 → 卡片 / 图表上的短文本：整数不带 .0，其余保留两位，空值写「—」。"""
    if value in (None, ""):
        return "—"
    number = float(value)
    return str(int(number)) if number.is_integer() else f"{number:.2f}"


def summary_data(stats: dict, facts: dict,
                 entries: list[dict] | None = None) -> dict:
    """把统计结果翻译成 05 汇总表的占位符值（纯函数，方便单测）。

    entries 用于「分数明细」4 行；不传时 4 行全写「—」（模板行数固定，
    不足的行必须补占位符，不能删行）。
    """
    empty = "—"

    def num(value) -> str:
        return _num_text(value)

    data = {
        "项目名称": facts.get("项目名称") or empty,
        "活动名称": facts.get("活动名称") or empty,
        "活动时间": facts.get("活动时间") or empty,
        "活动地点": facts.get("活动地点") or empty,
        "项目社工": facts.get("项目社工") or empty,
        "执行社工": facts.get("执行社工") or facts.get("项目社工") or empty,
        # 页脚「出具日期」用的是活动当天，不是打印日
        "年月日": facts.get("年月日") or facts.get("活动时间") or empty,
        "测评人数": str(stats["份数"]),
        # 实际人数可能压根没登记（老活动），别拿「0」冒充
        "实际人数": facts.get("实际人数") or empty,
        # 旧版汇总表是「N 分」，模板回退时也要读得通，单位保留
        "总得分": f"{stats['总得分']:g} 分" if stats["总得分"] is not None else empty,
        "平均分": f"{stats['平均分']:.2f}" if stats["平均分"] is not None else empty,
        "最高分": num(stats.get("最高分")),
        "最低分": num(stats.get("最低分")),
        "中位数": num(stats.get("中位数")),
        "标准差": num(stats.get("标准差")),
        "极差": num(stats.get("极差")),
        "未录分数": str(stats.get("未录分数") or 0),
        "口径": stats.get("口径") or "无",
        "满意率": stats.get("满意率") or empty,
        "评定等级": stats.get("评定等级") or empty,
        # 一句话图注：最高档 / 最低档，管理者扫一眼就有的结论
        "图述": _rank_text(stats.get("定级") or []),
        # 下面两个不在版面上，是 06 总结报告取数用的隐藏行：
        #   | 平均得分 | 92.00  →  \|\s*平均得分\s*\|\s*([\d.]+)
        #   | 回收问卷份数 | 12 份  →  \|\s*回收问卷份数\s*\|\s*(\d+)
        "平均得分": f"{stats['平均分']:.2f}" if stats["平均分"] is not None else "",
        "回收问卷份数": f"{stats['份数']} 份",
        # 问卷二「收获」勾选情况：管理者看的是「大家觉得学到了什么」
        "收获率": f"{stats.get('收获份数') or 0}/{stats['份数']}",
        "收获条数": str(len(SURVEY_GAINS)),
        "收获份数": str(stats.get("收获份数") or 0),
        # 主观意见摘要（置于统计表上方）
        "意见条数": str(stats.get("意见条数") or 0),
        "意见摘要": stats.get("意见摘要") or "本次回收问卷均未填写主观意见或建议。",
    }
    # 分数段分布表（纯黑白表格，不用饼图）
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

    # 评定等第分布表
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

    # 5 项评价维度统计表
    dims = stats.get("维度")
    dim_note = stats.get("维度口径") or "总分等比分摊"
    avg = stats.get("平均分")
    for idx in range(len(DIMENSIONS)):
        if dims and idx < len(dims):
            val = float(dims[idx])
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

    # 活动收获统计表（多选）
    gains = stats.get("收获") or [[label, 0.0, 0] for label in SURVEY_GAINS]
    for idx in range(len(SURVEY_GAINS)):
        row = gains[idx] if idx < len(gains) else [SURVEY_GAINS[idx], 0.0, 0]
        data[f"收获_{idx}_份数"] = str(int(row[2]))
        data[f"收获_{idx}_占比"] = f"{float(row[1]):.1f}%"

    # 分数明细 8 行：模板行数固定，不足的行用「—」补齐（不能删行）。
    rows = detail_rows(entries or [], limit=8)
    for index in range(1, 9):
        row = rows[index - 1] if index <= len(rows) else {}
        for field in ("文件", "得分", "等第", "差值", "短板", "意见"):
            data[f"明细{index}{field}"] = row.get(field) or empty
    valid_count = int(stats.get("份数") or 0)
    data["明细提示"] = (
        f"注：共 {valid_count} 份有效问卷，此处按得分降序展示前 8 份，完整数据见 scores.json。"
        if valid_count > 8 else
        f"注：共 {valid_count} 份有效问卷，已按得分从高到低全部列出。"
    )
    return data


def render_summary(stats: dict, facts: dict, dst: Path,
                   template: Path | None = None,
                   entries: list[dict] | None = None) -> dict:
    """把统计结果填进 05-满意度测评汇总表.docx（A4 单页、图表为主）。

    三步：
    1. engine.fill 换掉卡片 / 统计表里的 {{字段}}；
    2. Pillow 现画三张图（分数段柱状图、等第柱状图、5 维度条形图），
       换掉模板图卡里预先留好的占位图（段落文字就是 {{图:xx}}）；
    3. 模板末尾的隐藏隐藏表负责给 06 总结报告留「表格｜字段｜值｜」行。
    """
    template = Path(template or SUMMARY_TEMPLATE)
    if not template.is_file():
        raise FileNotFoundError(f"满意度汇总表模板不存在：{template}")

    # 为什么先换图再填字：engine.fill 会把 {{图:xx}} 当成「缺字段」清空，
    # 段落里的文字没了就再也认不出占位图（图会原样留在成品里）。先在模板
    # 副本上换图，再让 engine.fill 填其余字段，两步互不干扰。
    # 图卡标题（「分数段分布（份）」等）写在 Word 里，图本身不画标题；
    # 四张图统一 88.5×59mm（约 1.38:1），与模板图卡 8.85cm×5.9cm 的显示尺寸一致；
# 图里字号仍按 88.5mm 原尺寸给（NATIVE_CHART_W_MM），窄了才同比缩。
    doc = Document(str(template))
    gains = stats.get("收获") or []
    replaced = _replace_placeholder_pictures(doc, {
        "{{图:分数段}}": _chart_score_bands(stats.get("分数段") or [],
                                           CHART_W_MM, CHART_H_MM),
        "{{图:等第}}": _chart_grade_bars(stats.get("定级") or [],
                                         CHART_W_MM, CHART_H_MM),
        "{{图:维度}}": _chart_dimensions(stats.get("平均分"),
                                         CHART_W_MM, CHART_H_MM,
                                         stats.get("维度") or None),
        "{{图:收获}}": _gap_chart(gains, CHART_W_MM, CHART_H_MM)
        if gains else _chart_empty(CHART_W_MM, CHART_H_MM),
    })
    # 图上再叠一层「填字」：先把换好图的文档写到临时文件，fill 读临时文件
    # 写 dst，dst 一次成形（引擎保证永远不改模板本身）
    with tempfile.TemporaryDirectory() as tmp:
        staged = Path(tmp) / "charts.docx"
        doc.save(str(staged))
        data = summary_data(stats, facts, entries)
        result = fill.render_docx(staged, dst, data)
    # engine.fill 不认 `图:` 键；换图之后模板里已经不该再有这类占位符，
    # 万一模板又加了新图而代码没跟上，missing 里会照实报出来，方便发现。
    result["charts"] = replaced
    return result


# 图卡显示宽 8.85cm 时按原尺寸画，比这更窄就整体缩小（字号、描边同比缩放），
# 否则 5cm 宽的缩略图里 6.5pt 的字只剩 3pt，打出来是灰线。
NATIVE_CHART_W_MM = 88.5

# --------------------------------------------------------------------------
# 图表（Pillow 手绘 PNG，插进 docx）
# --------------------------------------------------------------------------
#
# 为什么不用 Word 图表对象：图表对象要灌 chart XML，坑多且难看；Pillow
# 画出来的 PNG 拷到哪儿都一样，200dpi 打印也够锐。画布单位统一用 mm，
# _px() 负责换算成像素（含 _SS 倍超采样，最后 LANCZOS 缩回去，边缘干净）。
#
# 三条硬规矩（用户 2026-12 提的）：
# 1. 黑白打印可用：不用颜色区分数据。相邻柱一深一浅、柱顶写数字、
#    0 份的柱画一条浅灰细条，复印成灰阶也能读出各柱高低。
# 2. 图内不画标题：标题已经在 Word 图卡的 card_header 里，图里只画图形本体。
# 3. 不新增依赖：只用 Pillow。

_INK = (26, 35, 46)
_MUTED = (110, 122, 134)
_GRID = (232, 237, 243)
_BAR_FILL = ((70, 78, 90), (156, 166, 179))   # 相邻柱一深一浅（灰阶差 ≈ 75）
# 条形图各行不区分色相，只靠长度读数据；深浅交替只为让五行的节奏一致。
_BAR_ROWS = ((60, 68, 80), (104, 114, 126))
_EMPTY = (150, 158, 168)                       # 0 份柱的浅灰细条
_VALUE = (38, 46, 58)                        # 柱顶数字（近黑，复印后也清楚）

# 04 问卷第二题「参加本次活动您的收获有哪些」的勾选项（多选，问卷顺序即展示顺序）。
# 统计时按「包含」匹配原文，前后空格不提要求；选项改名时这里跟着改。
SURVEY_GAINS = ("放松心情，开心快乐", "认识新朋友/新邻居", "了解社区政策/服务信息",
                "学知识/长技能", "参与了社区发展建设")

# 「收获勾选率」横向条形图的默认尺寸（与其它图同尺寸，方便对齐；
# 字面值，不能用 CHART_*_MM，那两个常量在本段之后才定义）。
GAP_CHART_W_MM, GAP_CHART_H_MM = 88.5, 59.0

# 5 个评价维度（04 问卷五题，各题满分 20 分）。
DIMENSIONS = ("活动主题", "活动环节", "时间安排", "现场氛围", "人员态度")
DIMENSION_FULL = 20.0

_FONT_CACHE: dict[tuple[str, int], object] = {}
_FONT_CANDIDATES = {
    "regular": (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
        "C:/Windows/Fonts/msyh.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ),
    "bold": (
        "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
        "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
        "C:/Windows/Fonts/msyhbd.ttc",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    ),
}
# 字号换算：Pillow 按「像素 em」收字号，这里 1pt = 4/3px × 超采样倍数；
# 再乘 0.9 是因为 Noto/雅黑的汉字比同磅 Arial 更高，直接换算会顶格。
_PT_PX = 4 / 3
_GLYPH_K = 0.9
_SS = 4               # 超采样倍数
_DPI = 200            # 成品 PNG 的标称分辨率


def _font_for(width_mm: float, size_pt: float, weight: str = "regular"):
    """按图卡宽度缩字号：图比原生 88.5mm 窄多少，字号就缩多少（下限 3pt）。"""
    scale = min(1.0, width_mm / NATIVE_CHART_W_MM)
    return _font(max(3.0, round(size_pt * scale, 1)), weight)


def _font(size_pt: float, weight: str = "regular"):
    """取缓存字体；系统一个中文字体都没有时退回 PIL 内置位图字体。"""
    key = (weight, size_pt)
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    font = None
    px = max(6, int(round(size_pt * _PT_PX * _SS * _GLYPH_K)))
    for path in _FONT_CANDIDATES[weight]:
        try:
            font = ImageFont.truetype(path, px)
            break
        except OSError:
            continue
    font = font or ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def _px(mm: float) -> int:
    """mm → 像素（按成品 200dpi 算，1mm = 200/25.4 px）。"""
    return max(1, int(round(mm * 3.7795)))


class _Scaled:
    """按成品像素写坐标、落到 4 倍超采样画布上的 Draw 代理。

    只包住本模块用到的几个方法；坐标 / 线条宽度 / 圆角半径统一乘 _SS，
    绘图代码里就不用同时维护「成品 px」和「超采样 px」两套数字了。
    """
    _S = _SS

    def __init__(self, draw):
        self._draw = draw

    def text(self, xy, text, *, font=None, fill=None, anchor=None):
        self._draw.text((xy[0] * self._S, xy[1] * self._S), text, font=font,
                        fill=fill, anchor=anchor)

    def rectangle(self, box, fill=None, outline=None, width=1):
        self._draw.rectangle([x * self._S for x in box], fill=fill,
                             outline=outline, width=max(1, int(width * self._S)))

    def line(self, points, fill=None, width=1):
        """points 兼容 PIL 的两种写法：[x0, y0, x1, y1] 或 [(x, y), ...]。"""
        if points and not isinstance(points[0], (list, tuple)):
            points = [(points[i], points[i + 1]) for i in range(0, len(points), 2)]
        self._draw.line([(x * self._S, y * self._S) for x, y in points],
                        fill=fill, width=max(1, int(width * self._S)))

    def rounded_rectangle(self, box, radius=0, fill=None, outline=None, width=1):
        self._draw.rounded_rectangle([x * self._S for x in box],
                                     radius=int(radius * self._S), fill=fill,
                                     outline=outline,
                                     width=max(1, int(width * self._S)))


def _canvas(width_mm: float, height_mm: float) -> tuple:
    """开超采样画布，返回 (画布, 按成品像素写坐标的 Draw 代理)。"""
    img = Image.new("RGB", (_px(width_mm) * _SS, _px(height_mm) * _SS),
                    (255, 255, 255))
    return img, _Scaled(ImageDraw.Draw(img))


def _finish(img) -> io.BytesIO:
    """超采样画布一次性缩成 200dpi 成品 PNG，返回字节流。"""
    final = img.resize((img.width // _SS, img.height // _SS), Image.LANCZOS)
    buf = io.BytesIO()
    final.save(buf, "PNG", dpi=(_DPI, _DPI), optimize=True)
    buf.seek(0)
    return buf


def _fmt_band_label(label: str) -> str:
    """横轴区间名断成两行：图卡只有 5.6cm 宽，「80-89」正排会跟邻居挤上。"""
    return "\n".join(label.split("-"))


def _text_w(draw, text: str, font) -> int:
    """文本宽度（像素）；兼容没有 textbbox 的老版 Pillow。"""
    if hasattr(draw, "textbbox"):
        left, _, right, _ = draw.textbbox((0, 0), text, font=font)
        return right - left
    return draw.textlength(text, font=font)


def _fit_text(draw, label: str, width_px: int, start_pt: float, weight: str = "bold"):
    """字号逐级往下收，直到装进 width_px；再宽就截断加省略号。"""
    size = start_pt
    while size > 4.5:
        font = _font(size, weight)
        if _text_w(draw, label, font) <= width_px:
            return label, font
        size -= 0.5
    font = _font(4.5, weight)
    if _text_w(draw, label, font) <= width_px:
        return label, font
    while label and _text_w(draw, label + "…", font) > width_px:
        label = label[:-1]
    return f"{label}…", font


# 图卡图尺寸。两张并排的图卡内宽 8.66cm、高 4.4cm（见
# build_sat_summary_template 的 chart_h_cm）；下面这组是单卡 / 维度图的
# 默认值，保持 3.6:1，随便挑一处调用也不会把图拉变形。
CHART_W_MM, CHART_H_MM = 88.5, 59.0   # 与模板图卡内框一致（8.85×6.4cm）


def _chart_empty(width_mm: float = CHART_W_MM, height_mm: float = CHART_H_MM):
    """空数据兜底图：一行灰字，避免模板里留下一张全透明的占位图。"""
    img, draw = _canvas(width_mm, height_mm)
    draw.text((_px(width_mm) / 2, _px(height_mm) / 2), "本期暂无勾选数据",
              font=_font(7, "regular"), fill=_MUTED, anchor="mm")
    return _finish(img)


def _bar_chart(rows: list[tuple[str, float, str | None]], width_mm: float,
               height_mm: float):
    """竖向柱状图：柱高 + 柱顶数字，相邻柱一深一浅，0 份画浅灰细条。

    rows = [(横轴标签, 数值, 柱顶文字)]；柱顶文字为 None 时写数值本身。
    横向网格线只作高度参照，不参与读数（读数靠柱顶数字）。
    """
    img, draw = _canvas(width_mm, height_mm)
    rows = rows[:5]
    # 横轴标签最多两行（「80」/「89」），基线以上留出标签区，其余全画柱。
    # Noto CJK 的 em 框比字号大一圈（22px 字号 ascent 26px），行高按字号的
    # 1.25 倍估才不会被裁；标签区坐标仍是成品像素。
    scale = min(1.0, width_mm / NATIVE_CHART_W_MM)
    label_h = int(round(_font(4.5 * scale).size / _SS * 1.25)) * 2 + 2
    baseline = _px(height_mm) - label_h
    # 顶部只留 0.6mm：图不加标题，留 2.2mm 会让成图整体下沉、下半页更空
    plot = (_px(0.6), _px(0.6), _px(width_mm) - _px(0.6), baseline)
    span = max(1, plot[3] - plot[1])

    peak = max([value for _, value, _ in rows] or [0])
    # 纵轴刻度取 1/2/5×10^k 里的整齐档，最多 3 格：柱高按刻度折算，
    # 读图人不用在「2 格半」这种位置估数（份数本来就是整数）。
    step = next((factor for factor in (1, 2, 5, 10, 20, 50, 100, 200, 500, 1000)
                 if -(-peak // factor) <= 3), 1000)
    top = step * max(1, -(-peak // step))
    for index in range(1, top // step + 1):
        y = plot[3] - span * (index * step) / top
        draw.line([plot[0], y, plot[2], y], fill=_GRID, width=_px(0.12))

    slot = (plot[2] - plot[0]) / len(rows)
    bar_w = slot * 0.46
    # 最高柱只占 82%：柱顶要给「份数 + 占比」两行数字留位置，否则数字
    # 压在柱身上（深底深字）或顶出画布被裁。
    bar_span = span * 0.82
    for index, (label, value, caption) in enumerate(rows):
        cx = plot[0] + slot * (index + 0.5)
        x0, x1 = cx - bar_w / 2, cx + bar_w / 2
        if value > 0:
            y0 = plot[3] - max(_px(0.3), bar_span * value / top)
            draw.rectangle([x0, y0, x1, plot[3]], fill=_BAR_FILL[index % 2])
        else:
            # 0 份柱留一条浅灰细条：读得出「有这一档、是 0 份」，不会误当缺项
            y0 = plot[3] - _px(0.35)
            draw.rectangle([x0, y0, x1, plot[3]], fill=_EMPTY)
        shown, font = (caption, _font(5.5 * scale)) if caption is not None \
            else _fit_text(draw, str(value), int(slot * 0.95), 5.5 * scale)
        # 柱顶数字压在柱顶上方 0.9mm：挨太近会跟网格线粘在一起，复印后糊成一团
        draw.text((cx, y0 - _px(0.9)), shown, font=font,
                  fill=_VALUE if value else _MUTED, anchor="ms")
        font = _font(4.5 * scale)
        for line_no, piece in enumerate(_fmt_band_label(label).split("\n")):
            draw.text((cx, plot[3] + _px(0.25 + 0.25 * line_no)), piece,
                      font=font, fill=_MUTED, anchor="ma")
    # 基线压在最上层：柱顶挨着网格线时不至于借线读错
    draw.line([plot[0], plot[3], plot[2], plot[3]], fill=_INK, width=_px(0.15))
    return _finish(img)


def _chart_score_bands(bands: list[dict], width_mm: float = CHART_W_MM,
                       height_mm: float = CHART_H_MM):
    """分数段分布柱状图：横轴为 SCORE_BANDS 五档，柱高 = 份数，柱顶写份数。"""
    by_label = {str(band.get("标签")): int(band.get("份数") or 0) for band in bands or []}
    rows = [(label, by_label.get(label, 0), str(by_label.get(label, 0)))
            for label, _, _ in SCORE_BANDS]
    return _bar_chart(rows, width_mm, height_mm)


def _chart_grade_bars(grade_bands: list[dict], width_mm: float = CHART_W_MM,
                      height_mm: float = CHART_H_MM):
    """等第分布柱状图：柱顶写份数，数字下面再写占比——两份数据不用两条轴。"""
    by_label = {str(band.get("标签")): band for band in grade_bands or []}
    rows = []
    for label, _ in GRADE_BANDS:
        band = by_label.get(label) or {}
        count = int(band.get("份数") or 0)
        # 有份数写「3/33%」（份数/占比），单行不用两条轴，也不会压到柱身里；
        # 0 份只写「0」——写 0% 是废话
        shown = str(count) if not count else f"{count}/{float(band.get('占比') or 0) * 100:.0f}%"
        rows.append((label, count, shown))
    return _bar_chart(rows, width_mm, height_mm)


def _chart_dimensions(average: float | None, width_mm: float = CHART_W_MM,
                      height_mm: float = CHART_H_MM,
                      dims: list[float] | None = None):
    """条形图：5 个评价维度得分率（满分 20），条长 + 右侧数值。

    dims 是逐题平均分（5 个数，顺序同 DIMENSIONS）。问卷只录了总分时
    （dims 全空）按平均分等比分摊，并如实标出「分摊」——展示的是各维度
    在 20 分制下的相对水平，不是逐题统计；一份分数都没有时画空条、写「—」。
    """
    img, draw = _canvas(width_mm, height_mm)
    scale = min(1.0, width_mm / NATIVE_CHART_W_MM)
    # 左边维度名固定 11mm（汉字五列都排得下），右边「18.3 / 20」留 13.5mm；
    # 右边框贴边会被 Word 的单元格边线蹭掉，所以不跟着缩略一起缩
    name_w = _px(11.0)
    track_x0 = name_w
    track_x1 = _px(width_mm) - _px(13.5)
    top = _px(0.8)
    row_h = (_px(height_mm) - top * 2) / len(DIMENSIONS)
    if dims and len(dims) == len(DIMENSIONS):
        values = [float(value) for value in dims]
    elif average is not None:
        values = [average / 100.0 * DIMENSION_FULL] * len(DIMENSIONS)
    else:
        values = [None] * len(DIMENSIONS)
    label_pt = 7.5 * scale
    for index, (name, value) in enumerate(zip(DIMENSIONS, values)):
        cy = top + row_h * (index + 0.5)
        half = min(_px(1.05) * scale, row_h * 0.34)
        draw.text((_px(0.4), cy), name, font=_font(label_pt), fill=_INK, anchor="lm")
        # 浅色满长轨道 = 0~20 分刻度，条偏离左端多远就是得分率
        draw.rectangle([track_x0, cy - _px(0.06), track_x1, cy + _px(0.06)],
                       fill=_GRID)
        ratio = 0.0 if value is None else max(0.0, min(1.0, value / DIMENSION_FULL))
        if ratio > 0:
            draw.rectangle([track_x0, cy - half,
                            max(track_x0 + ratio * (track_x1 - track_x0),
                                track_x0 + half), cy + half],
                           fill=_BAR_ROWS[index % 2])
        value_pt = 6.5 * scale
        label = "—" if value is None else f"{_num_text(round(value, 1))} / {DIMENSION_FULL:g}"
        draw.text((track_x1 + _px(0.5), cy), label, font=_font(value_pt),
                  fill=_MUTED if value is None else _VALUE, anchor="lm")
    return _finish(img)


def _gap_chart(rows: list[list], width_mm: float = GAP_CHART_W_MM,
               height_mm: float = GAP_CHART_H_MM) -> io.BytesIO:
    """横向条形图：各选项勾选率（0~100）的条长 + 右侧「70%（7份）」。

    rows = [[选项文字, 勾选率百分比, 勾选份数], ...]，最多画 6 行。
    黑白打印靠条长和右侧文字读数，深浅交替只为隔行分开；图内不画标题。
    """
    img, draw = _canvas(width_mm, height_mm)
    rows = rows[:6]
    if not rows:
        return _finish(img)

    total_w = _px(width_mm)
    total_h = _px(height_mm)
    # 左边选项文字占 42%，右边数值区按最宽的一条实测留位
    label_w = _px(width_mm * 0.42)
    value_font = _font(5.5)
    value_texts = [f"{float(pct):.0f}%（{int(count)}份）" for _, pct, count in rows]
    # _Scaled 只代理绘图方法，量字宽要落到超采样画布上，再折回成品像素
    value_w = max(_text_w(draw._draw, text, value_font) for text in value_texts)
    value_w = -(-value_w // _SS)
    track_x0 = label_w
    track_x1 = max(track_x0 + _px(2.0), total_w - value_w - _px(0.9))
    top = _px(0.6)
    row_h = (total_h - top * 2) / len(rows)
    for index, ((label, pct, count), shown) in enumerate(zip(rows, value_texts)):
        cy = top + row_h * (index + 0.5)
        shown_label, font = _fit_text(draw._draw, str(label),
                                      (label_w - _px(0.4)) * _SS, 6.5, "regular")
        draw.text((_px(0.4), cy), shown_label, font=font, fill=_INK, anchor="lm")
        # 浅灰满长轨道 = 0~100% 刻度，条长即勾选率
        draw.rectangle([track_x0, cy - _px(0.06), track_x1, cy + _px(0.06)],
                       fill=_GRID)
        half = min(_px(1.0), row_h * 0.32)
        ratio = max(0.0, min(1.0, float(pct) / 100.0))
        if ratio > 0:
            bar_x1 = track_x0 + ratio * (track_x1 - track_x0)
            draw.rectangle([track_x0, cy - half,
                            max(bar_x1, track_x0 + _px(0.2)), cy + half],
                           fill=_BAR_ROWS[index % 2])
        draw.text((track_x1 + _px(0.5), cy), shown, font=value_font,
                  fill=_VALUE if count else _MUTED, anchor="lm")
    return _finish(img)


def _num_text(value) -> str:
    """统计量显示成整数/两位小数：94.0 显示 94，94.25 显示 94.25。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{number:g}" if abs(number - round(number)) < 1e-9 else f"{number:.2f}"


def _rank_text(bands: list[dict]) -> str:
    """一句话点评：占比最高 / 最低的档位，给管理者一个最短的读数。"""
    rows = [band for band in bands if band.get("份数")]
    if not rows:
        return "份数不足，暂不点评"
    top = max(rows, key=lambda band: band["份数"])
    bottom = min(rows, key=lambda band: band["份数"])
    text = f"最集中：{top['标签']}（{top['份数']} 份，占 {top['占比']:.0%}）"
    if bottom is not top:
        text += f"；占比最少：{bottom['标签']}（{bottom['份数']} 份）"
    return text


# --------------------------------------------------------------------------
# 占位图替换（内联图 / 浮动图都认，正文段落 + 表格单元格都扫）
# --------------------------------------------------------------------------

_W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
_PIC = "{http://schemas.openxmlformats.org/drawingml/2006/picture}"
_R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"


def _iter_paragraphs(container):
    """递归列出容器里所有段落：正文段落 + 每张表的物理单元格（含嵌套表）。

    按 w:tc 遍历而不是 row.cells：合并单元格在 row.cells 里会重复映射成
    同一对象，这里再用 id() 去重，确保每段只处理一次。
    """
    # 用元素本身去重，不用 id()：lxml 代理对象是临时创建的，id 可能被复用，
    # 会把本来不同的段落误判成「已处理过」而漏掉（实测 4 个占位图只认出 1 个）。
    # 元素对象可哈希，且持有代理引用，不会被回收。
    seen: set = set()

    def walk(paras, tables):
        for para in paras:
            if para._p in seen:
                continue
            seen.add(para._p)
            yield para
        for table in tables:
            for row in table.rows:
                for tc in row._tr.tc_lst:
                    cell = _Cell(tc, table)
                    yield from walk(cell.paragraphs, cell.tables)

    yield from walk(container.paragraphs, container.tables)


def _swap_picture(doc, run, stream) -> bool:
    """把 run 里第一张图（内联 wp:inline 或浮动 wp:anchor）换成新 PNG。

    显示宽高一律沿用模板里的 cx/cy（wp:extent 与 a:ext 两处都写回），
    换图只换二进制和 rId，不会把版面撑到第二页。
    """
    drawing = next(iter(run._element.iter(_W + "drawing")), None)
    if drawing is None:
        return False
    graphic = next((node for node in drawing.iter()
                    if node.tag.endswith("}graphic")), None)
    if graphic is None:
        return False
    # 只换图形本体里的图，不碰文本框（txbx）里嵌的其它图片
    blip = next((node for node in graphic.iter()
                 if node.tag.endswith("}blip")), None)
    if blip is None:
        return False
    frame = next((node for node in drawing.iter()
                  if node.tag in (f"{_W}inline", f"{_W}anchor")), None)

    blip.set(f"{_R}link", "")
    for child in list(blip):
        blip.remove(child)          # 去掉模板里的提亮/对比度等效果子节点

    stream.seek(0)
    before = set(run.part.rels)
    rid, _image = run.part.get_or_add_image(stream)
    blip.set(f"{_R}embed", rid)

    # 老占位图没人引用了：旧 rId 链回删，docx 里不留 1×1 透明的垃圾图
    for old_rid in before - set(run.part.rels):
        if old_rid != rid:
            run.part.drop_rel(old_rid)

    # 尺寸：cx/cy 取模板里定好的显示尺寸；没写（全 0）才退回图片原生像素
    # （EMU/mm 换算）。Word 要求这两处尺寸一致，否则图被拉扁。
    size = None
    for node in drawing.iter():
        if node.tag in (f"{_W}extent", f"{_A}ext"):
            cx, cy = int(node.get("cx") or 0), int(node.get("cy") or 0)
            if size is None:
                size = (cx, cy)
            break
    if not size or not size[0] or not size[1]:
        image = _DocxImage.from_blob(stream.getvalue())
        size = (int(round(image.width / _DPI * 914400)),
                int(round(image.height / _DPI * 914400)))
    for node in drawing.iter():
        if node.tag in (f"{_W}extent", f"{_A}ext"):
            node.set("cx", str(size[0]))
            node.set("cy", str(size[1]))
    if frame is not None:
        # 同尺寸换图，锚点位置（relativeFrom + 偏移）原样不动，这里显式
        # 回写一次，防某些生成器把 extent 写成 0 后 Word 按图片原生比例排版
        frame.set("cx", str(size[0]))
        frame.set("cy", str(size[1]))
    return True


def _replace_placeholder_pictures(doc, charts: dict) -> int:
    """把段落文字是 {{图:xx}} 的占位图，换成 charts[占位符] 画出来的 PNG。

    模板里的占位图挂在「段落文字 = 占位符」的那个段落的某个 run 上（内联
    或浮动都行）。先删掉该段除图片外的 run（占位文字不能再出现在成品里），
    再把图换成新 PNG。返回换成功的张数，调用方可据此记日志。
    """
    replaced = 0
    for para in _iter_paragraphs(doc):
        stem = re.split(r"[（(]", para.text.strip(), maxsplit=1)[0].strip()
        stream = charts.get(stem)
        if stream is None:
            stream = charts.get(para.text.strip())
        if stream is None:
            continue
        target = None
        for run in list(para.runs):
            if run._element.findall(f".//{_W}drawing"):
                target = run
                continue
            # 图片 run 之外的纯文字 run（占位符字面量）全删，否则成品里残留 {{图:xx}}
            run._element.getparent().remove(run._element)
        if target is None:
            continue
        if _swap_picture(doc, target, stream):
            replaced += 1
    return replaced


# --------------------------------------------------------------------------
# 入口
# --------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="满意度分数录入与统计")
    parser.add_argument("--activity", required=True,
                        help="活动目录（可用 项目名/活动名 简写）")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--list", action="store_true",
                       help="列出问卷照片，生成/更新 scores.json")
    group.add_argument("--fill", action="store_true",
                       help="按 scores.json 统计并填汇总表")
    parser.add_argument("--out", help=f"汇总表输出路径，默认 <活动>/{SUMMARY_NAME}")
    args = parser.parse_args(argv)

    act_dir = activity_facts.resolve_activity(args.activity)
    if act_dir is None:
        print(f"活动目录不存在：{args.activity}", file=sys.stderr)
        return 1

    if args.list:
        entries, path = write_scores(act_dir)
        print(json.dumps(entries, ensure_ascii=False, indent=2))
        print(f"\n已写入 {path}（{len(entries)} 条），改完分数后加 --fill 统计",
              file=sys.stderr)
        return 0

    entries = load_scores(act_dir)
    if not entries:
        print(f"没有分数文件：{scores_path(act_dir)}；先跑 --list", file=sys.stderr)
        return 1

    stats = summarize(entries)
    for issue in stats["issues"]:
        print(f"提示：{issue}", file=sys.stderr)
    if not stats["份数"]:
        print("一份分数都没录，无法统计", file=sys.stderr)
        return 3

    dst = Path(args.out).expanduser() if args.out else act_dir / SUMMARY_NAME
    try:
        result = render_summary(stats, _facts(act_dir), dst)
    except FileNotFoundError as exc:
        print(f"填汇总表失败：{exc}", file=sys.stderr)
        return 2

    print(json.dumps({key: stats[key] for key in
                      ("份数", "总得分", "平均分", "满意率", "评定等级")},
                     ensure_ascii=False, indent=2))
    print(f"\n已写入 {dst}（填充 {result['filled']} 处，"
          f"未匹配 {len(result['missing'])} 个）", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
