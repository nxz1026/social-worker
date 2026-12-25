"""自然语言任务与 v7 服务单元模糊匹配器。"""
from __future__ import annotations

import re
from typing import Any

_TASK_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("plan", ("计划书", "活动方案", "策划书", "策划案", "方案")),
    ("brief", ("简报", "新闻稿", "推文", "报道")),
    ("summary", ("总结报告", "活动总结", "总结")),
    ("supervision", ("监督记录", "督导记录", "监委会记录")),
    ("notice", ("活动通知", "通知")),
)

_CLEAN_RE = re.compile(r"[\s\-_—·.,，。！？!?：:；;（）()\[\]【】「」『』“”\"'、/]+")


def resolve_task(text: str) -> str:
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
    dirname = str(entry.get("dirname") or entry.get("title") or "")
    name = str(entry.get("name") or entry.get("title") or "")
    code = str(entry.get("code") or "")
    project = str(entry.get("project") or "")
    p_short = str(entry.get("project_short") or "")
    target_norm = _normalize(f"{dirname} {name} {code}")
    proj_norm = _normalize(f"{project} {p_short}")
    tokens = [t for t in (_normalize(tok) for tok in re.split(r"[\s\-_/]+", query_raw)) if t]

    score = 0.0
    if q_norm in (_normalize(dirname), _normalize(name)) or (code and q_norm == _normalize(code)):
        score += 120.0
    elif q_norm in _normalize(dirname) or q_norm in _normalize(name):
        score += 80.0
    elif q_norm in target_norm:
        score += 65.0
    elif code and q_norm in _normalize(code):
        score += 75.0
    if tokens:
        hit_cnt = sum(1 for tok in tokens if tok in target_norm or tok in proj_norm)
        score += 35.0 * (hit_cnt / len(tokens))
    q_bg, t_bg = _bigrams(q_norm), _bigrams(target_norm)
    if q_bg and t_bg:
        score += (len(q_bg & t_bg) / len(q_bg)) * 55.0
    if score < 25.0 and len(q_norm) >= 2:
        chars = set(q_norm)
        ratio = sum(1 for ch in chars if ch in target_norm) / len(chars)
        if ratio >= 0.75:
            score += ratio * 35.0
    if score < 20.0:
        return 0.0
    if project_hint:
        ph = _normalize(project_hint)
        if ph and ph in (_normalize(project), _normalize(p_short)):
            score += 22.0
        elif ph and ph in proj_norm:
            score += 14.0
    return round(score + 8.0, 2)


def _collect_candidates(user: dict, *, conn=None) -> list[dict[str, Any]]:
    if conn is None:
        return []
    from api.routes.v7_common import allowed_project_keys
    from engine.v7 import repo as _v7_repo

    allowed = allowed_project_keys(user)
    out: list[dict[str, Any]] = []
    for p in _v7_repo.list_projects(conn, allowed_projects=allowed):
        pname = str(p.get("name") or p.get("slug") or "")
        pshort = str(p.get("short_name") or p.get("slug") or pname)
        for u in _v7_repo.list_units(conn, p["id"]):
            title = str(u.get("title") or u.get("legacy_dirname") or "")
            out.append({
                "unit_id": u["id"],
                "project_id": p["id"],
                "project": pname,
                "project_short": pshort,
                "dirname": str(u.get("legacy_dirname") or title),
                "name": title,
                "code": str(u.get("code") or ""),
                "unit_kind": str(u.get("unit_kind") or "activity"),
                "workflow_stage": str(u.get("workflow_stage") or "draft"),
                "exists": True,
            })
    return out


def resolve_activity(
    query: str,
    user: dict,
    *,
    conn=None,
    project_hint: str = "",
    include_planned: bool = True,
    limit: int = 5,
) -> dict[str, Any]:
    del include_planned
    q = str(query or "").strip()
    if not q:
        return {"status": "not_found", "best": None, "candidates": []}
    scored = []
    for entry in _collect_candidates(user, conn=conn):
        sc = _score_candidate(q, entry, project_hint)
        if sc > 0:
            scored.append({**entry, "score": sc})
    if not scored:
        return {"status": "not_found", "best": None, "candidates": []}
    scored.sort(key=lambda x: (-x["score"], x["project"], x["dirname"]))
    top = scored[:max(1, min(int(limit or 5), 10))]
    best = top[0]
    if len(top) == 1:
        return {"status": "unique", "best": best, "candidates": top}
    gap = best["score"] - top[1]["score"]
    if (best["score"] >= 60.0 and gap >= 12.0) or (best["score"] >= 35.0 and gap >= 18.0):
        return {"status": "unique", "best": best, "candidates": top}
    return {"status": "ambiguous", "best": None, "candidates": top}
