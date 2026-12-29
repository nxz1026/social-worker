"""PPT 4 层框架 · 第 4 层：确定性模板渲染（仅消费 DeckSpec JSON）。

保留多套预设模板（含亮色调 sky_bright）、正文 >=13pt、Bento 间距 >=0.22in、
KPI 防换行字号、Pillow 等比缩放防溢出、圆角卡片、页眉小标签与页脚页码；
通过 LAYOUT_RENDERERS 注册表分发版式，并为每页写入原生演讲者备注。
"""
from __future__ import annotations

import copy
import io
import logging
import os
from pathlib import Path
from typing import Any, Callable

from pptx import Presentation
from pptx.dml.color import RGBColor
from pptx.enum.shapes import MSO_SHAPE
from pptx.enum.text import PP_ALIGN
from pptx.oxml.ns import qn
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
    "sky_bright": {
        "label": "亮色调 · 浅天蓝清爽风",
        "primary": RGBColor(0x14, 0x4B, 0x63),
        "accent": RGBColor(0x0E, 0x7C, 0x99),
        "gold": RGBColor(0xF4, 0xB9, 0x42),
        "bg": RGBColor(0xE8, 0xF7, 0xFD),
        "card_bg": RGBColor(0xFF, 0xFF, 0xFF),
        "soft_bg": RGBColor(0xD7, 0xEE, 0xF7),
        "pill_ok_bg": RGBColor(0xD4, 0xEF, 0xE6),
        "pill_ok_fg": RGBColor(0x0E, 0x62, 0x4E),
        "pill_warn_bg": RGBColor(0xFC, 0xE8, 0xDC),
        "pill_warn_fg": RGBColor(0xC7, 0x43, 0x1C),
    },
}

_TEXT_DARK = RGBColor(0x1F, 0x29, 0x37)
_TEXT_MUTED = RGBColor(0x6B, 0x72, 0x80)
_BORDER_SOFT = RGBColor(0xDD, 0xD6, 0xC8)
_WHITE = RGBColor(0xFF, 0xFF, 0xFF)
_FONT_NAME = "Microsoft YaHei"
_BENTO_GAP = 0.22
_BODY_PT = 13
_FOOTER_PT = 10.5


def _resolve_template_pptx(template_id: str) -> Path | None:
    """定位脱敏真母版 .pptx（封面/内容/封底 3 页壳），找不到返回 None 回退代码绘图。"""
    safe = "".join(ch for ch in str(template_id or "") if ch.isalnum() or ch in ("_", "-"))
    if not safe:
        return None
    env_dir = os.environ.get("SW_PPT_TEMPLATES_DIR", "").strip()
    candidates = [Path(env_dir) / f"{safe}.pptx"] if env_dir else []
    candidates.append(Path("/srv/social-work/templates/ppt") / f"{safe}.pptx")
    for p in candidates:
        if p.is_file():
            return p
    return None


def _clone_master_shell(prs: Any, base_idx: int, blank: Any) -> Any:
    """创建新 slide 并深度复制底板页的背景 XML 与非图片装饰形状。"""
    src = prs.slides[base_idx]
    dst = prs.slides.add_slide(blank)
    # 复制背景 XML（<p:bg>）
    src_bg = src._element.find(qn("p:cSld")).find(qn("p:bg"))
    if src_bg is not None:
        dst_csld = dst._element.find(qn("p:cSld"))
        old_bg = dst_csld.find(qn("p:bg"))
        if old_bg is not None:
            dst_csld.remove(old_bg)
        dst_csld.insert(0, copy.deepcopy(src_bg))
    # 复制所有非图片装饰图形（如大圆弧、点阵、分割线、阴影）
    src_sp_tree = src.shapes._spTree
    dst_sp_tree = dst.shapes._spTree
    for child in list(src_sp_tree):
        tag = child.tag
        if tag.endswith(("}nvGrpSpPr", "}grpSpPr", "}pic")):
            continue
        dst_sp_tree.append(copy.deepcopy(child))
    return dst


