"""v7 项目/活动汇报 PPT 生成器（基于 python-pptx 原生可编辑组件）。

遵循「时间范围 + 已开展硬校验」双过滤，避免把未开展的计划活动误计入统计。
支持用途切换（评估汇报 / 宣传展示 / 工作推进 / 党建督导）、常见复选框及自由要求。
"""
from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

from engine.v7 import blob_store as _blobs, repo as _repo

log = logging.getLogger("social-work.v7.ppt_builder")

PURPOSE_LABELS = {
    "evaluation": "中期 / 末期评估汇报",
    "publicity": "宣传展示 / 对外宣讲",
    "progress": "工作推进 / 内部复盘",
    "party": "党建 / 上级督导汇报",
}

_THEME_COLORS = {
    "evaluation": RGBColor(0x1E, 0x56, 0x31),  # 深青绿
    "publicity": RGBColor(0xC2, 0x41, 0x0C),   # 暖橙
    "progress": RGBColor(0x1D, 0x4E, 0xD8),    # 商务蓝
    "party": RGBColor(0xB9, 0x1C, 0x1C),       # 党建红
}

_BG_SOFT = RGBColor(0xF8, 0xFA, 0xF9)
_TEXT_DARK = RGBColor(0x1F, 0x29, 0x37)
_TEXT_MUTED = RGBColor(0x6B, 0x72, 0x80)
_WHITE = RGBColor(0xFF, 0xFF, 0xFF)
_FONT_NAME = "Microsoft YaHei"


def _is_unit_conducted(
    facts: dict[str, Any],
    notes: list[dict[str, Any]],
    photos: list[dict[str, Any]],
    expenses: list[dict[str, Any]],
    deliverables: list[dict[str, Any]],
    unit: dict[str, Any],
) -> bool:
    """判断单个活动是否已实际开展（至少具备一项执行证据）。"""
    if int(facts.get("actual_count") or 0) > 0:
        return True
    if notes:
        return True
    if photos:
        return True
    if expenses:
        return True
    for d in deliverables:
        if d.get("deliverable_key") in ("brief", "summary") and d.get("current_asset_id"):
            return True
    if str(unit.get("workflow_state") or "").lower() in ("submitted", "approved"):
        return True
    return False


