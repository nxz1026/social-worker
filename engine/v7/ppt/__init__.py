"""PPT 4 层可约束框架：collector（素材采集）→ skill（叙事约束）→ planner（DeckSpec 策划）→ renderer（模板渲染）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from .collector import collect_project_ppt_materials
from .planner import build_deck_spec, plan_project_ppt, render_from_deck_spec
from .renderer import TEMPLATE_PRESETS, render_deck_bytes
from .skill import PURPOSE_LABELS, get_purpose_skill, list_available_skills
from .verifier import verify_pptx_bytes

__all__ = [
    "PURPOSE_LABELS",
    "TEMPLATE_PRESETS",
    "collect_project_ppt_materials",
    "build_deck_spec",
    "plan_project_ppt",
    "render_deck_bytes",
    "render_from_deck_spec",
    "verify_pptx_bytes",
    "generate_project_ppt_bytes",
    "get_purpose_skill",
    "list_available_skills",
]


def generate_project_ppt_bytes(
    conn: Any,
    project_id: str,
    *,
    unit_ids: list[str] | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    purpose: str = "evaluation",
    style: str = "务实",
    template_id: str = "huadu_classic",
    compact_max_10: bool = False,
    hide_expense_detail: bool = False,
    highlight_stories: bool = False,
    include_pending_slide: bool = False,
    custom_prompt: str = "",
    title: str = "",
    blobs_root: Path | str | None = None,
    use_llm: bool = False,
    cover_image_bytes: bytes | None = None,
) -> tuple[bytes, str, dict[str, Any]]:
    """兼容入口：采集 → 策划 DeckSpec → 渲染 .pptx，返回 (bytes, filename, meta)。"""
    mat = collect_project_ppt_materials(
        conn,
        project_id,
        unit_ids=unit_ids,
        date_start=date_start,
        date_end=date_end,
        blobs_root=blobs_root,
    )
    if not mat["included"]:
        raise ValueError("当前时间范围内没有已开展的活动，无法生成汇报 PPT。")

    deck_spec = build_deck_spec(
        mat,
        purpose=purpose,
        style=style,
        template_id=template_id,
        compact_max_10=compact_max_10,
        hide_expense_detail=hide_expense_detail,
        highlight_stories=highlight_stories,
        include_pending_slide=include_pending_slide,
        custom_prompt=custom_prompt,
        title=title,
        use_llm=use_llm,
    )
    data, verify_report = render_from_deck_spec(
        deck_spec,
        blobs_root=blobs_root,
        cover_image_bytes=cover_image_bytes,
    )

    proj = mat["project"]
    proj_short = str(proj.get("short_name") or proj.get("name") or "项目")
    p_key = str(deck_spec.get("purpose") or "evaluation")
    purpose_label = PURPOSE_LABELS.get(p_key, p_key)
    filename = f"{proj_short}-{purpose_label.split(' ')[0].replace('/', '-')}.pptx"
    return data, filename, {
        "included_count": mat["included_count"],
        "skipped_count": mat["skipped_count"],
        "slide_count": int(verify_report.get("slide_count") or 0),
        "verify": verify_report,
    }