def _delete_slide(prs: Any, slide_idx: int) -> None:
    sldIdLst = prs.slides._sldIdLst
    sldId = list(sldIdLst)[slide_idx]
    rId = sldId.get(qn("r:id"))
    sldIdLst.remove(sldId)
    if rId and rId in prs.part.rels:
        prs.part.drop_rel(rId)


def _add_slide(prs: Any, blank: Any, ctx: dict[str, Any], role: str = "content") -> Any:
    if ctx.get("use_master_template"):
        base_idx = {"cover": 0, "content": 1, "closing": 2}.get(role, 1)
        return _clone_master_shell(prs, base_idx, blank)
    return prs.slides.add_slide(blank)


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
    size: int | float = 15,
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


def _add_bullets(
    slide: Any,
    left: float,
    top: float,
    width: float,
    height: float,
    items: list[str],
    *,
    size: int = _BODY_PT,
    color: RGBColor = _TEXT_DARK,
    bullet: str = "• ",
) -> Any:
    lines = [f"{bullet}{str(x).strip()}" for x in items if str(x).strip()]
    return _add_tb(
        slide,
        left,
        top,
        width,
        height,
        "\n".join(lines),
        size=size,
        color=color,
    )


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
    _set_bg(slide, theme["bg"]) if not slide._element.find(qn("p:cSld")).find(qn("p:bg")) is not None else None
    # 页眉小标签 + 短色线
    _add_tb(slide, 0.7, 0.34, 8.0, 0.3, kicker, size=_BODY_PT, bold=True, color=theme["accent"])
    _add_rect(slide, 0.7, 0.64, 0.42, 0.05, theme["accent"])
    # 大标题 & 副标题
    _add_tb(slide, 0.7, 0.72, 11.9, 0.58, title, size=24, bold=True, color=_TEXT_DARK)
    if subtitle:
        _add_tb(slide, 0.7, 1.32, 11.9, 0.35, subtitle, size=_BODY_PT, color=_TEXT_MUTED)
    # 页脚细线 + 元信息 + 页码
    _add_rect(slide, 0.7, 6.95, 11.9, 0.015, _BORDER_SOFT)
    _add_tb(slide, 0.7, 7.02, 9.5, 0.32, footer_left, size=_FOOTER_PT, color=_TEXT_MUTED)
    _add_tb(
        slide,
        11.2,
        7.02,
        1.4,
        0.32,
        f"{page_no:02d} / {total_pages:02d}",
        size=_FOOTER_PT,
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
    s1 = _add_slide(prs, blank, ctx, role="cover")
    if not ctx.get("use_master_template"):
        _set_bg(s1, theme["primary"])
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

    _add_rect(s1, 0.9, 5.55, 11.5, 0.015, RGBColor(0x4B, 0x6B, 0x62))
    meta_cols = [
        ("承接 / 汇报项目", proj_short),
        ("统计区间", range_text),
        ("生成模式", "母版模板 · 原生可编辑" if ctx.get("use_master_template") else "原生可编辑 .pptx"),
    ]
    for ci, (lbl, val) in enumerate(meta_cols):
        x = 0.9 + ci * 3.9
        _add_tb(s1, x, 5.75, 3.6, 0.3, lbl, size=_BODY_PT, color=RGBColor(0xB8, 0xC7, 0xC2))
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
        gap = _BENTO_GAP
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
                min(1.55, cw - 0.36),
                0.32,
                theme["pill_ok_bg"] if idx % 2 == 0 else theme["pill_warn_bg"],
                rounded=True,
            )
            _add_tb(
                s2,
                x + 0.2,
                2.27,
                min(1.5, cw - 0.4),
                0.28,
                label,
                size=_BODY_PT,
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
                size=_BODY_PT,
                color=_TEXT_MUTED,
                align=PP_ALIGN.CENTER,
            )

    _add_rect(s2, 0.7, 4.5, 11.9, 2.0, theme["soft_bg"], line_color=_BORDER_SOFT, rounded=True)
    _add_tb(s2, 1.0, 4.72, 11.3, 0.35, "本阶段内容覆盖说明", size=15, bold=True, color=_TEXT_DARK)
    summary_lines = [str(x) for x in (payload.get("summary_lines") or [])]
    _add_tb(s2, 1.0, 5.18, 11.3, 1.15, "\n".join(summary_lines), size=_BODY_PT, color=_TEXT_DARK)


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
        Inches(min(4.4, 0.44 * (len(rows) + 1))),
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
                r.font.size = Pt(_BODY_PT)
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
                    r.font.size = Pt(_BODY_PT)
                    r.font.color.rgb = _TEXT_DARK


