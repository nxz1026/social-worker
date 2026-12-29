#!/usr/bin/env python3
"""将参考汇报 .pptx 拆解为脱敏 3 页真母版底板（封面壳 / 内容页壳 / 封底壳）。

保留原版背景、主题 XML、封面与封底几何装饰图形（圆弧、点阵等）及阴影风格；
清空所有业务文字、图片与中间业务卡片，并做零残留校验。

用法：
  python3 scripts/extract_ppt_template.py <input.pptx> <output.pptx> \
      [--cover-idx 0] [--content-idx 1] [--closing-idx 11] \
      [--forbidden "示例社区,示例机构"]
"""
from __future__ import annotations

import argparse
import re
import shutil
import tempfile
import zipfile
from pathlib import Path

from pptx import Presentation
from pptx.oxml.ns import qn


def _remove_shape(sh) -> None:
    el = sh._element
    parent = el.getparent()
    if parent is not None:
        parent.remove(el)


def _delete_slide(prs: Presentation, slide_idx: int) -> None:
    sldIdLst = prs.slides._sldIdLst
    sldId = list(sldIdLst)[slide_idx]
    rId = sldId.get(qn("r:id"))
    sldIdLst.remove(sldId)
    if rId and rId in prs.part.rels:
        prs.part.drop_rel(rId)


def _clean_slide_shapes(slide, *, is_content_shell: bool) -> int:
    removed = 0
    for sh in list(slide.shapes):
        # 任何图片一律移除
        if sh.shape_type == 13 or sh._element.tag.endswith("}pic"):
            _remove_shape(sh)
            removed += 1
            continue
        # 任何包含文字的 shape 一律移除
        if sh.has_text_frame and sh.text_frame.text.strip():
            _remove_shape(sh)
            removed += 1
            continue
        # 内容页壳：移除正文区的所有业务卡片/线条，仅保留底部页脚区域装饰（top >= 6.9in）
        if is_content_shell:
            if sh.top.inches < 6.9:
                _remove_shape(sh)
                removed += 1
                continue
    # 清空原备注
    if slide.has_notes_slide:
        try:
            tf = slide.notes_slide.notes_text_frame
            if tf is not None:
                tf.text = ""
        except Exception:
            pass
    return removed


def _strip_unused_media_from_zip(pptx_path: Path) -> int:
    """确保压缩包内无任何残留 ppt/media/* 文件，且 ZIP 完整（同目录原子替换）。"""
    import os

    removed_media = 0
    with tempfile.NamedTemporaryFile(suffix=".pptx", dir=str(pptx_path.parent), delete=False) as tf:
        tmp_path = Path(tf.name)
    try:
        with zipfile.ZipFile(pptx_path, "r") as zin, zipfile.ZipFile(
            tmp_path, "w", zipfile.ZIP_DEFLATED
        ) as zout:
            for item in zin.infolist():
                if item.filename.startswith("ppt/media/"):
                    removed_media += 1
                    continue
                data = zin.read(item.filename)
                # 同步剔除 slide rels 里指向 ../media/ 的悬空引用
                if re.match(r"ppt/slides/_rels/slide\d+\.xml\.rels$", item.filename):
                    txt = data.decode("utf-8", errors="ignore")
                    txt = re.sub(
                        r'<Relationship\b[^>]*Target="\.\./media/[^"]*"[^>]*/>',
                        "",
                        txt,
                    )
                    data = txt.encode("utf-8")
                zout.writestr(item, data)
        os.replace(tmp_path, pptx_path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
    return removed_media


def extract_template(
    src: Path,
    dst: Path,
    *,
    cover_idx: int = 0,
    content_idx: int = 1,
    closing_idx: int = 11,
    forbidden: list[str] | None = None,
) -> dict:
    prs = Presentation(str(src))
    total = len(prs.slides)
    idxs = (cover_idx, content_idx, closing_idx)
    if any(i < 0 or i >= total for i in idxs):
        raise ValueError(f"页码越界：模板仅 {total} 页")
    if len(set(idxs)) != 3:
        raise ValueError("cover_idx / content_idx / closing_idx 不能重复")

    keep = {cover_idx, content_idx, closing_idx}
    # 清理要保留的 3 张底板
    removed_shapes = {
        "cover": _clean_slide_shapes(prs.slides[cover_idx], is_content_shell=False),
        "content": _clean_slide_shapes(prs.slides[content_idx], is_content_shell=True),
        "closing": _clean_slide_shapes(prs.slides[closing_idx], is_content_shell=False),
    }

    # 从后往前删掉其余所有页
    for i in range(total - 1, -1, -1):
        if i not in keep:
            _delete_slide(prs, i)

    dst.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(dst))
    removed_media = _strip_unused_media_from_zip(dst)

    # 严格零残留校验
    with zipfile.ZipFile(dst, "r") as z:
        zip_ok = z.testzip() is None
        names = z.namelist()
        slide_files = sorted(n for n in names if re.match(r"ppt/slides/slide\d+\.xml$", n))
        media_files = [n for n in names if n.startswith("ppt/media/")]
        pics = sum(z.read(n).decode("utf-8", errors="ignore").count("<p:pic>") for n in slide_files)
        all_xml = "".join(z.read(n).decode("utf-8", errors="ignore") for n in slide_files)
        plain = "".join(re.findall(r"<a:t>(.*?)</a:t>", all_xml, re.S))
        residuals = {kw: plain.count(kw) for kw in (forbidden or []) if kw}
        # 仅对非纯数字关键词检查原始 XML 属性/名称残留，避免误报形状自增 id="138"
        xml_residuals = {
            kw: all_xml.count(kw)
            for kw in (forbidden or [])
            if kw and not kw.isdigit() and all_xml.count(kw) > 0
        }

    return {
        "zip_ok": zip_ok,
        "output": str(dst),
        "size_bytes": dst.stat().st_size,
        "slides": len(slide_files),
        "pics": pics,
        "media_files": len(media_files),
        "removed_media": removed_media,
        "removed_shapes": removed_shapes,
        "text_chars": len(plain.strip()),
        "residuals": residuals,
        "xml_residuals": xml_residuals,
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("src")
    ap.add_argument("dst")
    ap.add_argument("--cover-idx", type=int, default=0)
    ap.add_argument("--content-idx", type=int, default=1)
    ap.add_argument("--closing-idx", type=int, default=11)
    ap.add_argument("--forbidden", default="")
    args = ap.parse_args()

    forbidden = [x.strip() for x in args.forbidden.split(",") if x.strip()]
    report = extract_template(
        Path(args.src),
        Path(args.dst),
        cover_idx=args.cover_idx,
        content_idx=args.content_idx,
        closing_idx=args.closing_idx,
        forbidden=forbidden,
    )
    print(report)
    if (
        not report["zip_ok"]
        or report["slides"] != 3
        or report["pics"] != 0
        or report["media_files"] != 0
        or report["text_chars"] != 0
        or any(v > 0 for v in report["residuals"].values())
        or bool(report["xml_residuals"])
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
