"""PPT 4 层框架 · 第 3 层：剧本策划（输出纯 JSON DeckSpec）。

不直接接触 python-pptx；所有版式参数、文案、要点与故事页均由本层按 Skill 约束组织。
"""
from __future__ import annotations

import copy
import inspect
import logging
from typing import Any, Callable

from .collector import collect_project_ppt_materials
from .skill import (
    PURPOSE_LABELS,
    build_planner_constraints_text,
    get_purpose_skill,
)

log = logging.getLogger("social-work.v7.ppt.planner")

_STORY_PROTECTED_PAYLOAD_KEYS = {
    "id",
    "occurred_date",
    "location",
    "target_audience",
    "actual_count",
    "volunteer_count",
    "satisfaction_score",
    "expense_total",
    "highlights",
    "notes",
    "photos",
    "subtitle",
    "story_label",
}


def _clip(text: str, limit: int) -> str:
    s = str(text or "").strip()
    if limit > 0 and len(s) > limit:
        return s[:limit]
    return s


def _story_bullets(
    act: dict[str, Any],
    *,
    prefer_notes: bool,
    max_chars: int,
    max_bullets: int,
) -> list[str]:
    if prefer_notes and act.get("notes"):
        raw = act["notes"]
    elif act.get("highlights"):
        raw = act["highlights"]
    elif act.get("notes"):
        raw = act["notes"]
    else:
        return ["现场已留存真实照片，可补充具体居民故事与成效数据。"]
    return [_clip(x, max_chars) for x in raw[:max_bullets] if str(x).strip()]


def _image_prompt(skill: dict[str, Any], title: str) -> str:
    tpl = str(skill.get("missing_photo_prompt") or "建议配图：{title} 现场互动 / 居民参与真实照片")
    try:
        return tpl.format(title=title)
    except Exception:  # noqa: BLE001 - 模板占位异常回退简单拼接
        return f"建议配图：{title} 现场互动 / 居民参与真实照片"


def _invoke_llm_plan_fn(
    llm_plan_fn: Callable[..., Any],
    deck_spec: dict[str, Any],
    constraints_text: str,
) -> Any:
    try:
        sig = inspect.signature(llm_plan_fn)
        params = list(sig.parameters.values())
    except Exception:  # noqa: BLE001
        return llm_plan_fn(deck_spec, constraints_text)

    positional: list[Any] = []
    kwargs: dict[str, Any] = {}
    has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params)
    consumed = 0
    for p in params:
        if p.kind in (inspect.Parameter.VAR_POSITIONAL, inspect.Parameter.VAR_KEYWORD):
            continue
        name = p.name
        if name in ("deck_spec", "spec", "deck"):
            val = deck_spec
        elif name in ("narrative_brief", "constraints", "constraints_text", "brief", "prompt", "context"):
            val = constraints_text
        else:
            val = deck_spec if consumed == 0 else constraints_text
            consumed += 1
        if p.kind == inspect.Parameter.KEYWORD_ONLY or (has_var_kw and p.kind == inspect.Parameter.POSITIONAL_OR_KEYWORD):
            kwargs[name] = val
        else:
            positional.append(val)
    if kwargs and positional:
        # 位置参数在前的普通函数优先整体位置调用，避免混用错位
        if all(
            p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
            for p in params[: len(positional)]
        ):
            return llm_plan_fn(*positional, **kwargs)
    return llm_plan_fn(*positional, **kwargs) if (positional or kwargs) else llm_plan_fn()


