"""自然语言任务与活动模糊匹配器。

专为非技术社工设计：把「端午手工」「共治行动第一期」「反诈宣传」这类口语简称，
在当前用户有权限的项目中稳定定位到具体项目与活动目录；遇到重名/相近候选时返回
`ambiguous` 供前端展示一键消歧按钮，避免盲目误写。
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

_TASK_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("plan", ("计划书", "活动方案", "策划书", "策划案", "方案")),
    ("brief", ("简报", "新闻稿", "推文", "报道")),
    ("summary", ("总结报告", "活动总结", "总结")),
    ("supervision", ("监督记录", "督导记录", "监委会记录")),
    ("notice", ("活动通知", "通知")),
)

_CLEAN_RE = re.compile(r"[\s\-_—·.,，。！？!?：:；;（）()\[\]【】「」『』“”\"'、/]+")
_NOISE_WORDS = ("帮我", "生成", "写一份", "写个", "出一份", "出个", "做一份", "活动", "的", "第一期", "第二期", "第三期")


def resolve_task(text: str) -> str:
    """将口语文档类型映射到 /api/sw/run 支持的 task 枚举。"""
    s = str(text or "").strip().lower()
    if not s:
        return ""
    if s in ("plan", "brief", "summary", "supervision", "notice"):
        return s
    for task, kws in _TASK_KEYWORDS:
        if any(kw in s for kw in kws):
            return task
    return ""


def _normalize(text: str) -> str:
    return _CLEAN_RE.sub("", str(text or "").strip().lower())


def _bigrams(s: str) -> set[str]:
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def _strip_noise(q: str) -> str:
    out = q
    for w in ("帮我", "请帮我", "生成", "写一份", "写个", "出一份", "出个", "做一份", "的"):
        out = out.replace(w, "")
    return out.strip()


def _score_candidate(query_raw: str, entry: dict[str, Any], project_hint: str) -> float:
    q_norm = _normalize(_strip_noise(query_raw)) or _normalize(query_raw)
    if not q_norm:
        return 0.0

    dirname = str(entry.get("dirname") or "")
    name = str(entry.get("name") or "")
    code = str(entry.get("code") or "")
    project = str(entry.get("project") or "")
    p_short = str(entry.get("project_short") or "")
    indicator = str(entry.get("indicator") or "")

    target_norm = _normalize(f"{dirname} {name} {code} {indicator}")
    proj_norm = _normalize(f"{project} {p_short}")
    tokens = [t for t in (_normalize(tok) for tok in re.split(r"[\s\-_/]+", query_raw)) if t]

    score = 0.0
    # 1) 精确 / 子串匹配
    if q_norm == _normalize(dirname) or q_norm == _normalize(name) or (code and q_norm == _normalize(code)):
        score += 120.0
    elif q_norm in _normalize(dirname) or q_norm in _normalize(name):
        score += 80.0
    elif q_norm in target_norm:
        score += 65.0
    elif code and q_norm in _normalize(code):
        score += 75.0

    # 2) 分词全部命中
    if tokens:
        hit_cnt = sum(1 for tok in tokens if tok in target_norm or tok in proj_norm)
        score += 35.0 * (hit_cnt / len(tokens))

    # 3) 中文二元重叠（容错“端午手工” ↔ “08-端午节手工制作活动”）
    q_bg = _bigrams(q_norm)
    t_bg = _bigrams(target_norm)
    if q_bg and t_bg:
        overlap = len(q_bg & t_bg) / len(q_bg)
        score += overlap * 55.0

    # 4) 字符重叠兜底（极短词如“剪纸”“反诈”）
    if score < 25.0 and len(q_norm) >= 2:
        chars = set(q_norm)
        hit_chars = sum(1 for ch in chars if ch in target_norm)
        ratio = hit_chars / len(chars)
        if ratio >= 0.75:
            score += ratio * 35.0

    # 过滤无意义极低分项
    if score < 20.0:
        return 0.0

    # 5) 语境与活跃度加权
    if project_hint:
        ph = _normalize(project_hint)
        if ph and (ph == _normalize(project) or ph == _normalize(p_short)):
            score += 22.0
        elif ph and ph in proj_norm:
            score += 14.0

    if entry.get("exists"):
        score += 8.0
    stage = str(entry.get("workflow_stage") or "").lower()
    if stage in ("draft", "changes_requested"):
        score += 3.0
    elif stage == "submitted":
        score += 1.5
    return round(score, 2)


def _collect_candidates(user: dict, *, include_planned: bool = True) -> list[dict[str, Any]]:
    from api.deps import can_write, project_short
    from api.shared.domain import activity_yaml_data, project_allowed
    from engine import activities as _activities
    from engine import projects as _projects

    candidates: list[dict[str, Any]] = []
    for item in _projects.list_projects():
        if not project_allowed(user, item):
            continue
        p_name = str(item.get("name") or "")
        p_short = project_short(item)
        access = "write" if can_write(user, p_name) else "readonly"
        p_dir = Path(_projects.PROJECTS_ROOT) / p_name
        existing = _activities.list_existing_activities(p_dir)

        indicator_by_dir: dict[str, str] = {}
        unbuilt: list[dict[str, Any]] = []
        if include_planned and isinstance(item.get("data"), dict):
            try:
                planned = _activities.plan_activities(item["data"])
                paired, _missing, _extra = _activities.pair_planned(planned, existing)
                for p_item in paired:
                    actual = p_item.get("existing")
                    ind = str(p_item.get("indicator_name") or "")
                    if actual:
                        if ind:
                            indicator_by_dir[str(actual)] = ind
                    else:
                        unbuilt.append(p_item)
            except Exception:
                pass

        seen: set[str] = set()
        for dirname in existing:
            seen.add(dirname)
            act_dir = _projects.activity_dir(p_name, dirname)
            act = activity_yaml_data(act_dir)
            wf = act.get("workflow") if isinstance(act.get("workflow"), dict) else {}
            candidates.append({
                "project": p_name,
                "project_short": p_short,
                "access": access,
                "dirname": dirname,
                "name": str(act.get("活动名称") or act.get("name") or dirname),
                "code": str(act.get("code") or ""),
                "date": str(act.get("活动时间") or ""),
                "workflow_stage": str(wf.get("stage") or "draft"),
                "indicator": indicator_by_dir.get(dirname, ""),
                "exists": True,
            })

        if include_planned:
            for p_item in unbuilt:
                dirname = str(p_item.get("dirname") or "")
                if not dirname or dirname in seen:
                    continue
                seen.add(dirname)
                candidates.append({
                    "project": p_name,
                    "project_short": p_short,
                    "access": access,
                    "dirname": dirname,
                    "name": dirname,
                    "code": "",
                    "date": "",
                    "workflow_stage": "",
                    "indicator": str(p_item.get("indicator_name") or ""),
                    "exists": False,
                })
    return candidates


def resolve_activity(
    query: str,
    user: dict,
    *,
    project_hint: str = "",
    include_planned: bool = True,
    limit: int = 5,
) -> dict[str, Any]:
    """模糊定位活动。

    返回:
        {
          "status": "unique" | "ambiguous" | "not_found",
          "best": dict | None,
          "candidates": list[dict]
        }
    """
    q = str(query or "").strip()
    if not q:
        return {"status": "not_found", "best": None, "candidates": []}

    scored: list[dict[str, Any]] = []
    for entry in _collect_candidates(user, include_planned=include_planned):
        sc = _score_candidate(q, entry, project_hint)
        if sc > 0:
            scored.append({**entry, "score": sc})

    if not scored:
        return {"status": "not_found", "best": None, "candidates": []}

    scored.sort(key=lambda x: (-x["score"], 0 if x["exists"] else 1, x["project"], x["dirname"]))
    top = scored[:max(1, min(int(limit or 5), 10))]
    best = top[0]
    if len(top) == 1:
        return {"status": "unique", "best": best, "candidates": top}

    second = top[1]
    gap = best["score"] - second["score"]
    if best["score"] >= 60.0 and gap >= 12.0:
        return {"status": "unique", "best": best, "candidates": top}
    if best["score"] >= 35.0 and gap >= 18.0:
        return {"status": "unique", "best": best, "candidates": top}
    return {"status": "ambiguous", "best": None, "candidates": top}
