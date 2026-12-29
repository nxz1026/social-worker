"""PPT 4 层框架 · 纯代码 0.1 秒质检门禁。

对生成的 .pptx bytes 做 zip 完整性、页数、配图、占位 Prompt、单页字数与
演讲者备注完整性检查，返回可直接写入任务 meta 的 JSON 报告。
"""
from __future__ import annotations

import html
import io
import re
import zipfile
from typing import Any

_SLIDE_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$")
_NOTES_RE = re.compile(r"^ppt/notesSlides/notesSlide(\d+)\.xml$")
_TEXT_RE = re.compile(r"<a:t(?:\s[^>]*)?>(.*?)</a:t>", re.S)
_PIC_RE = re.compile(r"<p:pic[\s>]")

_PLACEHOLDER_MARKERS = ("图片Prompt", "待补配图占位框", "待补配图")
_NOTES_MARKERS = ("【串台词】", "【数据来源与依据】")


def _xml_text(xml_text: str) -> str:
    parts = [_unescape(m) for m in _TEXT_RE.findall(xml_text or "")]
    return "".join(parts)


def _unescape(text: str) -> str:
    try:
        return html.unescape(text)
    except Exception:  # noqa: BLE001
        return text


def verify_pptx_bytes(
    data: bytes,
    *,
    expected_pages: int | None = None,
    max_chars_per_slide: int = 600,
) -> dict[str, Any]:
    report: dict[str, Any] = {
        "zip_ok": False,
        "slide_count": 0,
        "expected_pages": expected_pages,
        "pic_count": 0,
        "prompt_placeholder_count": 0,
        "total_chars": 0,
        "over_budget_slides": [],
        "notes_complete_count": 0,
        "ok": False,
    }
    if not data:
        return report

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            if zf.testzip() is not None:
                return report
            names = zf.namelist()
            report["zip_ok"] = True

            slide_files: list[tuple[int, str]] = []
            for name in names:
                m = _SLIDE_RE.match(name)
                if m:
                    slide_files.append((int(m.group(1)), name))
            slide_files.sort(key=lambda x: x[0])
            report["slide_count"] = len(slide_files)

            total_chars = 0
            over_budget: list[int] = []
            pic_count = 0
            placeholder_count = 0
            for page_no, name in slide_files:
                raw = zf.read(name).decode("utf-8", errors="replace")
                pic_count += len(_PIC_RE.findall(raw))
                text = _xml_text(raw)
                chars = len(text)
                total_chars += chars
                if max_chars_per_slide > 0 and chars > max_chars_per_slide:
                    over_budget.append(page_no)
                if any(marker in text for marker in _PLACEHOLDER_MARKERS):
                    placeholder_count += 1

            report["pic_count"] = pic_count
            report["prompt_placeholder_count"] = placeholder_count
            report["total_chars"] = total_chars
            report["over_budget_slides"] = over_budget

            notes_files = sorted(
                name for name in names if _NOTES_RE.match(name)
            )
            notes_complete = 0
            for name in notes_files:
                raw = zf.read(name).decode("utf-8", errors="replace")
                text = _xml_text(raw)
                if all(marker in text for marker in _NOTES_MARKERS):
                    notes_complete += 1
            report["notes_complete_count"] = notes_complete
    except Exception:  # noqa: BLE001 - 损坏 zip 等统一返回失败报告
        return report

    page_ok = expected_pages is None or report["slide_count"] == int(expected_pages)
    notes_ok = report["slide_count"] > 0 and report["notes_complete_count"] >= report["slide_count"]
    report["ok"] = bool(
        report["zip_ok"]
        and report["slide_count"] > 0
        and page_ok
        and not report["over_budget_slides"]
        and notes_ok
    )
    return report