def collect_project_ppt_materials(
    conn: Any,
    project_id: str,
    *,
    unit_ids: list[str] | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
) -> dict[str, Any]:
    """按时间范围 + 已开展硬校验双过滤搜集项目 PPT 素材。"""
    proj = _repo.get_project(conn, project_id)
    if proj is None:
        raise FileNotFoundError(f"项目不存在：{project_id}")

    all_units = _repo.list_units(conn, project_id)
    allowed_ids = {str(x).strip() for x in (unit_ids or []) if str(x).strip()}
    ds = str(date_start or "").strip()
    de = str(date_end or "").strip()

    included: list[dict[str, Any]] = []
    pending_units: list[dict[str, Any]] = []
    skipped_count = 0

    total_actual = 0
    total_volunteers = 0
    total_expense = 0.0
    sat_scores: list[float] = []

    for u in all_units:
        uid = str(u["id"])
        if allowed_ids and uid not in allowed_ids:
            continue
        facts = _repo.ensure_unit_facts(conn, uid)
        occ = str(facts.get("occurred_date") or "").strip()[:10]

        # 时间范围硬过滤（有指定时间范围时，无日期或范围外的直接跳过）
        if ds and (not occ or occ < ds):
            skipped_count += 1
            continue
        if de and (not occ or occ > de):
            skipped_count += 1
            continue

        notes = _repo.list_unit_notes(conn, uid)
        expenses = _repo.list_unit_expenses(conn, uid)
        deliverables = _repo.list_deliverables(conn, uid)
        assets = _repo.list_unit_assets(conn, uid)
        photos = [
            a for a in assets
            if a.get("media_kind") == "photo"
            and (a.get("extracted_meta") or {}).get("collection_key", "photos_activity") != "photos_material"
        ]

        if not _is_unit_conducted(facts, notes, photos, expenses, deliverables, u):
            skipped_count += 1
            pending_units.append({
                "id": uid,
                "title": str(u.get("title") or ""),
                "occurred_date": occ,
                "location": str(facts.get("location") or ""),
            })
            continue

        act_cnt = int(facts.get("actual_count") or 0)
        vol_cnt = int(facts.get("volunteer_count") or 0)
        exp_sum = round(sum(float(e.get("amount") or 0.0) for e in expenses), 2)
        sat = facts.get("satisfaction_score")
        total_actual += act_cnt
        total_volunteers += vol_cnt
        total_expense += exp_sum
        if sat is not None:
            try:
                sat_scores.append(float(sat))
            except (TypeError, ValueError):
                pass

        included.append({
            "id": uid,
            "seq_no": u.get("seq_no") or 0,
            "title": str(u.get("title") or ""),
            "occurred_date": occ,
            "location": str(facts.get("location") or ""),
            "target_audience": str(facts.get("target_audience") or ""),
            "actual_count": act_cnt,
            "volunteer_count": vol_cnt,
            "satisfaction_score": float(sat) if sat is not None else None,
            "expense_total": exp_sum,
            "highlights": [str(x).strip() for x in (facts.get("highlights") or []) if str(x).strip()],
            "notes": [str(n.get("content") or "").strip() for n in notes if str(n.get("content") or "").strip()],
            "photos": photos[:4],
        })

    avg_sat = round(sum(sat_scores) / len(sat_scores), 2) if sat_scores else None
    return {
        "project": proj,
        "date_start": ds,
        "date_end": de,
        "included": included,
        "pending_units": pending_units,
        "included_count": len(included),
        "skipped_count": skipped_count,
        "stats": {
            "activity_count": len(included),
            "total_actual": total_actual,
            "total_volunteers": total_volunteers,
            "total_expense": round(total_expense, 2),
            "avg_satisfaction": avg_sat,
        },
    }


def _set_bg(slide: Any, color: RGBColor) -> None:
    fill = slide.background.fill
    fill.solid()
    fill.fore_color.rgb = color


def _add_textbox(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    *,
    size: int = 16,
    bold: bool = False,
    color: RGBColor = _TEXT_DARK,
    align: PP_ALIGN = PP_ALIGN.LEFT,
) -> Any:
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.alignment = align
    run = p.add_run()
    run.text = text
    run.font.name = _FONT_NAME
    run.font.size = Pt(size)
    run.font.bold = bold
    run.font.color.rgb = color
    return tb


def _add_header(slide: Any, title: str, accent: RGBColor, subtitle: str = "") -> None:
    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0), Inches(0), Inches(13.333), Inches(0.12))
    bar.fill.solid()
    bar.fill.fore_color.rgb = accent
    bar.line.fill.background()
    _add_textbox(slide, 0.7, 0.35, 11.9, 0.6, title, size=24, bold=True, color=_TEXT_DARK)
    if subtitle:
        _add_textbox(slide, 0.7, 0.92, 11.9, 0.35, subtitle, size=12, color=_TEXT_MUTED)


