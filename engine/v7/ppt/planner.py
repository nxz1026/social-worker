"""PPT 4 层框架 · 第 3 层：剧本策划（输出纯 JSON DeckSpec）。

不直接接触 python-pptx；所有版式参数、文案、要点、数据来源与故事页均由本层按
Skill 约束确定性组织，可选最多 1 次 LLM 优化文案（严禁篡改真实事实字段）。
"""
from __future__ import annotations

import copy
import inspect
import json
import logging
from typing import Any, Callable

from .collector import _clean_text_list, _is_dirty_stub_or_header, collect_project_ppt_materials
from .skill import (
    PURPOSE_LABELS,
    build_planner_constraints_text,
    get_purpose_skill,
    get_readability_rules,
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

_BENTO_CYCLE = ("two_col", "asymmetric", "hero_top")


def _clip(text: str, limit: int) -> str:
    s = str(text or "").strip()
    if limit > 0 and len(s) > limit:
        cut = s[:limit]
        # 优先在句末标点处截断，避免半截话
        for sep in ("。", "；", "！", "，"):
            pos = cut.rfind(sep)
            if pos >= int(limit * 0.55):
                return cut[: pos + (1 if sep != "，" else 0)]
        return cut.rstrip("，、 ") + "…"
    return s


def _split_brief_excerpt(text: str) -> list[str]:
    s = str(text or "").strip()
    if not s:
        return []
    parts: list[str] = []
    for line in s.replace("\r", "\n").split("\n"):
        line = line.strip()
        if not line:
            continue
        for seg in line.replace("。", "。\n").replace("；", "；\n").split("\n"):
            seg = seg.strip()
            if seg:
                parts.append(seg)
    return parts


def _story_bullets(
    act: dict[str, Any],
    *,
    prefer_notes: bool,
    max_chars: int,
    max_bullets: int,
    allow_fallback: bool = True,
) -> list[str]:
    title = str(act.get("title") or "")
    raw: list[str] = []
    if prefer_notes and act.get("notes"):
        raw = _clean_text_list(list(act["notes"]), title=title)
    if not raw and act.get("highlights"):
        raw = _clean_text_list(list(act["highlights"]), title=title)
    if not raw and act.get("brief_excerpt"):
        raw = _clean_text_list(_split_brief_excerpt(str(act.get("brief_excerpt") or "")), title=title)
    if not raw and act.get("notes"):
        raw = _clean_text_list(list(act["notes"]), title=title)
    cleaned = [
        _clip(str(x), max_chars)
        for x in raw
        if str(x).strip() and not _is_dirty_stub_or_header(str(x), title=title)
    ]
    if cleaned:
        # 总字数软预算，避免双图窄卡底部溢出
        capped: list[str] = []
        used = 0
        total_budget = 255
        for item in cleaned[:max_bullets]:
            if capped and used + len(item) > total_budget:
                break
            capped.append(item)
            used += len(item)
        return capped
    if allow_fallback:
        return ["现场已留存真实照片，可补充具体居民故事与成效数据。"]
    return []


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

    new_notes = override.get("speaker_notes")
    if isinstance(new_notes, str) and new_notes.strip():
        slide["speaker_notes"] = _clip(new_notes, 250)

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


def _ensure_notes_len(text: str, fallback: str) -> str:
    s = str(text or "").strip()
    if not s:
        s = fallback
    if len(s) < 120:
        pad = "本页内容均以项目台账与原始留痕为依据，具体数字与材料可在现场逐项核对。"
        s = s + pad
    if len(s) < 120:
        s = s + "请各位结合汇报内容提出意见，便于后续补充完善。"
    if len(s) > 250:
        s = s[:250]
    return s


def _speaker_notes(layout: str, slide: dict[str, Any], ctx: dict[str, Any]) -> str:
    payload = slide.get("payload") or {}
    title = str(slide.get("title") or "")
    stats = ctx.get("stats") or {}
    act_count = stats.get("activity_count", ctx.get("included_count", 0))
    actual = stats.get("total_actual", 0)
    vol = stats.get("total_volunteers", 0)
    sat = stats.get("avg_satisfaction")
    sat_text = f"{sat} 分" if sat is not None else "待补评分"
    date_text = str(payload.get("occurred_date") or ctx.get("range_text") or "统计区间")
    loc_text = str(payload.get("location") or "活动地点")
    aud_text = str(payload.get("target_audience") or "居民")
    count_text = payload.get("actual_count", 0)
    if layout == "cover":
        base = (
            f"各位领导、各位同事，下面由我汇报{ctx.get('deck_title')}的阶段工作。"
            f"本次汇报围绕{ctx.get('purpose_label')}展开，统计区间为{ctx.get('range_text')}，"
            f"共纳入{act_count}场已开展活动。整体按实绩台账逐项交账，先看总览，再看落地案例、"
            "组织梯队、经费百分比与收口计划。"
        )
    elif layout == "kpi_overview":
        base = (
            f"先看阶段总览。本阶段共开展{act_count}场活动，累计服务{actual}人次，"
            f"志愿者参与{vol}人次，平均满意度{sat_text}。所有数字均来自已开展硬校验与现场台账，"
            "未开展或超范围活动已自动剔除，确保口径统一、可核对。"
        )
    elif layout == "alignment_2col":
        base = (
            "这一页左右对照看目标与落地：左侧列出项目指标与目标要求，右侧逐项列出已开展活动的交账情况，"
            "包括日期、地点、服务人数与经费。每一项都能回到原始台账和交付物核对，"
            "做到目标不悬空、执行有回音。"
        )
    elif layout == "story_case":
        bullets = [str(b).strip() for b in (payload.get("bullets") or []) if str(b).strip()]
        snippet = _clip(bullets[0], 55) if bullets else ""
        meta_parts = [date_text]
        if str(payload.get("location") or "").strip():
            meta_parts.append(f"在{loc_text}")
        if int(count_text or 0) > 0:
            meta_parts.append(f"实到{count_text}人")
        meta_str = "，".join(meta_parts)
        if snippet:
            base = (
                f"这一页聚焦具体实践案例：{title}。活动于{meta_str}。"
                f"核心进展为：{snippet}。相关内容与配图均来自活动原始留痕，可用于现场核对与经验复盘。"
            )
        else:
            base = (
                f"这一页聚焦具体实践案例：{title}。活动于{meta_str}，服务对象为{aud_text}。"
                "这里重点呈现现场记录与执行质量，相关留痕材料可随时溯源核对。"
            )
    elif layout == "org_tier_chart":
        base = (
            "这一页用四级治理梯队说明项目怎么组织起来：指导层把方向，统筹层做资源与进度协调，"
            "执行专班负责一线落地，共治参与主体包括居民骨干与志愿者。四层之间纵向贯通、各负其责，"
            "保证项目推进有序、责任可追溯。"
        )
    elif layout == "finance_percent":
        base = (
            f"经费部分只看百分比不看流水明细：当前预算执行率{stats.get('budget_exec_pct') or 0.0}%，"
            f"已开展任务占比{stats.get('completion_pct') or 0.0}%，其余为待执行或收口部分。"
            "进度条直观展示预算与任务完成度，具体金额与凭证保留在项目台账中，随时可查。"
        )
    elif layout == "timeline_with_reflection":
        base = (
            "最后看时间坐标与反思：上半区把待办排期或收口节点按时间轴排开，明确每项工作的日期与地点；"
            "下半区左侧梳理当前短板与待补项，右侧列出下一步计划。请各位重点看收口节点和需要协调支持的事项。"
        )
    elif layout == "table_list":
        base = (
            "这一页是已开展活动逐场交账清单，按日期、活动名称、地点、实到人数和决算金额排列。"
            "清单只纳入通过硬校验的活动，方便现场逐项核对，也便于后续抽查原始记录和报销凭证。"
        )
    elif layout == "pending_schedule":
        base = (
            "这一页列出近期待开展与排期中的活动，尚未发生，因此未计入前面的实绩统计。"
            "请关注每项活动的日期与地点，按计划推进并在活动结束后及时补齐速记、照片与决算材料。"
        )
    elif layout == "closing":
        base = (
            f"以上就是{ctx.get('deck_title')}的阶段汇报。整体数据、案例、组织梯队、经费百分比与收口计划"
            "均已按统一口径呈现，详细依据见各页数据来源与项目台账。感谢各位聆听，欢迎批评指正并提出宝贵意见。"
        )
    else:
        base = f"本页围绕{title}汇报项目阶段情况，数据均来自项目台账与原始留痕，便于现场核对。"
    return _ensure_notes_len(base, "本页围绕项目阶段情况汇报，数据均来自项目台账与原始留痕。")


def _data_sources_for(slide: dict[str, Any], ctx: dict[str, Any]) -> list[str]:
    layout = str(slide.get("layout") or "")
    payload = slide.get("payload") or {}
    stats = ctx.get("stats") or {}
    indicators = ctx.get("indicators") or []
    budget_lines = ctx.get("budget_lines") or []
    base = [str(x) for x in (stats.get("evidence_sources") or []) if str(x).strip()]

    if layout == "cover":
        return [
            f"项目基础信息：{ctx.get('proj_name') or ctx.get('proj_short')}",
            f"统计区间：{ctx.get('range_text')}",
            f"已开展活动硬校验台账：{stats.get('activity_count', ctx.get('included_count', 0))} 场",
        ]
    if layout == "kpi_overview":
        out = base[:3] or ["已开展活动硬校验台账", "现场实到与志愿者签到汇总"]
        if not payload.get("hide_expense_detail") and stats.get("total_expense") is not None:
            out = out + [f"活动决算与报销明细汇总（¥{float(stats.get('total_expense') or 0):.2f}）"]
        return out
    if layout == "alignment_2col":
        out = [
            f"项目指标表（{len(indicators)} 项）" if indicators else "项目目标与周期信息",
            "已开展活动硬校验台账（逐项交账）",
        ]
        if not payload.get("hide_expense_detail"):
            out.append(f"活动决算与报销明细汇总（¥{float(stats.get('total_expense') or 0):.2f}）")
        return out
    if layout == "story_case":
        out = [f"活动台账：{payload.get('occurred_date') or '日期待补'} {payload.get('location') or ''}".strip()]
        if payload.get("notes") or payload.get("highlights"):
            out.append("现场速记与活动亮点记录")
        if payload.get("brief_excerpt"):
            out.append("已生成 brief / summary 简报摘录")
        if payload.get("photos"):
            out.append("现场照片资产（blob 原图）")
        if not out:
            out.append("活动交付物留痕")
        return out
    if layout == "org_tier_chart":
        return ["项目组织架构与职责分工（泛化四级治理梯队）", "已开展活动执行台账"]
    if layout == "finance_percent":
        out = [f"预算行汇总（{len(budget_lines)} 条）"]
        out.append(f"项目总预算：¥{float(stats.get('total_budget') or 0):.2f}")
        out.append(f"已发生经费汇总：¥{float(stats.get('total_expense') or 0):.2f}")
        return out
    if layout == "timeline_with_reflection":
        out = ["待开展活动排期与项目收口计划", "当前短板与下一步工作安排"]
        out.extend(base[:2])
        return out
    if layout == "table_list":
        out = ["已开展活动硬校验台账", "活动决算与报销明细汇总"]
        return out
    if layout == "pending_schedule":
        return ["项目活动排期表"]
    if layout == "closing":
        return [f"统计区间：{ctx.get('range_text')}", "项目台账与交付物归档"]
    return base[:2] or ["项目台账"]


def _strip_bytes(obj: Any) -> Any:
    if isinstance(obj, (bytes, bytearray, memoryview)):
        return None
    if isinstance(obj, dict):
        out: dict[str, Any] = {}
        for k, v in obj.items():
            if isinstance(v, (bytes, bytearray, memoryview)):
                continue
            cleaned = _strip_bytes(v)
            if cleaned is None and v is not None:
                continue
            out[str(k)] = cleaned
        return out
    if isinstance(obj, list):
        out_list = []
        for item in obj:
            if isinstance(item, (bytes, bytearray, memoryview)):
                continue
            out_list.append(_strip_bytes(item))
        return out_list
    if isinstance(obj, tuple):
        return [_strip_bytes(x) for x in obj]
    return obj


def _llm_refine_deck(deck_spec: dict[str, Any], constraints_text: str) -> None:
    """最多 1 次 LLM JSON 调用优化各页文案；失败静默回退规则大纲。"""
    slides = deck_spec.get("slides") or []
    if not slides:
        return
    try:
        from engine import llm_client as _llm
    except Exception as exc:  # noqa: BLE001
        log.debug("导入 llm_client 失败，回退 0-Token 大纲：%s", exc)
        return

    brief_slides = []
    for s in slides:
        payload = s.get("payload") or {}
        brief_slides.append({
            "id": s.get("id"),
            "layout": s.get("layout"),
            "title": s.get("title"),
            "subtitle": s.get("subtitle"),
            "bullets": payload.get("bullets") or [],
            "image_prompt": payload.get("image_prompt") or "",
            "speaker_notes": s.get("speaker_notes") or "",
        })
    prompt = (
        "你是项目汇报 PPT 的文案编剧。请基于下面的 DeckSpec 幻灯片骨架，"
        "只优化每页的 title / bullets / image_prompt / speaker_notes，使其更适合口头汇报。"
        "严格禁止修改任何真实数字、金额、日期、百分比、统计口径，也不要输出 data_sources。"
        "speaker_notes 控制在 120-250 字，口语化、可直接照读。\n"
        f"{constraints_text}\n\n"
        "只返回 JSON 对象，格式："
        '{"slides":[{"id":"p01","title":"...","bullets":["..."],"image_prompt":"...","speaker_notes":"..."}]}\n'
        "待优化骨架：\n"
        + json.dumps(brief_slides, ensure_ascii=False)
    )
    try:
        content = _llm._chat(prompt)
        result = _llm._parse_json(content)
    except Exception as exc:  # noqa: BLE001 - 异常静默回退
        log.debug("PPT 单次 LLM 编剧失败，回退 0-Token 规则大纲：%s", exc)
        return

    updates = result.get("slides") if isinstance(result, dict) else None
    if not isinstance(updates, list):
        return
    by_id = {
        str(u.get("id")): u
        for u in updates
        if isinstance(u, dict) and u.get("id") is not None
    }
    for slide in slides:
        upd = by_id.get(str(slide.get("id")))
        if not isinstance(upd, dict):
            continue
        new_title = upd.get("title")
        if isinstance(new_title, str) and new_title.strip():
            slide["title"] = _clip(new_title, 60)
        payload = slide.get("payload")
        if isinstance(payload, dict):
            new_bullets = upd.get("bullets")
            if isinstance(new_bullets, list):
                cleaned = [_clip(str(b), 90) for b in new_bullets if str(b).strip()]
                if cleaned:
                    payload["bullets"] = cleaned[:5]
            new_prompt = upd.get("image_prompt")
            if isinstance(new_prompt, str) and new_prompt.strip():
                payload["image_prompt"] = new_prompt.strip()
        new_notes = upd.get("speaker_notes")
        if isinstance(new_notes, str) and new_notes.strip():
            slide["speaker_notes"] = _ensure_notes_len(
                new_notes, str(slide.get("speaker_notes") or "")
            )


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
    use_llm: bool = False,
) -> dict[str, Any]:
    proj = materials.get("project") or {}
    included = materials.get("included") or []
    pending = sorted(
        list(materials.get("pending_units") or []),
        key=lambda x: (
            str(x.get("occurred_date") or "").strip() or "9999-99-99",
            int(x.get("seq_no") or 0),
            str(x.get("title") or ""),
        ),
    )
    stats = materials.get("stats") or {}
    indicators = materials.get("indicators") or []
    indicator_progress = list(materials.get("indicator_progress") or [])
    hero_photo = materials.get("hero_photo")
    budget_lines = materials.get("budget_lines") or []
    skipped_count = int(materials.get("skipped_count") or 0)

    p_key = str(purpose or "evaluation").strip().lower()
    if p_key not in PURPOSE_LABELS:
        p_key = "evaluation"
    skill = get_purpose_skill(p_key)
    purpose_label = str(skill.get("label") or PURPOSE_LABELS.get(p_key) or p_key)
    readability = get_readability_rules()
    max_chars_per_slide = int(readability.get("max_chars_per_slide") or 600)
    max_body_pt = int(readability.get("min_body_pt") or 13)
    available_grids = list(readability.get("available_bento_grids") or _BENTO_CYCLE)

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

    photo_unit_count = sum(1 for a in included if a.get("photos"))
    if allow_empty_story:
        candidate_acts = list(included)
    else:
        candidate_acts = [
            a for a in included
            if a.get("photos")
            or _story_bullets(
                a,
                prefer_notes=prefer_notes,
                max_chars=max_bullet_chars,
                max_bullets=max_bullets,
                allow_fallback=False,
            )
        ]
    max_detail = 3 if compact_max_10 else 4
    with_photos = [a for a in candidate_acts if a.get("photos")]
    text_only = [a for a in candidate_acts if not a.get("photos")]
    if with_photos:
        picked = list(with_photos[:max_detail])
        if len(picked) < 2 and text_only:
            picked.extend(text_only[: 2 - len(picked)])
        picked_ids = {str(x.get("id")) for x in picked}
        detail_acts = [a for a in candidate_acts if str(a.get("id")) in picked_ids]
    else:
        detail_acts = text_only[: min(3, max_detail)]

    constraints_text = build_planner_constraints_text(p_key, custom_prompt)
    ctx = {
        "deck_title": deck_title,
        "purpose_label": purpose_label,
        "range_text": range_text,
        "stats": stats,
        "indicators": indicators,
        "budget_lines": budget_lines,
        "included_count": len(included),
        "proj_name": str(proj.get("name") or ""),
        "proj_short": proj_short,
    }

    slides: list[dict[str, Any]] = []

    def _slide(layout: str, *, kicker: str, stitle: str, subtitle: str,
               payload: dict[str, Any], bento_grid: str = "two_col") -> dict[str, Any]:
        if bento_grid not in available_grids:
            bento_grid = available_grids[0] if available_grids else "two_col"
        return {
            "layout": layout,
            "bento_grid": bento_grid,
            "kicker": kicker,
            "title": stitle,
            "subtitle": subtitle,
            "payload": payload,
        }

    def _add_cover() -> None:
        done = int(stats.get("activity_count", len(included)) or 0)
        total = int(stats.get("total_units", 0) or 0)
        comp_pct = float(stats.get("completion_pct") or (round(done / total * 100.0, 1) if total > 0 else 0.0))
        period_start = str(proj.get("period_start") or "").strip()
        period_end = str(proj.get("period_end") or "").strip()
        if period_start or period_end:
            period_text = f"{period_start or '起始'} 至 {period_end or '至今'}"
            sub_line = (
                f"项目周期：{period_text}  |  已完成 {done} / {total} 项（{comp_pct:.1f}%）"
                if total > 0
                else f"项目周期：{period_text}  |  已纳入 {done} 场已开展活动"
            )
        else:
            sub_line = (
                f"统计区间：{range_text}  |  已完成 {done} / {total} 项（{comp_pct:.1f}%）"
                if total > 0
                else f"统计区间：{range_text}  |  已纳入 {done} 场已开展活动"
            )
        hl_items: list[str] = []
        if indicators:
            hl_items.append(f"覆盖 {len(indicators)} 类核心指标")
        if photo_unit_count > 0:
            hl_items.append(f"实景留痕配图 {photo_unit_count} 场")
        total_actual = int(stats.get("total_actual") or 0)
        if total_actual > 0:
            hl_items.append(f"已登记实到 {total_actual} 人次")
        if pending:
            hl_items.append(f"后程待开展排期 {len(pending)} 场")
        slides.append(_slide(
            "cover",
            kicker=f"{proj.get('name') or proj_short} · {purpose_label}",
            stitle=deck_title,
            subtitle=sub_line,
            payload={
                "project_short": proj_short,
                "project_name": str(proj.get("name") or ""),
                "purpose_label": purpose_label,
                "style": style,
                "range_text": range_text,
                "activity_count": done,
                "cover_highlights": {
                    "eyebrow": f"{purpose_label} · 阶段进展",
                    "hero_num": f"{done}",
                    "hero_unit": f"/ {total} 项" if total > 0 else "场已开展",
                    "pct": comp_pct,
                    "items": hl_items[:3] or ["台账口径一致、原生可编辑"],
                },
            },
        ))

    def _add_kpi_overview() -> None:
        done = int(stats.get("activity_count", len(included)) or 0)
        total = int(stats.get("total_units", 0) or 0)
        comp_pct = float(stats.get("completion_pct") or (round(done / total * 100.0, 1) if total > 0 else 0.0))
        total_actual = int(stats.get("total_actual") or 0)
        total_vol = int(stats.get("total_volunteers") or 0)
        avg_sat = stats.get("avg_satisfaction")
        budget_exec_pct = stats.get("budget_exec_pct")

        kpis: list[dict[str, Any]] = [
            {
                "label": "任务完成",
                "value": f"{done} / {total}" if total > 0 else f"{done} 场",
                "pct": comp_pct if total > 0 else None,
                "note": f"完成率 {comp_pct:.1f}%" if total > 0 else "按实绩硬校验",
            }
        ]
        if total_actual > 0:
            kpis.append({"label": "累计服务人次", "value": f"{total_actual} 人次", "note": "现场实到汇总"})
        else:
            kpis.append({"label": "已开展活动", "value": f"{done} 场", "note": "按实绩硬校验"})
        if avg_sat is not None:
            kpis.append({"label": "平均满意度", "value": f"{avg_sat} 分", "note": "服务对象测评"})
        if total_vol > 0:
            kpis.append({"label": "志愿者参与", "value": f"{total_vol} 人次", "note": "多方协同参与"})
        if (
            not effective_hide_expense
            and budget_exec_pct is not None
            and float(budget_exec_pct) > 0
        ):
            b_pct = float(budget_exec_pct)
            kpis.append({
                "label": "预算执行率",
                "value": f"{b_pct:.1f}%",
                "pct": b_pct,
                "note": "已录入决算占比",
            })
        fallbacks = [
            {"label": "实景留痕活动", "value": f"{photo_unit_count} 场", "note": "含现场原图 / 简报图"},
            {"label": "项目指标类别", "value": f"{len(indicators)} 类", "note": "对标项目目标表"},
            {"label": "后程待办排期", "value": f"{len(pending)} 场", "note": "尚未发生不计实绩"},
        ]
        for fb in fallbacks:
            if len(kpis) >= 4:
                break
            if fb["label"] not in {k["label"] for k in kpis}:
                kpis.append(fb)
        kpis = kpis[:4]

        anchor_lines = [
            f"纳入专题图文页 {len(detail_acts)} 场（优先展示含现场照片与实质记录的活动），其余 {max(0, done - len(detail_acts))} 场见交账清单。",
        ]
        if pending:
            anchor_lines.append(f"另有 {len(pending)} 场待开展 / 排期中活动，未计入上方执行统计。")
        else:
            anchor_lines.append("当前统计区间内所有已开展活动均已纳入核对口径。")

        title_stat = f"累计服务 {total_actual} 人次" if total_actual > 0 else f"指标完成率 {comp_pct:.1f}%"
        slides.append(_slide(
            "kpi_overview",
            kicker="总览 · 实绩",
            stitle=f"阶段实绩：{done} 场已开展，{title_stat}",
            subtitle=f"已自动排除 {skipped_count} 场未开展或超出时间范围的活动",
            payload={
                "kpis": kpis,
                "anchor_card": {
                    "title": "阶段盘点与实物留痕",
                    "lines": anchor_lines,
                },
                "hero_photo": dict(hero_photo) if isinstance(hero_photo, dict) else None,
                "summary_lines": [f"• {x}" for x in anchor_lines],
                "hide_expense_detail": effective_hide_expense,
            },
        ))

    def _add_alignment_2col() -> None:
        done = int(stats.get("activity_count", len(included)) or 0)
        total = int(stats.get("total_units", len(included)) or 0)
        comp_pct = float(stats.get("completion_pct") or (round(done / total * 100.0, 1) if total > 0 else 0.0))
        left_items: list[str] = []
        for ind in indicators[:7]:
            name = str(ind.get("name") or "指标").strip()
            units = ind.get("target_units", 0)
            sessions = ind.get("target_sessions", 0)
            people = ind.get("target_people", 0)
            budget = float(ind.get("planned_budget") or 0.0)
            line = f"{name}：目标 {units} 场"
            if int(sessions or 0) > 1:
                line += f" / {sessions} 次"
            if int(people or 0) > 0:
                line += f"，覆盖 {people} 人"
            if budget > 0 and not effective_hide_expense:
                line += f"，预算 ¥{budget:.0f}"
            left_items.append(_clip(line, 56))
        if not left_items:
            period = f"{proj.get('period_start') or '起始'} 至 {proj.get('period_end') or '至今'}"
            left_items = [
                f"项目周期：{period}",
                f"项目活动总数：{total} 场，已完成 {done} 场",
                f"服务覆盖：累计服务 {stats.get('total_actual', 0)} 人次",
            ]
            if not effective_hide_expense and float(stats.get("total_budget") or 0) > 0:
                left_items.append(f"项目预算：¥{float(stats.get('total_budget') or 0):.0f}")
        right_items: list[str] = []
        for act in included[:9]:
            parts = [
                str(act.get("occurred_date") or "日期待补"),
                str(act.get("title") or ""),
            ]
            loc = str(act.get("location") or "").strip()
            if loc:
                parts.append(loc)
            act_cnt = int(act.get("actual_count") or 0)
            if act_cnt > 0:
                parts.append(f"实到 {act_cnt} 人")
            exp_val = float(act.get("expense_total") or 0.0)
            if not effective_hide_expense and exp_val > 0:
                parts.append(f"决算 ¥{exp_val:.0f}")
            right_items.append(_clip("｜".join(parts), 52))
        if not right_items:
            right_items = ["当前时间范围内暂无已开展活动记录，待后续补充交账。"]
        slides.append(_slide(
            "alignment_2col",
            kicker="目标 · 交账",
            stitle=f"对标项目指标：{done} / {total} 项逐项交账",
            subtitle=f"左：分项指标完成进度  |  右：已开展活动明细（共 {len(included)} 场）",
            payload={
                "left_title": "项目指标完成进度",
                "left_items": left_items,
                "indicator_bars": indicator_progress[:7],
                "indicator_total": {"done": done, "target": total, "pct": comp_pct} if indicator_progress else None,
                "right_title": "实际落地逐项交账",
                "right_items": right_items,
                "hide_expense_detail": effective_hide_expense,
            },
        ))

    def _add_table_list() -> None:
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
        slides.append(_slide(
            "table_list",
            kicker="执行 · 清单",
            stitle="已开展活动逐场交账",
            subtitle=f"共 {len(included)} 场（表格最多展示前 10 场）",
            payload={
                "rows": show_rows,
                "hide_expense_detail": effective_hide_expense,
            },
        ))

    def _add_story_cases() -> None:
        for idx, act in enumerate(detail_acts):
            act_title = str(act.get("title") or "")
            sub_parts: list[str] = []
            if str(act.get("occurred_date") or "").strip():
                sub_parts.append(str(act.get("occurred_date")))
            loc = str(act.get("location") or "").strip()
            if loc:
                sub_parts.append(loc)
            aud = str(act.get("target_audience") or "").strip()
            if aud:
                sub_parts.append(f"服务对象：{aud}")
            act_cnt = int(act.get("actual_count") or 0)
            if act_cnt > 0:
                sub_parts.append(f"实到 {act_cnt} 人")
            sub = "  |  ".join(sub_parts)
            bullets = _story_bullets(
                act,
                prefer_notes=prefer_notes,
                max_chars=max_bullet_chars,
                max_bullets=max_bullets,
            )
            photos = list(act.get("photos") or [])[:2]
            key_facts: list[tuple[str, str]] = [
                ("开展日期", str(act.get("occurred_date") or "日期待补")),
            ]
            if loc:
                key_facts.append(("活动地点", loc))
            if aud:
                key_facts.append(("服务对象", aud))
            if act_cnt > 0:
                key_facts.append(("实到人数", f"{act_cnt} 人"))
            vol_cnt = int(act.get("volunteer_count") or 0)
            if vol_cnt > 0:
                key_facts.append(("志愿者", f"{vol_cnt} 人"))
            key_facts.append(("核查状态", "已开展硬校验纳入"))
            grid = _BENTO_CYCLE[idx % len(_BENTO_CYCLE)]
            slides.append(_slide(
                "story_case",
                kicker="专题 · 实践故事",
                stitle=act_title,
                subtitle=sub,
                bento_grid=grid,
                payload={
                    "id": act.get("id"),
                    "occurred_date": act.get("occurred_date") or "",
                    "location": loc,
                    "target_audience": aud,
                    "actual_count": act_cnt,
                    "volunteer_count": vol_cnt,
                    "satisfaction_score": act.get("satisfaction_score"),
                    "expense_total": act.get("expense_total", 0.0),
                    "highlights": list(act.get("highlights") or []),
                    "notes": list(act.get("notes") or []),
                    "photos": photos,
                    "key_facts": [{"label": k, "value": v} for k, v in key_facts[:5]],
                    "brief_excerpt": str(act.get("brief_excerpt") or ""),
                    "bullets": bullets,
                    "image_prompt": _image_prompt(skill, act_title),
                    "story_label": "居民故事" if prefer_notes else "执行亮点",
                },
            ))

    def _add_org_tier_chart() -> None:
        tiers = [
            {
                "key": "guidance",
                "label": "指导层",
                "desc": "项目指导 / 督导单位：把方向、定标准、抓督导评估",
                "tags": ["方向把关", "督导评估"],
            },
            {
                "key": "council",
                "label": "统筹层",
                "desc": "项目统筹 / 社工机构：统筹资源、进度与质量",
                "tags": ["资源统筹", "进度管理"],
            },
            {
                "key": "teams",
                "label": "执行专班",
                "desc": "一线执行团队与志愿者：按计划落地活动与台账留痕",
                "tags": ["活动执行", "台账留痕"],
            },
            {
                "key": "residents",
                "label": "共治参与主体",
                "desc": "居民骨干与社区参与主体：共同参与、共同评价",
                "tags": ["居民参与", "共治共享"],
            },
        ]
        slides.append(_slide(
            "org_tier_chart",
            kicker="组织 · 梯队",
            stitle="四级治理梯队：纵向贯通、各负其责",
            subtitle="指导层 → 统筹层 → 执行专班 → 共治参与主体",
            payload={"tiers": tiers},
        ))

    def _add_finance_percent() -> None:
        budget_pct = stats.get("budget_exec_pct")
        completion_pct = float(stats.get("completion_pct") or 0.0)
        pending_pct = round(max(0.0, 100.0 - completion_pct), 1)
        b_pct_val = round(float(budget_pct or 0.0), 1)
        budget_val = f"{b_pct_val:.1f}%"
        cards = [
            {
                "label": "预算执行率",
                "value": budget_val,
                "pct": b_pct_val,
                "note": "已录入支出占总预算" if (budget_pct is not None and b_pct_val > 0) else "预算支出待归集录入",
            },
            {
                "label": "已开展任务占比",
                "value": f"{completion_pct:.1f}%",
                "pct": completion_pct,
                "note": f"已完成 {stats.get('activity_count', len(included))} / {stats.get('total_units', len(included))} 项",
            },
            {
                "label": "待执行占比",
                "value": f"{pending_pct:.1f}%",
                "pct": pending_pct,
                "note": "尚未开展 / 项目收口阶段",
            },
        ]
        bars = [
            {
                "label": "预算执行进度",
                "pct": b_pct_val,
                "note": (
                    "按项目总预算口径核算执行比例（金额明细备查）"
                    if (budget_pct is not None and b_pct_val > 0)
                    else "预算支出明细待归集录入，仅展示口径进度"
                ),
            },
            {
                "label": "任务完成进度",
                "pct": completion_pct,
                "note": f"已开展 {stats.get('activity_count', len(included))} 场 / 项目活动 {stats.get('total_units', len(included))} 场",
            },
        ]
        governance_notes = [
            "按协议口径分阶段核算，本页仅呈现百分比进度",
            "决算明细与报销凭证归档于项目台账，现场可逐项核查",
            "结合任务完成率动态跟踪后续场次资金执行",
        ]
        slides.append(_slide(
            "finance_percent",
            kicker="财务 · 百分比",
            stitle="经费与任务完成度：只看百分比进度",
            subtitle="仅呈现百分比指标与执行率进度条，不展示流水明细",
            payload={"cards": cards, "bars": bars, "governance_notes": governance_notes},
        ))

    def _add_timeline_with_reflection() -> None:
        nodes: list[dict[str, Any]] = []
        for u in pending[:4]:
            nodes.append({
                "date": str(u.get("occurred_date") or "日期待定"),
                "title": str(u.get("title") or ""),
                "location": str(u.get("location") or "地点待定"),
            })
        if not nodes:
            period_end = str(proj.get("period_end") or "收口阶段")
            nodes = [
                {"date": period_end, "title": "项目收口与台账归档", "location": "项目台账"},
                {"date": period_end, "title": "成效复盘与材料归档", "location": "项目档案"},
                {"date": period_end, "title": "结项验收与成果交付", "location": "验收材料"},
            ]
        gaps: list[str] = []
        if pending:
            gaps.append(f"尚有 {len(pending)} 场活动待开展，需按排期推进并补齐留痕")
        if stats.get("avg_satisfaction") is None:
            gaps.append("满意度评分尚未完整录入，需补齐服务对象测评")
        no_photo = sum(1 for a in included if not (a.get("photos") or []))
        if included and no_photo:
            gaps.append(f"{no_photo} 场活动缺少现场照片，需补充真实配图")
        if float(stats.get("total_budget") or 0) <= 0:
            gaps.append("项目预算行尚未配置，需补齐预算口径与执行依据")
        if not gaps:
            gaps.append("部分活动现场速记与照片仍可继续补充，便于后续复盘归档")
        next_steps = [
            "按时间轴推进待开展活动，结束后及时补齐速记、照片与决算",
            "逐项核对指标完成度与满意度测评，形成可追溯台账",
            "围绕短板补缺补漏，做好结项验收与成果归档准备",
        ]
        slides.append(_slide(
            "timeline_with_reflection",
            kicker="收口 · 反思",
            stitle="时间坐标线与短板反思：排期推进 + 下一步计划",
            subtitle="上半区：待办排期 / 收口节点  |  下半区：短板反思与下一步双卡",
            payload={
                "nodes": nodes,
                "gaps": gaps,
                "reflection_items": gaps,
                "next_steps": next_steps,
                "next_items": next_steps,
            },
        ))

    def _add_pending_schedule() -> None:
        if not pending:
            return
        if "timeline_with_reflection" in sequence:
            rest = pending[4:12]
            if not rest:
                return
            stitle = f"其余待办排期：{len(rest)} 场活动（续前页）"
            subtitle = "前 4 场已列于时间坐标线，以下为其余未开展排期，未计入实绩统计"
        else:
            rest = pending[:8]
            stitle = f"近期收口：{len(pending)} 场活动待开展"
            subtitle = "以下活动尚未发生，未计入上方执行统计"
        slides.append(_slide(
            "pending_schedule",
            kicker="实施计划 · 待办排期",
            stitle=stitle,
            subtitle=subtitle,
            payload={
                "items": [
                    {
                        "id": u.get("id"),
                        "title": u.get("title") or "",
                        "occurred_date": u.get("occurred_date") or "",
                        "location": u.get("location") or "",
                    }
                    for u in rest
                ],
            },
        ))

    def _add_closing() -> None:
        slides.append(_slide(
            "closing",
            kicker="",
            stitle="感谢聆听",
            subtitle="敬请各位领导批评指正",
            payload={
                "project_short": proj_short,
                "project_name": str(proj.get("name") or ""),
                "range_text": range_text,
            },
        ))

    builders: dict[str, Callable[[], None]] = {
        "cover": _add_cover,
        "kpi_overview": _add_kpi_overview,
        "alignment_2col": _add_alignment_2col,
        "table_list": _add_table_list,
        "story_case": _add_story_cases,
        "org_tier_chart": _add_org_tier_chart,
        "finance_percent": _add_finance_percent,
        "timeline_with_reflection": _add_timeline_with_reflection,
        "pending_schedule": _add_pending_schedule,
        "closing": _add_closing,
    }

    sequence = list(skill.get("default_sequence") or [])
    if not sequence:
        sequence = ["cover", "kpi_overview", "closing"]
    for layout_name in sequence:
        if layout_name == "finance_percent" and effective_hide_expense:
            continue
        fn = builders.get(str(layout_name))
        if fn is None:
            log.warning("未知 PPT 版式，已跳过：%s", layout_name)
            continue
        fn()
    if include_pending_slide and pending and "pending_schedule" not in sequence:
        closing_idx = next((i for i, s in enumerate(slides) if s.get("layout") == "closing"), None)
        _add_pending_schedule()
        if closing_idx is not None and slides and slides[-1].get("layout") == "pending_schedule":
            p_slide = slides.pop()
            slides.insert(closing_idx, p_slide)

    # 统一补齐每页字段：id / bento_grid / data_sources / speaker_notes
    for idx, slide in enumerate(slides, start=1):
        slide["id"] = f"p{idx:02d}"
        slide.setdefault("bento_grid", "two_col")
        slide["data_sources"] = _data_sources_for(slide, ctx)
        if not slide.get("speaker_notes"):
            slide["speaker_notes"] = _speaker_notes(str(slide.get("layout") or ""), slide, ctx)

    deck_spec: dict[str, Any] = {
        "title": deck_title,
        "template_id": template_id,
        "purpose": p_key,
        "style": style,
        "footer_left": footer_left,
        "narrative_brief": constraints_text,
        "readability": {
            "min_body_pt": max_body_pt,
            "max_chars_per_slide": max_chars_per_slide,
        },
        "slides": slides,
    }

    if llm_plan_fn is not None:
        try:
            snapshot = copy.deepcopy(deck_spec)
            result = _invoke_llm_plan_fn(llm_plan_fn, snapshot, constraints_text)
            _apply_llm_result(deck_spec, result, skill)
        except Exception as exc:  # noqa: BLE001 - 异常静默回退规则策划
            log.debug("llm_plan_fn 执行失败，回退规则策划：%s", exc)
    elif use_llm:
        _llm_refine_deck(deck_spec, constraints_text)

    return _strip_bytes(deck_spec)