def _apply_story_override(
    slide: dict[str, Any],
    override: dict[str, Any],
    skill: dict[str, Any],
) -> None:
    if not isinstance(override, dict):
        return
    payload = slide.get("payload")
    if not isinstance(payload, dict):
        return
    override_payload = override.get("payload") if isinstance(override.get("payload"), dict) else {}
    new_title = override.get("title")
    if isinstance(new_title, str) and new_title.strip():
        slide["title"] = new_title.strip()

    new_prompt = override.get("image_prompt")
    if not (isinstance(new_prompt, str) and new_prompt.strip()):
        new_prompt = override_payload.get("image_prompt")
    if isinstance(new_prompt, str) and new_prompt.strip():
        payload["image_prompt"] = new_prompt.strip()

    new_bullets = override.get("bullets")
    if not isinstance(new_bullets, list):
        new_bullets = override_payload.get("bullets")
    if isinstance(new_bullets, list):
        max_chars = int(skill.get("max_bullet_chars") or 90)
        max_bullets = int(skill.get("max_bullets_per_slide") or 5)
        cleaned = [_clip(str(b), max_chars) for b in new_bullets if str(b).strip()]
        if cleaned:
            payload["bullets"] = cleaned[:max_bullets]

    # 真实事实字段由 planner 独占，任何 LLM 返回的 payload 覆盖都不触碰
    # （以上仅更新白名单字段，保护 _STORY_PROTECTED_PAYLOAD_KEYS）


def _apply_llm_result(
    deck_spec: dict[str, Any],
    result: Any,
    skill: dict[str, Any],
) -> None:
    if result is None:
        return
    story_slides = [s for s in deck_spec.get("slides", []) if s.get("layout") == "story_case"]
    if not story_slides:
        return

    updates: list[Any] | dict[str, Any] | None = None
    if isinstance(result, list):
        updates = result
    elif isinstance(result, dict):
        if isinstance(result.get("slides"), list):
            updates = result["slides"]
        elif isinstance(result.get("story_slides"), list):
            updates = result["story_slides"]
        elif isinstance(result.get("stories"), list):
            updates = result["stories"]
        elif isinstance(result.get("story_cases"), list):
            updates = result["story_cases"]
        else:
            # 可能为 {活动id: {title, bullets, image_prompt}} 映射
            updates = result

    if updates is None:
        return
    if isinstance(updates, list):
        has_layout = any(isinstance(u, dict) and u.get("layout") for u in updates)
        story_updates = [u for u in updates if isinstance(u, dict) and u.get("layout") == "story_case"]
        if has_layout and not story_updates:
            return
        source = story_updates if has_layout else updates
        by_id = {
            str((u.get("payload") or {}).get("id")): u
            for u in source
            if isinstance(u, dict) and (u.get("payload") or {}).get("id") is not None
        }
        if by_id:
            for slide in story_slides:
                oid = str((slide.get("payload") or {}).get("id") or "")
                if oid in by_id:
                    _apply_story_override(slide, by_id[oid], skill)
        else:
            for idx, slide in enumerate(story_slides):
                if idx < len(source) and isinstance(source[idx], dict):
                    _apply_story_override(slide, source[idx], skill)
        return
    if isinstance(updates, dict):
        for slide in story_slides:
            payload = slide.get("payload") or {}
            oid = str(payload.get("id") or "")
            candidate = updates.get(oid)
            if isinstance(candidate, dict):
                _apply_story_override(slide, candidate, skill)
            elif isinstance(updates.get("payload"), dict) and "id" in updates.get("payload", {}):
                pass


