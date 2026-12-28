"""v7 项目/活动汇报 PPT 生成器（模板版式库 + 确定性排版，基于 python-pptx）。

参考《花都微格·精服善治_中期汇报_可编辑版.pptx》视觉体系：
- 暖米色底 + 深墨绿/琥珀金/赤陶橙主题（支持多套预设模板）
- 封面三栏元数据、KPI 防换行自适应卡片、带状态胶囊的执行清单表
- 仅对有实质内容（亮点/速记/照片）的活动生成图文专题页，杜绝空凑页
- 无照片时生成带配图建议 Prompt 的虚线占位框，方便用户自行补图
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

TEMPLATE_PRESETS: dict[str, dict[str, Any]] = {
    "huadu_classic": {
        "label": "花都微格 · 深墨绿暖米（默认）",
        "primary": RGBColor(0x16, 0x3F, 0x34),
        "accent": RGBColor(0xC2, 0x52, 0x2B),
        "gold": RGBColor(0xD4, 0x9B, 0x3E),
        "bg": RGBColor(0xF5, 0xF1, 0xE8),
        "card_bg": RGBColor(0xFF, 0xFF, 0xFF),
        "soft_bg": RGBColor(0xEC, 0xE5, 0xD5),
        "pill_ok_bg": RGBColor(0xDC, 0xEC, 0xE6),
        "pill_ok_fg": RGBColor(0x16, 0x5E, 0x46),
        "pill_warn_bg": RGBColor(0xF8, 0xE3, 0xDA),
        "pill_warn_fg": RGBColor(0xA6, 0x3E, 0x1E),
    },
    "party_red": {
        "label": "党建红 · 暖金督导风",
        "primary": RGBColor(0x8B, 0x1A, 0x1A),
        "accent": RGBColor(0xB9, 0x1C, 0x1C),
        "gold": RGBColor(0xD9, 0x9B, 0x26),
        "bg": RGBColor(0xFB, 0xF6, 0xF0),
        "card_bg": RGBColor(0xFF, 0xFF, 0xFF),
        "soft_bg": RGBColor(0xF4, 0xE7, 0xDF),
        "pill_ok_bg": RGBColor(0xFA, 0xE5, 0xE5),
        "pill_ok_fg": RGBColor(0x99, 0x1B, 0x1B),
        "pill_warn_bg": RGBColor(0xFD, 0xF0, 0xD5),
        "pill_warn_fg": RGBColor(0x92, 0x40, 0x0E),
    },
    "civic_blue": {
        "label": "政务蓝 · 清晰推进风",
        "primary": RGBColor(0x16, 0x3A, 0x5F),
        "accent": RGBColor(0x1D, 0x4E, 0xD8),
        "gold": RGBColor(0xE0, 0x9F, 0x3E),
        "bg": RGBColor(0xF4, 0xF7, 0xFA),
        "card_bg": RGBColor(0xFF, 0xFF, 0xFF),
        "soft_bg": RGBColor(0xE6, 0xEE, 0xF6),
        "pill_ok_bg": RGBColor(0xDB, 0xEA, 0xFE),
        "pill_ok_fg": RGBColor(0x1E, 0x40, 0xAF),
        "pill_warn_bg": RGBColor(0xFE, 0xF3, 0xC7),
        "pill_warn_fg": RGBColor(0x92, 0x40, 0x0E),
    },
}

_TEXT_DARK = RGBColor(0x1F, 0x29, 0x37)
_TEXT_MUTED = RGBColor(0x6B, 0x72, 0x80)
_BORDER_SOFT = RGBColor(0xDD, 0xD6, 0xC8)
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
    if int(facts.get("actual_count") or 0) > 0:
        return True
    if notes or photos or expenses:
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

    from engine.v7 import pack_generator as _pack

    for u in all_units:
        uid = str(u["id"])
        if allowed_ids and uid not in allowed_ids:
            continue
        facts = _repo.ensure_unit_facts(conn, uid)
        occ = str(facts.get("occurred_date") or "").strip()[:10]

        if ds and (not occ or occ < ds):
            skipped_count += 1
            continue
        if de and (not occ or occ > de):
            skipped_count += 1
            continue

        notes = _repo.list_unit_notes(conn, uid)
        expenses = _repo.list_unit_expenses(conn, uid)
        deliverables = _repo.list_deliverables(conn, project_id, unit_id=uid)
        photos, _mat_photos = _pack.select_unit_photos_for_doc(conn, uid, doc_key="brief", max_activity=4, max_material=0)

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


def _add_rect(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    fill_color: RGBColor,
    *,
    line_color: RGBColor | None = None,
    rounded: bool = False,
) -> Any:
    shape_type = MSO_SHAPE.ROUNDED_RECTANGLE if rounded else MSO_SHAPE.RECTANGLE
    sh = slide.shapes.add_shape(shape_type, Inches(left), Inches(top), Inches(width), Inches(height))
    sh.fill.solid()
    sh.fill.fore_color.rgb = fill_color
    if line_color is not None:
        sh.line.color.rgb = line_color
        sh.line.width = Pt(1)
    else:
        sh.line.fill.background()
    if rounded and sh.adjustments:
        try:
            sh.adjustments[0] = 0.06
        except Exception:
            pass
    return sh


def _add_tb(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    text: str,
    *,
    size: int = 15,
    bold: bool = False,
    color: RGBColor = _TEXT_DARK,
    align: PP_ALIGN = PP_ALIGN.LEFT,
) -> Any:
    tb = slide.shapes.add_textbox(Inches(left), Inches(top), Inches(width), Inches(height))
    tf = tb.text_frame
    tf.word_wrap = True
    p = tf.paragraphs[0]
    p.alignment = align
    r = p.add_run()
    r.text = text
    r.font.name = _FONT_NAME
    r.font.size = Pt(size)
    r.font.bold = bold
    r.font.color.rgb = color
    return tb


def _add_page_chrome(
    slide: Any,
    kicker: str,
    title: str,
    subtitle: str,
    theme: dict[str, Any],
    footer_left: str,
    page_no: int,
    total_pages: int,
) -> None:
    _set_bg(slide, theme["bg"])
    # 页眉小标签 + 短橙线
    _add_tb(slide, 0.7, 0.34, 8.0, 0.3, kicker, size=11, bold=True, color=theme["accent"])
    _add_rect(slide, 0.7, 0.64, 0.42, 0.05, theme["accent"])
    # 大标题 & 副标题
    _add_tb(slide, 0.7, 0.72, 11.9, 0.58, title, size=24, bold=True, color=_TEXT_DARK)
    if subtitle:
        _add_tb(slide, 0.7, 1.32, 11.9, 0.35, subtitle, size=12, color=_TEXT_MUTED)
    # 页脚细线 + 元信息 + 页码
    _add_rect(slide, 0.7, 6.95, 11.9, 0.015, _BORDER_SOFT)
    _add_tb(slide, 0.7, 7.02, 9.5, 0.32, footer_left, size=10, color=_TEXT_MUTED)
    _add_tb(slide, 11.2, 7.02, 1.4, 0.32, f"{page_no:02d} / {total_pages:02d}", size=10, color=_TEXT_MUTED, align=PP_ALIGN.RIGHT)


def _kpi_font_size(val: str) -> int:
    n = len(val)
    if n >= 10:
        return 20
    if n >= 8:
        return 23
    return 28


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
) -> tuple[bytes, str, dict[str, Any]]:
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

    theme = TEMPLATE_PRESETS.get(template_id) or TEMPLATE_PRESETS["huadu_classic"]
    p_key = purpose if purpose in PURPOSE_LABELS else "evaluation"
    purpose_label = PURPOSE_LABELS[p_key]
    proj_short = str(proj.get("short_name") or proj.get("name") or "项目")
    deck_title = (title or "").strip() or f"{proj_short}"
    range_text = (
        f"{mat['date_start'] or '起始'} — {mat['date_end'] or '至今'}"
        if (mat["date_start"] or mat["date_end"])
        else "全部已开展阶段"
    )
    footer_left = f"{proj_short}  |  统计区间：{range_text}  |  {purpose_label}"

    # 只给有实质内容（亮点 / 速记 / 照片）的活动生成专题页，绝不硬凑空页
    rich_acts = [a for a in included if a["highlights"] or a["notes"] or a["photos"]]
    max_detail = 4 if compact_max_10 else 8
    detail_acts = rich_acts[:max_detail]

    # 预估总页数用于页脚 02 / NN
    total_pages = 1 + 1 + 1 + len(detail_acts) + (1 if include_pending_slide and pending else 0) + 1
    page_no = 0

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    # === 1. 封面页（花都微格深墨绿暖金风格）===
    s1 = prs.slides.add_slide(blank)
    _set_bg(s1, theme["primary"])
    # 右下几何装饰圆
    deco = s1.shapes.add_shape(MSO_SHAPE.OVAL, Inches(9.8), Inches(4.4), Inches(5.2), Inches(5.2))
    deco.fill.solid()
    deco.fill.fore_color.rgb = RGBColor(
        min(255, theme["primary"][0] + 14),
        min(255, theme["primary"][1] + 20),
        min(255, theme["primary"][2] + 18),
    )
    deco.line.fill.background()

    _add_tb(s1, 0.9, 1.35, 10.0, 0.4, f"{proj.get('name') or proj_short} · {purpose_label}", size=14, bold=True, color=theme["gold"])
    _add_tb(s1, 0.9, 2.05, 11.2, 1.4, deck_title, size=42, bold=True, color=_WHITE)
    _add_rect(s1, 0.9, 3.45, 0.9, 0.08, theme["gold"])
    sub_line = f"写作风格：{style}  |  已纳入 {stats['activity_count']} 场已开展活动"
    if custom_prompt.strip():
        sub_line = custom_prompt.strip().replace("\n", "  ")[:90]
    _add_tb(s1, 0.9, 3.8, 10.5, 0.9, sub_line, size=15, color=RGBColor(0xE5, 0xE7, 0xEB))

    # 底部三栏元数据
    _add_rect(s1, 0.9, 5.55, 11.5, 0.015, RGBColor(0x4B, 0x6B, 0x62))
    meta_cols = [
        ("承接 / 汇报项目", proj_short),
        ("统计区间", range_text),
        ("生成模式", f"{theme['label'].split(' ')[0]} · 原生可编辑"),
    ]
    for ci, (lbl, val) in enumerate(meta_cols):
        x = 0.9 + ci * 3.9
        _add_tb(s1, x, 5.75, 3.6, 0.3, lbl, size=11, color=RGBColor(0xB8, 0xC7, 0xC2))
        _add_tb(s1, x, 6.08, 3.6, 0.45, val, size=15, bold=True, color=_WHITE)
    page_no += 1

    # === 2. 总览 · 实绩 KPI 页 ===
    page_no += 1
    s2 = prs.slides.add_slide(blank)
    _add_page_chrome(
        s2,
        "总览 · 实绩",
        f"阶段实绩：{stats['activity_count']} 场已开展活动，累计服务 {stats['total_actual']} 人次",
        f"已自动排除 {mat['skipped_count']} 场未开展或超出时间范围的活动",
        theme,
        footer_left,
        page_no,
        total_pages,
    )
    kpis = [
        ("已开展活动", f"{stats['activity_count']} 场", "按实绩硬校验"),
        ("累计服务人次", f"{stats['total_actual']} 人次", "现场实到汇总"),
        ("志愿者参与", f"{stats['total_volunteers']} 人次", "多方协同参与"),
        ("平均满意度", f"{stats['avg_satisfaction']} 分" if stats["avg_satisfaction"] is not None else "待补评分", "服务对象测评"),
    ]
    if not hide_expense_detail:
        kpis.append(("已发生经费", f"¥{stats['total_expense']:.0f}", "已录入报销汇总"))

    gap = 0.22
    cw = (11.9 - gap * (len(kpis) - 1)) / len(kpis)
    for idx, (label, val, note) in enumerate(kpis):
        x = 0.7 + idx * (cw + gap)
        _add_rect(s2, x, 2.05, cw, 2.1, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
        # 顶部小胶囊标签
        _add_rect(s2, x + 0.18, 2.25, min(1.3, cw - 0.36), 0.32, theme["pill_ok_bg"] if idx % 2 == 0 else theme["pill_warn_bg"], rounded=True)
        _add_tb(s2, x + 0.22, 2.28, min(1.22, cw - 0.44), 0.26, label, size=10, bold=True, color=theme["pill_ok_fg"] if idx % 2 == 0 else theme["pill_warn_fg"], align=PP_ALIGN.CENTER)
        _add_tb(s2, x + 0.12, 2.82, cw - 0.24, 0.65, val, size=_kpi_font_size(val), bold=True, color=theme["primary"], align=PP_ALIGN.CENTER)
        _add_tb(s2, x + 0.15, 3.6, cw - 0.3, 0.32, note, size=11, color=_TEXT_MUTED, align=PP_ALIGN.CENTER)

    # 下方亮点摘要卡
    _add_rect(s2, 0.7, 4.5, 11.9, 2.0, theme["soft_bg"], line_color=_BORDER_SOFT, rounded=True)
    _add_tb(s2, 1.0, 4.72, 11.3, 0.35, "本阶段内容覆盖说明", size=14, bold=True, color=_TEXT_DARK)
    summary_lines = [
        f"• 纳入专题图文页的活动：{len(detail_acts)} 场（仅展示有真实速记、亮点或现场照片的活动，杜绝空凑页）",
        f"• 其余已开展活动已全部汇总在下一页执行清单中，确保数据完整可核对",
    ]
    if pending:
        summary_lines.append(f"• 另有 {len(pending)} 场待开展 / 排期中活动，未计入上方执行统计")
    _add_tb(s2, 1.0, 5.18, 11.3, 1.15, "\n".join(summary_lines), size=13, color=_TEXT_DARK)

    # === 3. 已开展活动执行清单表 ===
    page_no += 1
    s3 = prs.slides.add_slide(blank)
    _add_page_chrome(
        s3,
        "执行 · 清单",
        "已开展活动逐场交账",
        f"共 {len(included)} 场（表格最多展示前 10 场）",
        theme,
        footer_left,
        page_no,
        total_pages,
    )
    show_rows = included[:10]
    _add_rect(s3, 0.7, 1.82, 11.9, 4.85, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
    cols = 4 if hide_expense_detail else 5
    tbl = s3.shapes.add_table(
        len(show_rows) + 1,
        cols,
        Inches(0.9),
        Inches(2.0),
        Inches(11.5),
        Inches(min(4.4, 0.46 * (len(show_rows) + 1))),
    ).table
    headers = ["日期", "活动名称", "地点", "实到人数"] + ([] if hide_expense_detail else ["决算(元)"])
    for ci, h in enumerate(headers):
        cell = tbl.cell(0, ci)
        cell.text = h
        cell.fill.solid()
        cell.fill.fore_color.rgb = theme["primary"]
        for p in cell.text_frame.paragraphs:
            for r in p.runs:
                r.font.name = _FONT_NAME
                r.font.size = Pt(11)
                r.font.bold = True
                r.font.color.rgb = _WHITE
    for ri, act in enumerate(show_rows, start=1):
        vals = [act["occurred_date"] or "—", act["title"], act["location"] or "待补", str(act["actual_count"])]
        if not hide_expense_detail:
            vals.append(f"{act['expense_total']:.2f}")
        for ci, v in enumerate(vals):
            cell = tbl.cell(ri, ci)
            cell.text = v
            cell.fill.solid()
            cell.fill.fore_color.rgb = _WHITE if ri % 2 == 1 else theme["bg"]
            for p in cell.text_frame.paragraphs:
                for r in p.runs:
                    r.font.name = _FONT_NAME
                    r.font.size = Pt(11)
                    r.font.color.rgb = _TEXT_DARK

    # === 4. 有实质内容的活动图文专题页 ===
    for act in detail_acts:
        page_no += 1
        sa = prs.slides.add_slide(blank)
        sub = f"{act['occurred_date']}  |  {act['location'] or '待补地点'}  |  服务对象：{act['target_audience'] or '居民'}  |  实到 {act['actual_count']} 人"
        _add_page_chrome(sa, "专题 · 实践故事", act["title"], sub, theme, footer_left, page_no, total_pages)

        # 左栏卡片：要点 / 故事
        _add_rect(sa, 0.7, 1.85, 5.85, 4.75, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
        _add_rect(sa, 0.95, 2.08, 1.25, 0.32, theme["pill_warn_bg"], rounded=True)
        _add_tb(sa, 0.95, 2.11, 1.25, 0.26, "执行亮点" if not highlight_stories else "居民故事", size=10, bold=True, color=theme["pill_warn_fg"], align=PP_ALIGN.CENTER)

        lines: list[str] = []
        if highlight_stories and act["notes"]:
            lines.extend([f"• {n[:90]}" for n in act["notes"][:5]])
        elif act["highlights"]:
            lines.extend([f"• {h[:90]}" for h in act["highlights"][:5]])
        elif act["notes"]:
            lines.extend([f"• {n[:90]}" for n in act["notes"][:5]])
        else:
            lines.append("• 现场已留存真实照片，可补充具体居民故事与成效数据。")
        _add_tb(sa, 0.95, 2.58, 5.35, 3.7, "\n\n".join(lines), size=14, color=_TEXT_DARK)

        # 右栏：真实照片 + 底部深色图注；无照片则显示配图 Prompt 占位框
        if act["photos"]:
            photo = act["photos"][0]
            try:
                raw = _blobs.read_blob(photo["blob_rel_path"], blobs_root=blobs_root)
                max_w, max_h = 5.7, 4.3
                pic_w, pic_h = max_w, None
                pic_left, pic_top = 6.9, 1.85
                try:
                    from PIL import Image

                    with Image.open(io.BytesIO(raw)) as im:
                        iw, ih = im.size
                    if iw > 0 and ih > 0:
                        scale = min(max_w / iw, max_h / ih)
                        pic_w = iw * scale
                        pic_h = ih * scale
                        pic_left = 6.9 + (5.7 - pic_w) / 2
                        pic_top = 1.85 + (4.1 - pic_h) / 2
                except Exception as exc:  # noqa: BLE001 - Pillow 读取失败回退固定宽度
                    log.debug("PPT 照片尺寸读取失败，回退固定宽度 (%s): %s", photo.get("orig_filename"), exc)
                    pic_w, pic_h = max_w, None
                if pic_h is None:
                    sa.shapes.add_picture(io.BytesIO(raw), Inches(6.9), Inches(1.85), width=Inches(max_w))
                else:
                    sa.shapes.add_picture(
                        io.BytesIO(raw),
                        Inches(pic_left),
                        Inches(pic_top),
                        width=Inches(pic_w),
                        height=Inches(pic_h),
                    )
                _add_rect(sa, 7.1, 6.05, 4.0, 0.36, RGBColor(0x1F, 0x29, 0x37), rounded=True)
                cap = (act["title"] + " · 现场记录")[:24]
                _add_tb(sa, 7.18, 6.09, 3.84, 0.28, cap, size=10, color=_WHITE, align=PP_ALIGN.CENTER)
            except Exception as exc:
                log.debug("PPT 插图跳过 (%s): %s", photo.get("orig_filename"), exc)
        else:
            _add_rect(sa, 6.9, 1.85, 5.7, 4.75, theme["soft_bg"], line_color=theme["accent"], rounded=True)
            _add_tb(sa, 7.25, 3.55, 5.0, 0.45, "【待补配图占位框】", size=16, bold=True, color=theme["accent"], align=PP_ALIGN.CENTER)
            prompt_hint = f"建议配图：{act['title']} 现场互动 / 居民参与真实照片"
            _add_tb(sa, 7.25, 4.1, 5.0, 1.2, prompt_hint, size=12, color=_TEXT_MUTED, align=PP_ALIGN.CENTER)

    # === 5. 可选：待开展活动排期页 ===
    if include_pending_slide and pending:
        page_no += 1
        sp = prs.slides.add_slide(blank)
        _add_page_chrome(
            sp,
            "实施计划 · 待办排期",
            f"近期收口：{len(pending)} 场活动待开展",
            "以下活动尚未发生，未计入上方执行统计",
            theme,
            footer_left,
            page_no,
            total_pages,
        )
        show_p = pending[:8]
        p_cols = 4
        pw = (11.9 - 0.22 * (p_cols - 1)) / p_cols
        for idx, u in enumerate(show_p):
            row, col = divmod(idx, p_cols)
            x = 0.7 + col * (pw + 0.22)
            y = 1.95 + row * 2.35
            _add_rect(sp, x, y, pw, 2.05, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
            _add_tb(sp, x + 0.2, y + 0.2, pw - 0.4, 0.4, u["occurred_date"] or "日期待定", size=18, bold=True, color=theme["accent"])
            _add_rect(sp, x + 0.2, y + 0.68, pw - 0.4, 0.02, _BORDER_SOFT)
            _add_tb(sp, x + 0.2, y + 0.85, pw - 0.4, 0.65, u["title"], size=13, bold=True, color=_TEXT_DARK)
            _add_tb(sp, x + 0.2, y + 1.55, pw - 0.4, 0.3, u["location"] or "地点待定", size=11, color=_TEXT_MUTED)

    # === 6. 封底致谢页 ===
    se = prs.slides.add_slide(blank)
    _set_bg(se, theme["primary"])
    _add_tb(se, 0.9, 2.3, 11.5, 0.4, proj_short, size=15, bold=True, color=theme["gold"], align=PP_ALIGN.CENTER)
    _add_tb(se, 0.9, 2.95, 11.5, 0.9, "感谢聆听", size=44, bold=True, color=_WHITE, align=PP_ALIGN.CENTER)
    _add_tb(se, 0.9, 3.95, 11.5, 0.5, "敬请各位领导批评指正", size=18, color=RGBColor(0xE5, 0xE7, 0xEB), align=PP_ALIGN.CENTER)
    _add_rect(se, 6.2, 4.7, 0.93, 0.06, theme["gold"])
    _add_tb(se, 0.9, 5.2, 11.5, 0.4, f"{proj.get('name') or ''}  |  {range_text}", size=13, color=RGBColor(0xB8, 0xC7, 0xC2), align=PP_ALIGN.CENTER)

    buf = io.BytesIO()
    prs.save(buf)
    filename = f"{proj_short}-{purpose_label.split(' ')[0].replace('/', '-')}.pptx"
    return buf.getvalue(), filename, {
        "included_count": mat["included_count"],
        "skipped_count": mat["skipped_count"],
        "slide_count": len(prs.slides),
    }
