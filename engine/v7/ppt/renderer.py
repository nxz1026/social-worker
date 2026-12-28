"""PPT 4 层框架 · 第 4 层：确定性模板渲染（仅消费 DeckSpec JSON）。

保留花都配色、多套预设模板、KPI 防换行字号、Pillow 竖图防溢出等比缩放、
圆角卡片、页眉小标签与页脚页码；通过 LAYOUT_RENDERERS 注册表分发版式。
"""
from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Any, Callable

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.util import Inches, Pt

from engine.v7 import blob_store as _blobs

log = logging.getLogger("social-work.v7.ppt.renderer")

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
    _add_tb(
        slide,
        11.2,
        7.02,
        1.4,
        0.32,
        f"{page_no:02d} / {total_pages:02d}",
        size=10,
        color=_TEXT_MUTED,
        align=PP_ALIGN.RIGHT,
    )


def _kpi_font_size(val: str) -> int:
    n = len(val)
    if n >= 10:
        return 20
    if n >= 8:
        return 23
    return 28


def _render_cover(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    proj_short = str(payload.get("project_short") or "")
    range_text = str(payload.get("range_text") or "")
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

    _add_tb(s1, 0.9, 1.35, 10.0, 0.4, str(spec.get("kicker") or ""), size=14, bold=True, color=theme["gold"])
    _add_tb(s1, 0.9, 2.05, 11.2, 1.4, str(spec.get("title") or ""), size=42, bold=True, color=_WHITE)
    _add_rect(s1, 0.9, 3.45, 0.9, 0.08, theme["gold"])
    _add_tb(
        s1,
        0.9,
        3.8,
        10.5,
        0.9,
        str(spec.get("subtitle") or ""),
        size=15,
        color=RGBColor(0xE5, 0xE7, 0xEB),
    )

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


def _render_kpi_overview(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    s2 = prs.slides.add_slide(blank)
    _add_page_chrome(
        s2,
        str(spec.get("kicker") or ""),
        str(spec.get("title") or ""),
        str(spec.get("subtitle") or ""),
        theme,
        ctx["footer_left"],
        ctx["page_no"],
        ctx["total_pages"],
    )
    kpis = payload.get("kpis") or []
    if kpis:
        gap = 0.22
        cw = (11.9 - gap * (len(kpis) - 1)) / len(kpis)
        for idx, kpi in enumerate(kpis):
            label = str(kpi.get("label") or "")
            val = str(kpi.get("value") or "")
            note = str(kpi.get("note") or "")
            x = 0.7 + idx * (cw + gap)
            _add_rect(s2, x, 2.05, cw, 2.1, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
            _add_rect(
                s2,
                x + 0.18,
                2.25,
                min(1.3, cw - 0.36),
                0.32,
                theme["pill_ok_bg"] if idx % 2 == 0 else theme["pill_warn_bg"],
                rounded=True,
            )
            _add_tb(
                s2,
                x + 0.22,
                2.28,
                min(1.22, cw - 0.44),
                0.26,
                label,
                size=10,
                bold=True,
                color=theme["pill_ok_fg"] if idx % 2 == 0 else theme["pill_warn_fg"],
                align=PP_ALIGN.CENTER,
            )
            _add_tb(
                s2,
                x + 0.12,
                2.82,
                cw - 0.24,
                0.65,
                val,
                size=_kpi_font_size(val),
                bold=True,
                color=theme["primary"],
                align=PP_ALIGN.CENTER,
            )
            _add_tb(
                s2,
                x + 0.15,
                3.6,
                cw - 0.3,
                0.32,
                note,
                size=11,
                color=_TEXT_MUTED,
                align=PP_ALIGN.CENTER,
            )

    # 下方亮点摘要卡
    _add_rect(s2, 0.7, 4.5, 11.9, 2.0, theme["soft_bg"], line_color=_BORDER_SOFT, rounded=True)
    _add_tb(s2, 1.0, 4.72, 11.3, 0.35, "本阶段内容覆盖说明", size=14, bold=True, color=_TEXT_DARK)
    summary_lines = [str(x) for x in (payload.get("summary_lines") or [])]
    _add_tb(s2, 1.0, 5.18, 11.3, 1.15, "\n".join(summary_lines), size=13, color=_TEXT_DARK)


def _render_table_list(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    rows = payload.get("rows") or []
    hide_expense = bool(payload.get("hide_expense_detail"))
    s3 = prs.slides.add_slide(blank)
    _add_page_chrome(
        s3,
        str(spec.get("kicker") or ""),
        str(spec.get("title") or ""),
        str(spec.get("subtitle") or ""),
        theme,
        ctx["footer_left"],
        ctx["page_no"],
        ctx["total_pages"],
    )
    _add_rect(s3, 0.7, 1.82, 11.9, 4.85, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
    cols = 4 if hide_expense else 5
    tbl = s3.shapes.add_table(
        len(rows) + 1,
        cols,
        Inches(0.9),
        Inches(2.0),
        Inches(11.5),
        Inches(min(4.4, 0.46 * (len(rows) + 1))),
    ).table
    headers = ["日期", "活动名称", "地点", "实到人数"] + ([] if hide_expense else ["决算(元)"])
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
    for ri, act in enumerate(rows, start=1):
        vals = [
            str(act.get("occurred_date") or "—"),
            str(act.get("title") or ""),
            str(act.get("location") or "待补"),
            str(act.get("actual_count") or 0),
        ]
        if not hide_expense:
            vals.append(f"{float(act.get('expense_total') or 0):.2f}")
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


def _render_story_case(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    blobs_root = ctx.get("blobs_root")
    sa = prs.slides.add_slide(blank)
    _add_page_chrome(
        sa,
        str(spec.get("kicker") or ""),
        str(spec.get("title") or ""),
        str(spec.get("subtitle") or ""),
        theme,
        ctx["footer_left"],
        ctx["page_no"],
        ctx["total_pages"],
    )

    # 左栏卡片：要点 / 故事
    _add_rect(sa, 0.7, 1.85, 5.85, 4.75, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
    _add_rect(sa, 0.95, 2.08, 1.25, 0.32, theme["pill_warn_bg"], rounded=True)
    _add_tb(
        sa,
        0.95,
        2.11,
        1.25,
        0.26,
        str(payload.get("story_label") or "执行亮点"),
        size=10,
        bold=True,
        color=theme["pill_warn_fg"],
        align=PP_ALIGN.CENTER,
    )
    bullets = [str(b) for b in (payload.get("bullets") or [])]
    if not bullets:
        bullets = ["现场已留存真实照片，可补充具体居民故事与成效数据。"]
    lines = [f"• {b}" for b in bullets]
    _add_tb(sa, 0.95, 2.58, 5.35, 3.7, "\n\n".join(lines), size=14, color=_TEXT_DARK)

    # 右栏：真实照片 + 底部深色图注；无照片则显示配图 Prompt 占位框
    photos = payload.get("photos") or []
    if photos:
        photo = photos[0]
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
            cap = (str(spec.get("title") or "") + " · 现场记录")[:24]
            _add_tb(sa, 7.18, 6.09, 3.84, 0.28, cap, size=10, color=_WHITE, align=PP_ALIGN.CENTER)
        except Exception as exc:  # noqa: BLE001
            log.debug("PPT 插图跳过 (%s): %s", photo.get("orig_filename"), exc)
    else:
        _add_rect(sa, 6.9, 1.85, 5.7, 4.75, theme["soft_bg"], line_color=theme["accent"], rounded=True)
        _add_tb(sa, 7.25, 3.55, 5.0, 0.45, "【待补配图占位框】", size=16, bold=True, color=theme["accent"], align=PP_ALIGN.CENTER)
        prompt_hint = str(
            payload.get("image_prompt")
            or f"建议配图：{spec.get('title') or ''} 现场互动 / 居民参与真实照片"
        )
        _add_tb(sa, 7.25, 4.1, 5.0, 1.2, prompt_hint, size=12, color=_TEXT_MUTED, align=PP_ALIGN.CENTER)


def _render_pending_schedule(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    items = payload.get("items") or []
    sp = prs.slides.add_slide(blank)
    _add_page_chrome(
        sp,
        str(spec.get("kicker") or ""),
        str(spec.get("title") or ""),
        str(spec.get("subtitle") or ""),
        theme,
        ctx["footer_left"],
        ctx["page_no"],
        ctx["total_pages"],
    )
    p_cols = 4
    pw = (11.9 - 0.22 * (p_cols - 1)) / p_cols
    for idx, u in enumerate(items):
        row, col = divmod(idx, p_cols)
        x = 0.7 + col * (pw + 0.22)
        y = 1.95 + row * 2.35
        _add_rect(sp, x, y, pw, 2.05, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
        _add_tb(sp, x + 0.2, y + 0.2, pw - 0.4, 0.4, str(u.get("occurred_date") or "日期待定"), size=18, bold=True, color=theme["accent"])
        _add_rect(sp, x + 0.2, y + 0.68, pw - 0.4, 0.02, _BORDER_SOFT)
        _add_tb(sp, x + 0.2, y + 0.85, pw - 0.4, 0.65, str(u.get("title") or ""), size=13, bold=True, color=_TEXT_DARK)
        _add_tb(sp, x + 0.2, y + 1.55, pw - 0.4, 0.3, str(u.get("location") or "地点待定"), size=11, color=_TEXT_MUTED)


def _render_closing(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    proj_short = str(payload.get("project_short") or "")
    proj_name = str(payload.get("project_name") or "")
    range_text = str(payload.get("range_text") or "")
    se = prs.slides.add_slide(blank)
    _set_bg(se, theme["primary"])
    _add_tb(se, 0.9, 2.3, 11.5, 0.4, proj_short, size=15, bold=True, color=theme["gold"], align=PP_ALIGN.CENTER)
    _add_tb(se, 0.9, 2.95, 11.5, 0.9, str(spec.get("title") or "感谢聆听"), size=44, bold=True, color=_WHITE, align=PP_ALIGN.CENTER)
    _add_tb(se, 0.9, 3.95, 11.5, 0.5, str(spec.get("subtitle") or ""), size=18, color=RGBColor(0xE5, 0xE7, 0xEB), align=PP_ALIGN.CENTER)
    _add_rect(se, 6.2, 4.7, 0.93, 0.06, theme["gold"])
    _add_tb(se, 0.9, 5.2, 11.5, 0.4, f"{proj_name}  |  {range_text}", size=13, color=RGBColor(0xB8, 0xC7, 0xC2), align=PP_ALIGN.CENTER)


LAYOUT_RENDERERS: dict[str, Callable[..., None]] = {
    "cover": _render_cover,
    "kpi_overview": _render_kpi_overview,
    "table_list": _render_table_list,
    "story_case": _render_story_case,
    "pending_schedule": _render_pending_schedule,
    "closing": _render_closing,
}


def render_deck_bytes(
    deck_spec: dict[str, Any],
    *,
    blobs_root: Path | str | None = None,
) -> tuple[bytes, int]:
    slides = list(deck_spec.get("slides") or [])
    if not slides:
        raise ValueError("DeckSpec 缺少可渲染的 slides。")
    template_id = str(deck_spec.get("template_id") or "huadu_classic")
    theme = TEMPLATE_PRESETS.get(template_id) or TEMPLATE_PRESETS["huadu_classic"]
    footer_left = str(deck_spec.get("footer_left") or "")

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    blank = prs.slide_layouts[6]

    total_pages = len(slides)
    for idx, slide_spec in enumerate(slides, start=1):
        layout = str(slide_spec.get("layout") or "")
        renderer = LAYOUT_RENDERERS.get(layout)
        if renderer is None:
            log.warning("未知 PPT 版式，已跳过：%s", layout)
            continue
        ctx = {
            "theme": theme,
            "footer_left": footer_left,
            "page_no": idx,
            "total_pages": total_pages,
            "blobs_root": blobs_root,
        }
        renderer(prs, blank, slide_spec, ctx)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue(), len(prs.slides)