def render_from_deck_spec(
    deck_spec: dict[str, Any],
    *,
    blobs_root: Any = None,
) -> tuple[bytes, dict[str, Any]]:
    """按既有 DeckSpec JSON 0-Token 渲染 .pptx，并执行纯代码质检。"""
    from . import renderer as _renderer
    from . import verifier as _verifier

    data, slide_count = _renderer.render_deck_bytes(deck_spec, blobs_root=blobs_root)
    rules = get_readability_rules()
    report = _verifier.verify_pptx_bytes(
        data,
        expected_pages=slide_count,
        max_chars_per_slide=int(rules.get("max_chars_per_slide") or 600),
    )
    return data, report


def plan_project_ppt(conn: Any, project_id: str, **kwargs: Any) -> dict[str, Any]:
    """采集素材并生成 DeckSpec，供「先预览大纲 → 再渲染 PPTX」使用。"""
    unit_ids = kwargs.pop("unit_ids", None)
    date_start = kwargs.pop("date_start", None)
    date_end = kwargs.pop("date_end", None)
    blobs_root = kwargs.pop("blobs_root", None)
    materials = collect_project_ppt_materials(
        conn,
        project_id,
        unit_ids=unit_ids,
        date_start=date_start,
        date_end=date_end,
        blobs_root=blobs_root,
    )
    return build_deck_spec(materials, **kwargs)