def _add_story_photo(
    slide: Any,
    payload: dict[str, Any],
    spec: dict[str, Any],
    ctx: dict[str, Any],
    *,
    left: float,
    top: float,
    width: float,
    height: float,
) -> None:
    theme = ctx["theme"]
    blobs_root = ctx.get("blobs_root")
    photos = payload.get("photos") or []
    if photos:
        photo = photos[0]
        try:
            raw = _blobs.read_blob(photo["blob_rel_path"], blobs_root=blobs_root)
            cap_h = 0.36
            max_w, max_h = width, max(0.5, height - cap_h - 0.08)
            pic_w, pic_h = max_w, None
            pic_left, pic_top = left, top
            try:
                from PIL import Image

                with Image.open(io.BytesIO(raw)) as im:
                    iw, ih = im.size
                if iw > 0 and ih > 0:
                    scale = min(max_w / iw, max_h / ih)
                    pic_w = iw * scale
                    pic_h = ih * scale
                    pic_left = left + (width - pic_w) / 2
                    pic_top = top + (max_h - pic_h) / 2
            except Exception as exc:  # noqa: BLE001
                log.debug("PPT 照片尺寸读取失败，回退固定宽度 (%s): %s", photo.get("orig_filename"), exc)
                pic_w, pic_h = max_w, None
            if pic_h is None:
                slide.shapes.add_picture(io.BytesIO(raw), Inches(left), Inches(top), width=Inches(max_w))
            else:
                slide.shapes.add_picture(
                    io.BytesIO(raw),
                    Inches(pic_left),
                    Inches(pic_top),
                    width=Inches(pic_w),
                    height=Inches(pic_h),
                )
            cap = (str(spec.get("title") or "") + " · 现场记录")[:24]
            _add_rect(slide, left + 0.15, top + height - cap_h - 0.04, min(4.2, width - 0.3), cap_h, _TEXT_DARK, rounded=True)
            _add_tb(
                slide,
                left + 0.22,
                top + height - cap_h,
                min(4.06, width - 0.44),
                0.28,
                cap,
                size=_BODY_PT,
                color=_WHITE,
                align=PP_ALIGN.CENTER,
            )
            return
        except Exception as exc:  # noqa: BLE001
            log.debug("PPT 插图跳过 (%s): %s", photo.get("orig_filename"), exc)

    # 无图：浅底 + 强调边框的图片 Prompt 占位框
    _add_rect(slide, left, top, width, height, theme["soft_bg"], line_color=theme["accent"], rounded=True)
    _add_tb(
        slide,
        left + 0.25,
        top + max(0.25, height / 2 - 0.45),
        width - 0.5,
        0.4,
        "[图片Prompt]",
        size=16,
        bold=True,
        color=theme["accent"],
        align=PP_ALIGN.CENTER,
    )
    prompt_hint = str(
        payload.get("image_prompt")
        or f"建议配图：{spec.get('title') or ''} 现场互动 / 居民参与真实照片"
    )
    _add_tb(
        slide,
        left + 0.25,
        top + max(0.7, height / 2 - 0.02),
        width - 0.5,
        max(0.7, height / 2 - 0.1),
        prompt_hint,
        size=_BODY_PT,
        color=_TEXT_MUTED,
        align=PP_ALIGN.CENTER,
    )