def generate_project_ppt_bytes(
    conn: Any,
    project_id: str,
    *,
    unit_ids: list[str] | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    purpose: str = "evaluation",
    style: str = "务实",
    compact_max_10: bool = False,
    hide_expense_detail: bool = False,
    highlight_stories: bool = False,
    include_pending_slide: bool = False,
    custom_prompt: str = "",
    title: str = "",
    blobs_root: Path | str | None = None,
) -> tuple[bytes, str, dict[str, Any]]:
    """生成原生可编辑 16:9 .pptx 文件字节流与文件名。"""
    mat = collect_project_ppt_materials(
        conn,
        project_id,
        unit_ids=unit_ids,
        date_start=date_start,
        date_end=date_end,
    )
    proj = mat["project"]
    included = mat["included"]
    pending = mat["pending_units"]
    stats = mat["stats"]

    if not included:
        raise ValueError("当前时间范围内没有已开展的活动，无法生成汇报 PPT。")

    p_key = purpose if purpose in PURPOSE_LABELS else "evaluation"
    accent = _THEME_COLORS[p_key]
    purpose_label = PURPOSE_LABELS[p_key]
    deck_title = (title or "").strip() or f"{proj.get('short_name') or proj.get('name')} · {purpose_label}"
    range_text = (
        f"{mat['date_start'] or '起始'} 至 {mat['date_end'] or '至今'}"
        if (mat["date_start"] or mat["date_end"])
        else "全部已开展阶段"
    )

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    # 1. 封面页
    s1 = prs.slides.add_slide(blank)
    _set_bg(s1, accent)
    _add_textbox(s1, 0.9, 1.8, 11.5, 1.6, deck_title, size=38, bold=True, color=_WHITE)
    _add_textbox(s1, 0.9, 3.6, 11.5, 0.6, f"统计区间：{range_text}  |  用途：{purpose_label}  |  风格：{style}", size=16, color=RGBColor(0xE5, 0xE7, 0xEB))
    if custom_prompt.strip():
        _add_textbox(s1, 0.9, 4.4, 11.5, 0.8, f"汇报重点：{custom_prompt.strip()[:120]}", size=14, color=RGBColor(0xF3, 0xF4, 0xF6))
    _add_textbox(s1, 0.9, 6.2, 11.5, 0.5, f"项目：{proj.get('name') or ''}", size=14, color=RGBColor(0xE5, 0xE7, 0xEB))

    # 2. 核心指标 KPI 页
    s2 = prs.slides.add_slide(blank)
    _set_bg(s2, _BG_SOFT)
    _add_header(s2, "核心执行数据概览", accent, f"仅统计已开展活动（{stats['activity_count']} 场），已自动排除 {mat['skipped_count']} 场未开展/范围外活动")

    kpis = [
        ("已开展活动", f"{stats['activity_count']} 场"),
        ("累计服务人次", f"{stats['total_actual']} 人次"),
        ("志愿者参与", f"{stats['total_volunteers']} 人次"),
        ("平均满意度", f"{stats['avg_satisfaction']} 分" if stats["avg_satisfaction"] is not None else "暂无评分"),
    ]
    if not hide_expense_detail:
        kpis.append(("已发生经费", f"¥{stats['total_expense']:.2f}"))

    card_w = 11.9 / len(kpis) - 0.2
    for idx, (label, val) in enumerate(kpis):
        x = 0.7 + idx * (card_w + 0.2)
        rect = s2.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE, Inches(x), Inches(2.2), Inches(card_w), Inches(2.3))
        rect.fill.solid()
        rect.fill.fore_color.rgb = _WHITE
        rect.line.color.rgb = accent
        _add_textbox(s2, x + 0.15, 2.55, card_w - 0.3, 0.5, label, size=14, color=_TEXT_MUTED, align=PP_ALIGN.CENTER)
        _add_textbox(s2, x + 0.15, 3.25, card_w - 0.3, 0.8, val, size=26, bold=True, color=accent, align=PP_ALIGN.CENTER)

    # 3. 已开展活动清单页
    s3 = prs.slides.add_slide(blank)
    _set_bg(s3, _BG_SOFT)
    _add_header(s3, "已开展活动执行清单", accent, f"统计区间：{range_text}")
    show_rows = included[:10]
    cols = 4 if hide_expense_detail else 5
    tbl = s3.shapes.add_table(len(show_rows) + 1, cols, Inches(0.7), Inches(1.45), Inches(11.9), Inches(0.5 * (len(show_rows) + 1))).table
    headers = ["日期", "活动名称", "地点", "实到人数"] + ([] if hide_expense_detail else ["决算(元)"])
    for ci, h in enumerate(headers):
        cell = tbl.cell(0, ci)
        cell.text = h
        cell.fill.solid()
        cell.fill.fore_color.rgb = accent
        for p in cell.text_frame.paragraphs:
            for r in p.runs:
                r.font.name = _FONT_NAME
                r.font.size = Pt(12)
                r.font.bold = True
                r.font.color.rgb = _WHITE
    for ri, act in enumerate(show_rows, start=1):
        vals = [act["occurred_date"] or "—", act["title"], act["location"] or "—", str(act["actual_count"])]
        if not hide_expense_detail:
            vals.append(f"{act['expense_total']:.2f}")
        for ci, v in enumerate(vals):
            cell = tbl.cell(ri, ci)
            cell.text = v
            for p in cell.text_frame.paragraphs:
                for r in p.runs:
                    r.font.name = _FONT_NAME
                    r.font.size = Pt(11)
                    r.font.color.rgb = _TEXT_DARK

    # 4. 各活动图文亮点页（精简模式下最多取前 5 场，保证总页数 ≤ 10）
    max_detail = 5 if compact_max_10 else 12
    for act in included[:max_detail]:
        sa = prs.slides.add_slide(blank)
        _set_bg(sa, _BG_SOFT)
        sub = f"{act['occurred_date']}  |  {act['location'] or '待补地点'}  |  服务对象：{act['target_audience'] or '居民'}  |  实到 {act['actual_count']} 人"
        _add_header(sa, act["title"], accent, sub)

        lines = []
        if highlight_stories and act["notes"]:
            lines.extend([f"• {n[:90]}" for n in act["notes"][:4]])
        elif act["highlights"]:
            lines.extend([f"• {h[:90]}" for h in act["highlights"][:4]])
        elif act["notes"]:
            lines.extend([f"• {n[:90]}" for n in act["notes"][:4]])
        else:
            lines.append("• 活动按计划顺利开展，居民参与积极。")

        _add_textbox(sa, 0.7, 1.55, 6.0 if act["photos"] else 11.9, 5.2, "\n\n".join(lines), size=16, color=_TEXT_DARK)

        # 插入活动现场照片（最多 2 张）
        for pi, photo in enumerate(act["photos"][:2]):
            try:
                raw = _blobs.read_blob(photo["blob_rel_path"], blobs_root=blobs_root)
                sa.shapes.add_picture(io.BytesIO(raw), Inches(7.1), Inches(1.55 + pi * 2.75), width=Inches(5.3))
            except Exception as exc:
                log.debug("PPT 插图跳过 (%s): %s", photo.get("orig_filename"), exc)

    # 5. 可选：待开展活动排期页
    if include_pending_slide and pending:
        sp = prs.slides.add_slide(blank)
        _set_bg(sp, _BG_SOFT)
        _add_header(sp, "下一步待开展活动排期", accent, f"另有 {len(pending)} 场活动待开展 / 排期中（未计入上方执行统计）")
        ptxt = "\n".join(f"• {u['occurred_date'] or '待定'}  {u['title']}  （{u['location'] or '地点待定'}）" for u in pending[:12])
        _add_textbox(sp, 0.7, 1.6, 11.9, 5.2, ptxt, size=15, color=_TEXT_DARK)

    # 6. 致谢页
    se = prs.slides.add_slide(blank)
    _set_bg(se, accent)
    _add_textbox(se, 0.9, 2.9, 11.5, 1.0, "感谢各位领导与居民的大力支持", size=34, bold=True, color=_WHITE, align=PP_ALIGN.CENTER)
    _add_textbox(se, 0.9, 4.1, 11.5, 0.5, f"{proj.get('name') or ''}", size=16, color=RGBColor(0xE5, 0xE7, 0xEB), align=PP_ALIGN.CENTER)

    buf = io.BytesIO()
    prs.save(buf)
    filename = f"{proj.get('short_name') or '项目'}-{purpose_label.split(' ')[0].replace('/', '-')}.pptx"
    return buf.getvalue(), filename, {
        "included_count": mat["included_count"],
        "skipped_count": mat["skipped_count"],
        "slide_count": len(prs.slides),
    }