def build_deck_spec(
    materials: dict[str, Any],
    *,
    purpose: str = "evaluation",
    style: str = "务实",
    template_id: str = "huadu_classic",
    compact_max_10: bool = False,
    hide_expense_detail: bool = False,
    highlight_stories: bool = False,
    include_pending_slide: bool = False,
    custom_prompt: str = "",
    title: str = "",
    llm_plan_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    proj = materials.get("project") or {}
    included = materials.get("included") or []
    pending = materials.get("pending_units") or []
    stats = materials.get("stats") or {}
    skipped_count = int(materials.get("skipped_count") or 0)

    p_key = str(purpose or "evaluation").strip().lower()
    if p_key not in PURPOSE_LABELS:
        p_key = "evaluation"
    skill = get_purpose_skill(p_key)
    purpose_label = str(skill.get("label") or PURPOSE_LABELS.get(p_key) or p_key)

    proj_short = str(proj.get("short_name") or proj.get("name") or "项目")
    deck_title = (title or "").strip() or proj_short
    range_text = (
        f"{materials.get('date_start') or '起始'} — {materials.get('date_end') or '至今'}"
        if (materials.get("date_start") or materials.get("date_end"))
        else "全部已开展阶段"
    )
    footer_left = f"{proj_short}  |  统计区间：{range_text}  |  {purpose_label}"

    effective_hide_expense = bool(hide_expense_detail) or bool(skill.get("hide_expense_by_default"))
    max_bullet_chars = int(skill.get("max_bullet_chars") or 90)
    max_bullets = int(skill.get("max_bullets_per_slide") or 5)
    allow_empty_story = bool(skill.get("allow_empty_story_slide", False))
    story_focus = str(skill.get("story_focus") or "outcome")
    prefer_notes = bool(highlight_stories) or story_focus == "resident_voice"

    if allow_empty_story:
        candidate_acts = list(included)
    else:
        candidate_acts = [a for a in included if a.get("highlights") or a.get("notes") or a.get("photos")]
    max_detail = 4 if compact_max_10 else 8
    detail_acts = candidate_acts[:max_detail]

    constraints_text = build_planner_constraints_text(p_key, custom_prompt)

    slides: list[dict[str, Any]] = []

    # 1. 封面
    slides.append({
        "layout": "cover",
        "kicker": f"{proj.get('name') or proj_short} · {purpose_label}",
        "title": deck_title,
        "subtitle": f"写作风格：{style}  |  已纳入 {stats.get('activity_count', len(included))} 场已开展活动",
        "payload": {
            "project_short": proj_short,
            "project_name": str(proj.get("name") or ""),
            "purpose_label": purpose_label,
            "style": style,
            "range_text": range_text,
            "activity_count": stats.get("activity_count", len(included)),
        },
    })

    # 2. 总览 KPI
    kpis = [
        {"label": "已开展活动", "value": f"{stats.get('activity_count', len(included))} 场", "note": "按实绩硬校验"},
        {"label": "累计服务人次", "value": f"{stats.get('total_actual', 0)} 人次", "note": "现场实到汇总"},
        {"label": "志愿者参与", "value": f"{stats.get('total_volunteers', 0)} 人次", "note": "多方协同参与"},
        {
            "label": "平均满意度",
            "value": f"{stats.get('avg_satisfaction')} 分" if stats.get("avg_satisfaction") is not None else "待补评分",
            "note": "服务对象测评",
        },
    ]
    if not effective_hide_expense:
        kpis.append({
            "label": "已发生经费",
            "value": f"¥{float(stats.get('total_expense') or 0):.0f}",
            "note": "已录入报销汇总",
        })

    summary_lines = [
        f"• 纳入专题图文页的活动：{len(detail_acts)} 场（仅展示有真实速记、亮点或现场照片的活动，杜绝空凑页）",
        "• 其余已开展活动已全部汇总在下一页执行清单中，确保数据完整可核对",
    ]
    if pending:
        summary_lines.append(f"• 另有 {len(pending)} 场待开展 / 排期中活动，未计入上方执行统计")

    slides.append({
        "layout": "kpi_overview",
        "kicker": "总览 · 实绩",
        "title": f"阶段实绩：{stats.get('activity_count', len(included))} 场已开展活动，累计服务 {stats.get('total_actual', 0)} 人次",
        "subtitle": f"已自动排除 {skipped_count} 场未开展或超出时间范围的活动",
        "payload": {
            "kpis": kpis,
            "summary_lines": summary_lines,
            "hide_expense_detail": effective_hide_expense,
        },
    })

    # 3. 执行清单表
    show_rows = [
        {
            "occurred_date": act.get("occurred_date") or "",
            "title": act.get("title") or "",
            "location": act.get("location") or "",
            "actual_count": act.get("actual_count", 0),
            "expense_total": act.get("expense_total", 0.0),
        }
        for act in included[:10]
    ]
    slides.append({
        "layout": "table_list",
        "kicker": "执行 · 清单",
        "title": "已开展活动逐场交账",
        "subtitle": f"共 {len(included)} 场（表格最多展示前 10 场）",
        "payload": {
            "rows": show_rows,
            "hide_expense_detail": effective_hide_expense,
        },
    })

    # 4. 专题故事页（仅对有实质内容的活动）
    for act in detail_acts:
        act_title = str(act.get("title") or "")
        sub = (
            f"{act.get('occurred_date') or ''}  |  {act.get('location') or '待补地点'}  |  "
            f"服务对象：{act.get('target_audience') or '居民'}  |  实到 {act.get('actual_count', 0)} 人"
        )
        bullets = _story_bullets(
            act,
            prefer_notes=prefer_notes,
            max_chars=max_bullet_chars,
            max_bullets=max_bullets,
        )
        slides.append({
            "layout": "story_case",
            "kicker": "专题 · 实践故事",
            "title": act_title,
            "subtitle": sub,
            "payload": {
                "id": act.get("id"),
                "occurred_date": act.get("occurred_date") or "",
                "location": act.get("location") or "",
                "target_audience": act.get("target_audience") or "",
                "actual_count": act.get("actual_count", 0),
                "volunteer_count": act.get("volunteer_count", 0),
                "satisfaction_score": act.get("satisfaction_score"),
                "expense_total": act.get("expense_total", 0.0),
                "highlights": list(act.get("highlights") or []),
                "notes": list(act.get("notes") or []),
                "photos": list(act.get("photos") or []),
                "bullets": bullets,
                "image_prompt": _image_prompt(skill, act_title),
                "story_label": "居民故事" if prefer_notes else "执行亮点",
            },
        })

    # 5. 可选：待开展活动排期页
    if include_pending_slide and pending:
        slides.append({
            "layout": "pending_schedule",
            "kicker": "实施计划 · 待办排期",
            "title": f"近期收口：{len(pending)} 场活动待开展",
            "subtitle": "以下活动尚未发生，未计入上方执行统计",
            "payload": {
                "items": [
                    {
                        "id": u.get("id"),
                        "title": u.get("title") or "",
                        "occurred_date": u.get("occurred_date") or "",
                        "location": u.get("location") or "",
                    }
                    for u in pending[:8]
                ],
            },
        })

    # 6. 封底
    slides.append({
        "layout": "closing",
        "kicker": "",
        "title": "感谢聆听",
        "subtitle": "敬请各位领导批评指正",
        "payload": {
            "project_short": proj_short,
            "project_name": str(proj.get("name") or ""),
            "range_text": range_text,
        },
    })

    deck_spec: dict[str, Any] = {
        "title": deck_title,
        "template_id": template_id,
        "purpose": p_key,
        "style": style,
        "footer_left": footer_left,
        "narrative_brief": constraints_text,
        "slides": slides,
    }

    if llm_plan_fn is not None:
        try:
            snapshot = copy.deepcopy(deck_spec)
            result = _invoke_llm_plan_fn(llm_plan_fn, snapshot, constraints_text)
            _apply_llm_result(deck_spec, result, skill)
        except Exception as exc:  # noqa: BLE001 - 异常静默回退规则策划
            log.debug("llm_plan_fn 执行失败，回退规则策划：%s", exc)

    return deck_spec


def plan_project_ppt(conn: Any, project_id: str, **kwargs: Any) -> dict[str, Any]:
    """采集素材并生成 DeckSpec，供「先预览大纲 → 再渲染 PPTX」使用。"""
    unit_ids = kwargs.pop("unit_ids", None)
    date_start = kwargs.pop("date_start", None)
    date_end = kwargs.pop("date_end", None)
    materials = collect_project_ppt_materials(
        conn,
        project_id,
        unit_ids=unit_ids,
        date_start=date_start,
        date_end=date_end,
    )
    return build_deck_spec(materials, **kwargs)