def _add_story_text_card(
    slide: Any,
    payload: dict[str, Any],
    theme: dict[str, Any],
    *,
    left: float,
    top: float,
    width: float,
    height: float,
) -> None:
    _add_rect(slide, left, top, width, height, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
    _add_rect(slide, left + 0.25, top + 0.22, 1.55, 0.34, theme["pill_warn_bg"], rounded=True)
    _add_tb(
        slide,
        left + 0.25,
        top + 0.24,
        1.55,
        0.28,
        str(payload.get("story_label") or "执行亮点"),
        size=_BODY_PT,
        bold=True,
        color=theme["pill_warn_fg"],
        align=PP_ALIGN.CENTER,
    )
    bullets = [str(b) for b in (payload.get("bullets") or [])]
    if not bullets:
        bullets = ["现场已留存真实照片，可补充具体居民故事与成效数据。"]
    _add_bullets(
        slide,
        left + 0.25,
        top + 0.7,
        width - 0.5,
        max(0.6, height - 0.9),
        bullets,
        size=_BODY_PT,
        color=_TEXT_DARK,
    )


def _render_story_case(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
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

    grid = str(spec.get("bento_grid") or "two_col")
    gap = _BENTO_GAP
    content_left, content_top, content_w, content_h = 0.7, 1.85, 11.9, 4.85
    if grid == "hero_top":
        img_h = 2.6
        text_top = content_top + img_h + gap
        text_h = content_top + content_h - text_top
        _add_story_photo(sa, payload, spec, ctx, left=content_left, top=content_top, width=content_w, height=img_h)
        _add_story_text_card(sa, payload, theme, left=content_left, top=text_top, width=content_w, height=text_h)
    elif grid == "asymmetric":
        left_w = 4.4
        right_w = content_w - left_w - gap
        _add_story_text_card(sa, payload, theme, left=content_left, top=content_top, width=left_w, height=content_h)
        _add_story_photo(
            sa, payload, spec, ctx,
            left=content_left + left_w + gap, top=content_top, width=right_w, height=content_h,
        )
    else:
        left_w = (content_w - gap) / 2
        right_w = left_w
        _add_story_text_card(sa, payload, theme, left=content_left, top=content_top, width=left_w, height=content_h)
        _add_story_photo(
            sa, payload, spec, ctx,
            left=content_left + left_w + gap, top=content_top, width=right_w, height=content_h,
        )


def _render_alignment_2col(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    s = prs.slides.add_slide(blank)
    _add_page_chrome(
        s,
        str(spec.get("kicker") or ""),
        str(spec.get("title") or ""),
        str(spec.get("subtitle") or ""),
        theme,
        ctx["footer_left"],
        ctx["page_no"],
        ctx["total_pages"],
    )
    gap = _BENTO_GAP
    col_w = (11.9 - gap) / 2
    top, h = 1.85, 4.85
    left_x = 0.7
    right_x = 0.7 + col_w + gap
    for x, title_key, items_key, pill_bg, pill_fg in (
        (left_x, "left_title", "left_items", theme["pill_ok_bg"], theme["pill_ok_fg"]),
        (right_x, "right_title", "right_items", theme["pill_warn_bg"], theme["pill_warn_fg"]),
    ):
        _add_rect(s, x, top, col_w, h, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
        title = str(payload.get(title_key) or ("项目目标与指标" if x == left_x else "实际落地逐项交账"))
        _add_rect(s, x + 0.22, top + 0.22, min(2.4, col_w - 0.44), 0.36, pill_bg, rounded=True)
        _add_tb(
            s,
            x + 0.24,
            top + 0.24,
            min(2.36, col_w - 0.48),
            0.3,
            title,
            size=_BODY_PT,
            bold=True,
            color=pill_fg,
            align=PP_ALIGN.CENTER,
        )
        _add_rect(s, x + 0.22, top + 0.72, col_w - 0.44, 0.02, _BORDER_SOFT)
        items = [str(v) for v in (payload.get(items_key) or []) if str(v).strip()]
        _add_bullets(s, x + 0.22, top + 0.88, col_w - 0.44, h - 1.1, items, size=_BODY_PT, color=_TEXT_DARK)


def _render_org_tier_chart(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    tiers = list(payload.get("tiers") or [])
    s = prs.slides.add_slide(blank)
    _add_page_chrome(
        s,
        str(spec.get("kicker") or ""),
        str(spec.get("title") or ""),
        str(spec.get("subtitle") or ""),
        theme,
        ctx["footer_left"],
        ctx["page_no"],
        ctx["total_pages"],
    )
    card_w, card_h, vgap = 8.4, 1.0, _BENTO_GAP
    start_y = 1.85
    card_x = 0.7 + (11.9 - card_w) / 2
    # 竖向连接线（先画，卡片覆盖其上，形成梯队串联）
    total_h = len(tiers) * card_h + max(0, len(tiers) - 1) * vgap
    if total_h > 0:
        _add_rect(s, card_x + card_w / 2 - 0.02, start_y, 0.04, total_h, theme["accent"])
    for idx, tier in enumerate(tiers):
        y = start_y + idx * (card_h + vgap)
        _add_rect(s, card_x, y, card_w, card_h, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
        _add_rect(s, card_x + 0.2, y + 0.2, 1.7, 0.38, theme["pill_ok_bg"] if idx % 2 == 0 else theme["pill_warn_bg"], rounded=True)
        label = str(tier.get("label") or tier.get("key") or "")
        _add_tb(
            s,
            card_x + 0.2,
            y + 0.23,
            1.7,
            0.3,
            label,
            size=_BODY_PT,
            bold=True,
            color=theme["pill_ok_fg"] if idx % 2 == 0 else theme["pill_warn_fg"],
            align=PP_ALIGN.CENTER,
        )
        desc = str(tier.get("desc") or "")
        tags = [str(t).strip() for t in (tier.get("tags") or []) if str(t).strip()]
        if tags:
            desc = f"{desc}（{' / '.join(tags)}）" if desc else " / ".join(tags)
        _add_tb(
            s,
            card_x + 2.1,
            y + 0.18,
            card_w - 2.3,
            card_h - 0.32,
            desc,
            size=_BODY_PT,
            color=_TEXT_DARK,
        )


def _render_finance_percent(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    cards = list(payload.get("cards") or [])
    bars = list(payload.get("bars") or [])
    s = prs.slides.add_slide(blank)
    _add_page_chrome(
        s,
        str(spec.get("kicker") or ""),
        str(spec.get("title") or ""),
        str(spec.get("subtitle") or ""),
        theme,
        ctx["footer_left"],
        ctx["page_no"],
        ctx["total_pages"],
    )
    gap = _BENTO_GAP
    if cards:
        cw = (11.9 - gap * (len(cards) - 1)) / len(cards)
        for idx, card in enumerate(cards):
            x = 0.7 + idx * (cw + gap)
            _add_rect(s, x, 1.85, cw, 1.95, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
            _add_rect(s, x + 0.2, 2.02, min(2.1, cw - 0.4), 0.34, theme["pill_ok_bg"] if idx % 2 == 0 else theme["pill_warn_bg"], rounded=True)
            _add_tb(
                s,
                x + 0.22,
                2.05,
                min(2.06, cw - 0.44),
                0.28,
                str(card.get("label") or ""),
                size=_BODY_PT,
                bold=True,
                color=theme["pill_ok_fg"] if idx % 2 == 0 else theme["pill_warn_fg"],
                align=PP_ALIGN.CENTER,
            )
            _add_tb(
                s,
                x + 0.15,
                2.55,
                cw - 0.3,
                0.75,
                str(card.get("value") or ""),
                size=32,
                bold=True,
                color=theme["primary"],
                align=PP_ALIGN.CENTER,
            )
            _add_tb(
                s,
                x + 0.15,
                3.36,
                cw - 0.3,
                0.32,
                str(card.get("note") or ""),
                size=_BODY_PT,
                color=_TEXT_MUTED,
                align=PP_ALIGN.CENTER,
            )

    _add_rect(s, 0.7, 4.02, 11.9, 2.55, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
    _add_tb(s, 0.95, 4.18, 11.0, 0.34, "预算执行率与任务完成进度条", size=15, bold=True, color=_TEXT_DARK)
    for idx, bar in enumerate(bars[:2]):
        y = 4.68 + idx * 0.9
        _add_tb(s, 0.95, y, 7.0, 0.3, str(bar.get("label") or ""), size=_BODY_PT, bold=True, color=_TEXT_DARK)
        try:
            pct = float(bar.get("pct") or 0.0)
        except (TypeError, ValueError):
            pct = 0.0
        pct = max(0.0, min(100.0, pct))
        _add_tb(
            s,
            9.8,
            y,
            2.5,
            0.3,
            f"{pct:.1f}%",
            size=14,
            bold=True,
            color=theme["accent"],
            align=PP_ALIGN.RIGHT,
        )
        track_w = 11.35
        _add_rect(s, 0.95, y + 0.38, track_w, 0.26, theme["soft_bg"], rounded=True)
        if pct > 0:
            fill_w = max(0.04, track_w * pct / 100.0)
            _add_rect(s, 0.95, y + 0.38, fill_w, 0.26, theme["accent"], rounded=True)
        _add_tb(s, 0.95, y + 0.68, 11.0, 0.24, str(bar.get("note") or ""), size=_BODY_PT, color=_TEXT_MUTED)


def _render_timeline_with_reflection(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    nodes = list(payload.get("nodes") or [])[:4]
    gaps = payload.get("gaps") if isinstance(payload.get("gaps"), list) else payload.get("reflection_items")
    next_steps = payload.get("next_steps") if isinstance(payload.get("next_steps"), list) else payload.get("next_items")
    gaps = [str(x) for x in (gaps or [])]
    next_steps = [str(x) for x in (next_steps or [])]
    s = prs.slides.add_slide(blank)
    _add_page_chrome(
        s,
        str(spec.get("kicker") or ""),
        str(spec.get("title") or ""),
        str(spec.get("subtitle") or ""),
        theme,
        ctx["footer_left"],
        ctx["page_no"],
        ctx["total_pages"],
    )
    gap = _BENTO_GAP
    axis_y = 2.18
    if nodes:
        _add_rect(s, 0.95, axis_y, 11.7, 0.03, theme["accent"])
        n = len(nodes)
        node_w = (11.9 - gap * (n - 1)) / n
        for idx, node in enumerate(nodes):
            x = 0.7 + idx * (node_w + gap)
            # 轴线上圆点
            dot = s.shapes.add_shape(
                MSO_SHAPE.OVAL,
                Inches(x + node_w / 2 - 0.09),
                Inches(axis_y - 0.08),
                Inches(0.18),
                Inches(0.18),
            )
            dot.fill.solid()
            dot.fill.fore_color.rgb = theme["accent"]
            dot.line.fill.background()
            _add_rect(s, x, 2.42, node_w, 1.75, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
            _add_tb(
                s,
                x + 0.15,
                2.56,
                node_w - 0.3,
                0.32,
                str(node.get("date") or "日期待定"),
                size=_BODY_PT,
                bold=True,
                color=theme["accent"],
            )
            _add_rect(s, x + 0.15, 2.94, node_w - 0.3, 0.015, _BORDER_SOFT)
            _add_tb(
                s,
                x + 0.15,
                3.05,
                node_w - 0.3,
                0.55,
                str(node.get("title") or ""),
                size=14,
                bold=True,
                color=_TEXT_DARK,
            )
            _add_tb(
                s,
                x + 0.15,
                3.72,
                node_w - 0.3,
                0.3,
                str(node.get("location") or "地点待定"),
                size=_BODY_PT,
                color=_TEXT_MUTED,
            )

    bottom_y = 4.4
    bottom_h = 2.15
    col_w = (11.9 - gap) / 2
    for idx, (title, items, pill_bg, pill_fg) in enumerate((
        ("当前短板与待补项", gaps or ["部分现场速记与照片仍可继续补充。"], theme["pill_warn_bg"], theme["pill_warn_fg"]),
        ("下一步计划", next_steps or ["按时间轴推进收口并补齐台账材料。"], theme["pill_ok_bg"], theme["pill_ok_fg"]),
    )):
        x = 0.7 + idx * (col_w + gap)
        _add_rect(s, x, bottom_y, col_w, bottom_h, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
        _add_rect(s, x + 0.2, bottom_y + 0.18, min(2.6, col_w - 0.4), 0.36, pill_bg, rounded=True)
        _add_tb(
            s,
            x + 0.22,
            bottom_y + 0.2,
            min(2.56, col_w - 0.44),
            0.3,
            title,
            size=_BODY_PT,
            bold=True,
            color=pill_fg,
            align=PP_ALIGN.CENTER,
        )
        _add_bullets(
            s,
            x + 0.22,
            bottom_y + 0.68,
            col_w - 0.44,
            bottom_h - 0.86,
            items,
            size=_BODY_PT,
            color=_TEXT_DARK,
        )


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
    pw = (11.9 - _BENTO_GAP * (p_cols - 1)) / p_cols
    for idx, u in enumerate(items):
        row, col = divmod(idx, p_cols)
        x = 0.7 + col * (pw + _BENTO_GAP)
        y = 1.95 + row * 2.35
        _add_rect(sp, x, y, pw, 2.05, theme["card_bg"], line_color=_BORDER_SOFT, rounded=True)
        _add_tb(sp, x + 0.2, y + 0.2, pw - 0.4, 0.4, str(u.get("occurred_date") or "日期待定"), size=18, bold=True, color=theme["accent"])
        _add_rect(sp, x + 0.2, y + 0.68, pw - 0.4, 0.02, _BORDER_SOFT)
        _add_tb(sp, x + 0.2, y + 0.85, pw - 0.4, 0.65, str(u.get("title") or ""), size=14, bold=True, color=_TEXT_DARK)
        _add_tb(sp, x + 0.2, y + 1.55, pw - 0.4, 0.3, str(u.get("location") or "地点待定"), size=_BODY_PT, color=_TEXT_MUTED)


def _render_closing(prs: Any, blank: Any, spec: dict[str, Any], ctx: dict[str, Any]) -> None:
    theme = ctx["theme"]
    payload = spec.get("payload") or {}
    proj_short = str(payload.get("project_short") or "")
    proj_name = str(payload.get("project_name") or "")
    range_text = str(payload.get("range_text") or "")
    se = _add_slide(prs, blank, ctx, role="closing")
    if not ctx.get("use_master_template"):
        _set_bg(se, theme["primary"])
    _add_tb(se, 0.9, 2.3, 11.5, 0.4, proj_short, size=15, bold=True, color=theme["gold"], align=PP_ALIGN.CENTER)
    _add_tb(se, 0.9, 2.95, 11.5, 0.9, str(spec.get("title") or "感谢聆听"), size=44, bold=True, color=_WHITE, align=PP_ALIGN.CENTER)
    _add_tb(se, 0.9, 3.95, 11.5, 0.5, str(spec.get("subtitle") or ""), size=18, color=RGBColor(0xE5, 0xE7, 0xEB), align=PP_ALIGN.CENTER)
    _add_rect(se, 6.2, 4.7, 0.93, 0.06, theme["gold"])
    _add_tb(se, 0.9, 5.2, 11.5, 0.4, f"{proj_name}  |  {range_text}", size=_BODY_PT, color=RGBColor(0xB8, 0xC7, 0xC2), align=PP_ALIGN.CENTER)


LAYOUT_RENDERERS: dict[str, Callable[..., None]] = {
    "cover": _render_cover,
    "kpi_overview": _render_kpi_overview,
    "table_list": _render_table_list,
    "story_case": _render_story_case,
    "pending_schedule": _render_pending_schedule,
    "closing": _render_closing,
    "alignment_2col": _render_alignment_2col,
    "org_tier_chart": _render_org_tier_chart,
    "finance_percent": _render_finance_percent,
    "timeline_with_reflection": _render_timeline_with_reflection,
}


def _write_speaker_notes(slide: Any, slide_spec: dict[str, Any], *, notes_template_slide: Any = None) -> None:
    notes = str(slide_spec.get("speaker_notes") or "").strip()
    sources = [str(x).strip() for x in (slide_spec.get("data_sources") or []) if str(x).strip()]
    source_text = "\n".join(sources) if sources else "项目台账与原始留痕"
    text = f"【串台词】\n{notes}\n\n【数据来源与依据】\n{source_text}"
    try:
        ns = slide.notes_slide
        if ns.notes_text_frame is None and notes_template_slide is not None and notes_template_slide.has_notes_slide:
            dst_tree = ns._element.find(qn("p:cSld")).find(qn("p:spTree"))
            src_tree = notes_template_slide.notes_slide._element.find(qn("p:cSld")).find(qn("p:spTree"))
            for child in list(src_tree):
                if child.tag.endswith(("}nvGrpSpPr", "}grpSpPr")):
                    continue
                dst_tree.append(copy.deepcopy(child))
        tf = ns.notes_text_frame
        if tf is not None:
            tf.text = text
    except Exception as exc:  # noqa: BLE001 - 备注写入失败不阻塞渲染
        log.debug("写入 PPT 演讲者备注失败：%s", exc)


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

    tpl_path = _resolve_template_pptx(template_id)
    use_master_template = False
    base_shell_count = 0
    if tpl_path is not None:
        try:
            prs = Presentation(str(tpl_path))
            if len(prs.slides) >= 3:
                use_master_template = True
                base_shell_count = len(prs.slides)
                blank = prs.slide_layouts[6] if len(prs.slide_layouts) > 6 else prs.slide_layouts[0]
            else:
                prs = Presentation()
                prs.slide_width = Inches(13.333)
                prs.slide_height = Inches(7.5)
                blank = prs.slide_layouts[6]
        except Exception as exc:  # noqa: BLE001 - 模板损坏时安全回退空白绘制
            log.warning("加载 PPT 真母版失败，回退代码绘制 (%s): %s", tpl_path, exc)
            prs = Presentation()
            prs.slide_width = Inches(13.333)
            prs.slide_height = Inches(7.5)
            blank = prs.slide_layouts[6]
    else:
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
            "use_master_template": use_master_template,
        }
        before_cnt = len(prs.slides)
        renderer(prs, blank, slide_spec, ctx)
        # 内容页若使用了真母版，把底板背景和装饰层补在最底层
        if use_master_template and layout not in ("cover", "closing") and len(prs.slides) > before_cnt:
            new_slide = prs.slides[-1]
            src = prs.slides[1]
            src_bg = src._element.find(qn("p:cSld")).find(qn("p:bg"))
            if src_bg is not None:
                dst_csld = new_slide._element.find(qn("p:cSld"))
                old_bg = dst_csld.find(qn("p:bg"))
                if old_bg is not None:
                    dst_csld.remove(old_bg)
                dst_csld.insert(0, copy.deepcopy(src_bg))
        if len(prs.slides) > before_cnt:
            tpl_notes_src = prs.slides[0] if use_master_template else None
            _write_speaker_notes(prs.slides[-1], slide_spec, notes_template_slide=tpl_notes_src)

    if use_master_template and base_shell_count > 0:
        for _ in range(base_shell_count):
            _delete_slide(prs, 0)

    buf = io.BytesIO()
    prs.save(buf)
    return buf.getvalue(), len(prs.slides)
