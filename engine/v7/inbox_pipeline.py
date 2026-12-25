"""v7 统一收件箱（Unified Inbox）多模态分拣与事实增量提炼流水线。

设计原则：
- 0-LLM 为主：音频走本机 faster-whisper，图片走本地 RapidOCR，发票走 engine.invoice，
  普通照片走 engine.photos 防膨胀压缩后入 Blob 池；
- 默认先生成待确认提议（status='pending'），支持 `auto_apply=True` 或人工一键确认落库；
- 高敏证件号/手机号统一走 engine.llm_guardrails 检测与脱敏。
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from engine import asr as _asr
from engine import invoice as _invoice
from engine import llm_guardrails as _guardrails
from engine import suites


def _compress_image(data: bytes, max_edge: int = 1600, quality: int = 85) -> tuple[bytes, int, int]:
    """防膨胀压缩图片（内联自 engine/photos.py）：超边缩放、不比原图大才替换。"""
    from io import BytesIO
    from PIL import Image

    if not data:
        raise ValueError("图片内容为空")
    with Image.open(BytesIO(data)) as img:
        img.load()
        if img.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", img.size, (255, 255, 255))
            rgba = img.convert("RGBA")
            bg.paste(rgba, mask=rgba.split()[3])
            rgb = bg
        else:
            rgb = img.convert("RGB")
        orig_size = img.size
    if max(rgb.size) > max_edge:
        rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
    out = BytesIO()
    rgb.save(out, format="JPEG", quality=quality, optimize=True)
    enc = out.getvalue()
    if len(enc) >= len(data):
        return data, orig_size[0], orig_size[1]
    return enc, rgb.width, rgb.height
from . import blob_store as _blobs
from . import db as _db
from . import local_ocr as _local_ocr
from . import repo as _repo

log = logging.getLogger("socialwork.v7.inbox")

_MATERIAL_KEYWORDS = (
    "横幅", "条幅", "展板", "易拉宝", "物资", "物料", "礼品", "奖品",
    "慰问", "实物", "发放", "背心", "马甲", "手套", "牛奶", "水果",
    "大米", "食用油", "抽纸", "矿泉水", "kt板", "KT板",
)
_SIGNED_MAP: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("signin", ("签到表", "签到")),
    ("satisfaction_raw", ("满意度测评表", "满意度调查表", "满意度问卷", "问卷", "满意度")),
    ("supervision", ("监督记录", "监督纪律", "监督")),
)
_OFFICE_EXTS = {".docx", ".doc", ".xlsx", ".xls"}
_INVOICE_TEXT_HINTS = ("电子发票", "增值税", "价税合计", "发票号码", "发票代码", "统一社会信用代码", "定额发票", "收据")

_ACTUAL_COUNT_RE = re.compile(r"(?:实到|实际到场|实际参与|到场|来了|共参加|参加人数|共到)\s*(?:约)?\s*(\d{1,4})\s*(?:位|名|人)")
_VOLUNTEER_COUNT_RE = re.compile(r"志愿者\s*(?:共|约)?\s*(\d{1,3})\s*(?:位|名|人)")
_DATE_EXTRACT_RE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?")
_AMT_TEXT_RE = re.compile(r"[¥￥]\s*([\d,]+\.\d{2})|合计[：:\s]*([\d,]+(?:\.\d{1,2})?)\s*元")
_INV_NO_TEXT_RE = re.compile(r"\b(\d{20})\b")
_HIGHLIGHT_HINTS = ("反馈", "表示", "称赞", "觉得", "希望", "感动", "点赞", "解压", "开心", "教大家", "亮点", "好评", "表扬")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _hydrate_inbox_row(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["proposed_action"] = _db.json_loads(out.get("proposed_action"), {})
    try:
        out["confidence"] = float(out.get("confidence") or 0.0)
    except (TypeError, ValueError):
        out["confidence"] = 0.0
    return out


def _extract_item_tokens(text: str) -> list[str]:
    """从 OCR/品名中清洗出可用于包含匹配的短词根。"""
    s = str(text or "").strip()
    if not s:
        return []
    parts = [p.strip() for p in re.split(r"[、,，/；;\s*()（）]+", s) if p.strip()]
    return [p for p in parts if len(p) >= 2]


def _match_expense_items(text: str, known_items: list[str]) -> list[str]:
    """用本地文本（文件名 + OCR）匹配本场已知采购/报销品名与常见物资词。"""
    hay = str(text or "").lower()
    if not hay:
        return []
    matched: list[str] = []
    for item in known_items:
        it = str(item or "").strip()
        if not it:
            continue
        if it.lower() in hay:
            if it not in matched:
                matched.append(it)
            continue
        # 宽松词根匹配（如「伊利纯牛奶」命中「纯牛奶」/「牛奶」）
        for sub_kw in _MATERIAL_KEYWORDS:
            if sub_kw.lower() in it.lower() and sub_kw.lower() in hay:
                if it not in matched:
                    matched.append(it)
                break
    return matched


def _known_material_names(conn: Any, unit_id: str | None) -> list[str]:
    if not unit_id:
        return []
    names: list[str] = []
    for exp in _repo.list_unit_expenses(conn, unit_id):
        n = str(exp.get("item_name") or "").strip()
        if n and n not in names:
            names.append(n)
    facts = _repo.get_unit_facts(conn, unit_id) or {}
    plan = facts.get("plan_payload") if isinstance(facts.get("plan_payload"), dict) else {}
    for mat in (plan.get("物资") or []):
        if isinstance(mat, dict):
            n = str(mat.get("名称") or "").strip()
            if n and n not in names:
                names.append(n)
    return names


def _parse_text_fact_patch(text: str) -> tuple[dict[str, Any], list[str]]:
    """从口述/文字速记中零成本抽取事实字段增量与亮点句。"""
    clean = str(text or "").strip()
    patch: dict[str, Any] = {}
    highlights: list[str] = []
    if not clean:
        return patch, highlights

    m_act = _ACTUAL_COUNT_RE.search(clean)
    if m_act:
        patch["actual_count"] = int(m_act.group(1))
    m_vol = _VOLUNTEER_COUNT_RE.search(clean)
    if m_vol:
        patch["volunteer_count"] = int(m_vol.group(1))
    m_date = _DATE_EXTRACT_RE.search(clean)
    if m_date:
        y, mo, d = int(m_date.group(1)), int(m_date.group(2)), int(m_date.group(3))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            patch["occurred_date"] = f"{y:04d}-{mo:02d}-{d:02d}"

    for seg in re.split(r"[。！？!?；;\n]+", clean):
        s = seg.strip()
        if len(s) >= 6 and any(h in s for h in _HIGHLIGHT_HINTS):
            highlights.append(s)
    if highlights:
        patch["highlights"] = highlights[:5]
    return patch, highlights


def _parse_invoice_bytes(
    data: bytes,
    filename: str,
    ocr_text: str,
) -> dict[str, Any] | None:
    """结合 engine.invoice 与本地 OCR 判断是否为发票/票据并提取字段。"""
    ext = Path(filename or "").suffix.lower()
    stem = Path(filename or "").stem
    low_name = (filename or "").lower()
    looks_like_invoice = (
        "发票" in low_name
        or "票据" in low_name
        or "收据" in low_name
        or any(h in (ocr_text or "") for h in _INVOICE_TEXT_HINTS)
    )

    info: dict[str, Any] = {}
    if ext == ".pdf":
        fd, tmp_name = tempfile.mkstemp(prefix="sw-inv-", suffix=".pdf")
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            tmp_path.write_bytes(data)
            parsed = _invoice.parse_invoice_pdf(tmp_path)
            if parsed.get("amount") is not None or parsed.get("invoice_no"):
                info = parsed
                looks_like_invoice = True
            elif any(h in str(parsed.get("raw") or "") for h in _INVOICE_TEXT_HINTS):
                looks_like_invoice = True
                info = parsed
        except Exception as exc:
            log.debug("解析 PDF 发票失败 (%s): %s", filename, exc)
        finally:
            tmp_path.unlink(missing_ok=True)
        # 若临时随机名丢了原文件名，再用原文件名补一次
        if not info.get("amount"):
            named = _invoice._from_name(stem)
            if named:
                info.update(named)
                looks_like_invoice = True
    else:
        named = _invoice._from_name(stem)
        if named:
            info.update(named)
            looks_like_invoice = True

    if not looks_like_invoice:
        return None

    # 从 OCR 兜底提取金额、日期、票号
    if info.get("amount") is None and ocr_text:
        m_amt = _AMT_TEXT_RE.search(ocr_text)
        if m_amt:
            raw_amt = (m_amt.group(1) or m_amt.group(2) or "").replace(",", "")
            try:
                info["amount"] = float(raw_amt)
            except ValueError:
                pass
    if not info.get("invoice_no") and ocr_text:
        m_no = _INV_NO_TEXT_RE.search(ocr_text)
        if m_no:
            info["invoice_no"] = m_no.group(1)
    if not info.get("date") and ocr_text:
        m_d = _DATE_EXTRACT_RE.search(ocr_text)
        if m_d:
            y, mo, d = int(m_d.group(1)), int(m_d.group(2)), int(m_d.group(3))
            if 1 <= mo <= 12 and 1 <= d <= 31:
                info["date"] = f"{y:04d}-{mo:02d}-{d:02d}"
    if not info.get("item") and ocr_text:
        text_item = _invoice._text_item(ocr_text)
        if text_item:
            info["item"] = text_item
    return info


def _match_signed_key(filename: str, ocr_text: str) -> str | None:
    hay = f"{filename}\n{ocr_text or ''}"
    for key, keywords in _SIGNED_MAP:
        if any(kw in hay for kw in keywords):
            return key
    return None


def _match_office_deliverable_key(
    filename: str,
    suite_name: str,
    unit_kind: str,
) -> str | None:
    profile = suites.suite_unit_profile(suite_name, unit_kind=unit_kind)
    for spec in profile.get("deliverables") or []:
        if spec.get("kind") == "asset_collection":
            continue
        prefixes = spec.get("prefixes") or ([spec["prefix"]] if spec.get("prefix") else [])
        if any(filename.startswith(str(p)) for p in prefixes):
            return str(spec["key"])
    for spec in profile.get("deliverables") or []:
        if spec.get("kind") == "asset_collection":
            continue
        kws = spec.get("keywords") or []
        if any(str(kw) in filename for kw in kws):
            return str(spec["key"])
    return None


_ID_CARD_RE = re.compile(
    r"(?<![A-Za-z0-9])([1-9]\d{5})((?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{3})([\dXx])(?![A-Za-z0-9])"
)
_BANK_CARD_RE = re.compile(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)")


def mask_high_risk_pii(text: str) -> str:
    """脱敏手机号（含连字符/空格）、18 位身份证号与银行卡号，防止明文高敏信息落库。"""
    s = str(text or "")
    s = re.sub(r"(?<!\d)(1[3-9]\d)[-\s]?(\d{4})[-\s]?(\d{4})(?!\d)", r"\1****\3", s)
    s, _ = _guardrails.mask_phones(s)
    s = _ID_CARD_RE.sub(lambda m: f"{m.group(1)}********{m.group(3)}", s)
    s = _BANK_CARD_RE.sub(lambda m: f"{m.group(1)}********{m.group(2)}", s)
    return s


def _mask_and_check_pii(text: str, warnings: list[str]) -> str:
    pii = _guardrails.detect_pii(text)
    if pii.get("has_high_risk"):
        warnings.append("检测到高敏证件号/银行卡号，已自动脱敏处理")
    return mask_high_risk_pii(text)


def _create_inbox_row(
    conn: Any,
    *,
    project_id: str,
    unit_id: str | None,
    asset_id: str | None,
    raw_text: str,
    detected_kind: str,
    confidence: float,
    proposed_action: dict[str, Any],
    created_by: str,
) -> dict[str, Any]:
    iid = _db.new_id("inb")
    _db.execute(
        conn,
        """
        INSERT INTO v7_inbox_items (
            id, project_id, unit_id, asset_id, raw_text, detected_kind,
            confidence, proposed_action, status, created_by
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, 'pending', %s)
        """,
        (
            iid,
            project_id,
            unit_id,
            asset_id,
            str(raw_text or ""),
            detected_kind,
            float(confidence),
            _db.json_dumps(proposed_action),
            str(created_by or ""),
        ),
    )
    conn.commit()
    return _hydrate_inbox_row(
        _db.fetchone_dict(conn, "SELECT * FROM v7_inbox_items WHERE id = %s", (iid,))
    ) or {"id": iid, "detected_kind": detected_kind, "status": "pending"}


def ingest_inbox_item(
    conn: Any,
    *,
    project_id: str,
    unit_id: str | None = None,
    data: bytes | None = None,
    orig_filename: str = "",
    raw_text: str = "",
    mime_type: str = "",
    uploaded_by: str = "",
    auto_apply: bool = False,
    blobs_root: Path | str | None = None,
    ocr_fn: Callable[[bytes], str] | None = None,
    asr_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """接收单条多模态输入（文件或自由文本），自动分拣并生成待确认动作。"""
    proj = _repo.get_project(conn, project_id)
    if proj is None:
        raise FileNotFoundError(f"项目不存在：{project_id}")
    pid = proj["id"]
    suite_name = str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME)
    wl = suites.suite_consumable_whitelist(suite_name)

    unit = _repo.get_unit(conn, unit_id) if unit_id else None
    unit_kind = str((unit or {}).get("unit_kind") or "activity")
    known_items = _known_material_names(conn, unit["id"] if unit else None)

    do_ocr = ocr_fn or (lambda b: _local_ocr.recognize_image_bytes(b, filename=orig_filename or "image.jpg"))
    do_asr = asr_fn or _asr.transcribe_audio_bytes

    filename = Path(str(orig_filename or "")).name if orig_filename else ""
    ext = Path(filename).suffix.lower() if filename else ""
    media_kind = _blobs.infer_media_kind(filename, mime_type) if (data is not None and filename) else ""

    asset_id: str | None = None
    detected_kind = "voice_note"
    confidence = 0.80
    proposed: dict[str, Any] = {}
    stored_text = str(raw_text or "").strip()
    warnings: list[str] = []

    if data is not None and filename:
        # 1. 音频：转写后走文本事实抽取
        if media_kind == "audio":
            asset = _blobs.put_blob(
                conn,
                data,
                orig_filename=filename,
                project_id=pid,
                unit_id=unit["id"] if unit else None,
                mime_type=mime_type,
                media_kind="audio",
                uploaded_by=uploaded_by,
                extracted_meta={"collection_key": "extra_evidence"},
                blobs_root=blobs_root,
            )
            asset_id = asset["id"]
            detected_kind = "voice_note"
            try:
                asr_res = do_asr(data, filename=filename, language="zh")
                transcribed = str((asr_res or {}).get("text") or "").strip()
                if transcribed:
                    stored_text = transcribed if not stored_text else f"{stored_text}\n{transcribed}"
                    confidence = 0.90
            except Exception as exc:
                warnings.append(f"语音转写不可用，已保留原音频：{exc}")
                confidence = 0.40

            if stored_text:
                pii = _guardrails.detect_pii(stored_text)
                if pii.get("has_high_risk"):
                    warnings.append("检测到高敏证件号/银行卡号，请脱敏后再入账")
                masked, _ = _guardrails.mask_phones(stored_text)
                stored_text = masked
                fpatch, _ = _parse_text_fact_patch(stored_text)
                proposed = {
                    "note": {"content": stored_text, "source": "feishu_voice", "audio_asset_id": asset_id},
                    "facts_patch": fpatch,
                    "warnings": warnings,
                }
            else:
                proposed = {"warnings": warnings}

        # 2. 图片（压缩防膨胀 + OCR + 票据/签字/物资三分流）
        elif media_kind == "photo":
            ocr_text = ""
            try:
                ocr_text = str(do_ocr(data) or "").strip()
            except Exception as exc:
                log.debug("OCR 失败 (%s): %s", filename, exc)

            inv_info = _parse_invoice_bytes(data, filename, ocr_text)
            if inv_info is not None:
                detected_kind = "invoice"
                confidence = 0.92 if inv_info.get("amount") is not None else 0.70
                inv_no = str(inv_info.get("invoice_no") or "").strip()
                item_name = str(inv_info.get("item") or inv_info.get("merchant") or "未命名报销项").strip()
                amt = float(inv_info.get("amount") or 0.0)
                is_cons = any(w in item_name for w in wl)
                asset = _blobs.put_blob(
                    conn,
                    data,
                    orig_filename=filename,
                    project_id=pid,
                    unit_id=unit["id"] if unit else None,
                    mime_type=mime_type,
                    media_kind="photo",
                    uploaded_by=uploaded_by,
                    ocr_text=ocr_text,
                    invoice_no=inv_no,
                    extracted_meta={"collection_key": "invoices", "invoice": inv_info},
                    blobs_root=blobs_root,
                )
                asset_id = asset["id"]
                proposed = {
                    "collection_key": "invoices",
                    "expense_row": {
                        "budget_category": "活动物资费",
                        "item_name": item_name,
                        "amount": amt,
                        "unit_price": amt,
                        "merchant": str(inv_info.get("merchant") or ""),
                        "invoice_no": inv_no,
                        "invoice_date": str(inv_info.get("date") or ""),
                        "invoice_asset_id": asset_id,
                        "is_consumable": is_cons,
                    },
                }
            else:
                signed_key = _match_signed_key(filename, ocr_text)
                if signed_key:
                    detected_kind = "signed_scan"
                    confidence = 0.88
                    asset = _blobs.put_blob(
                        conn,
                        data,
                        orig_filename=filename,
                        project_id=pid,
                        unit_id=unit["id"] if unit else None,
                        mime_type=mime_type,
                        media_kind="photo",
                        uploaded_by=uploaded_by,
                        ocr_text=ocr_text,
                        extracted_meta={"signed_for": signed_key},
                        blobs_root=blobs_root,
                    )
                    asset_id = asset["id"]
                    proposed = {
                        "bind_signed": {"deliverable_key": signed_key, "asset_id": asset_id},
                    }
                else:
                    # 普通现场/物资照片：先防膨胀压缩
                    compressed = data
                    try:
                        compressed, _w, _h = _compress_image(data)
                    except Exception:
                        compressed = data
                    hay = f"{filename}\n{ocr_text}"
                    matched_items = _match_expense_items(hay, known_items)
                    is_material = bool(matched_items) or any(kw in hay for kw in _MATERIAL_KEYWORDS)
                    ckey = "photos_material" if is_material else "photos_activity"
                    detected_kind = "photo_material" if is_material else "photo_activity"
                    confidence = 0.86 if is_material else 0.82
                    asset = _blobs.put_blob(
                        conn,
                        compressed,
                        orig_filename=filename,
                        project_id=pid,
                        unit_id=unit["id"] if unit else None,
                        mime_type=mime_type,
                        media_kind="photo",
                        uploaded_by=uploaded_by,
                        ocr_text=ocr_text,
                        extracted_meta={"collection_key": ckey, "matched_items": matched_items},
                        blobs_root=blobs_root,
                    )
                    asset_id = asset["id"]
                    proposed = {
                        "collection_key": ckey,
                        "matched_items": matched_items,
                    }

        # 3. PDF：发票 / 签字扫描件 / 普通佐证
        elif media_kind == "pdf":
            inv_info = _parse_invoice_bytes(data, filename, "")
            if inv_info is not None:
                detected_kind = "invoice"
                confidence = 0.94 if inv_info.get("amount") is not None else 0.72
                inv_no = str(inv_info.get("invoice_no") or "").strip()
                item_name = str(inv_info.get("item") or inv_info.get("merchant") or "未命名报销项").strip()
                amt = float(inv_info.get("amount") or 0.0)
                is_cons = any(w in item_name for w in wl)
                asset = _blobs.put_blob(
                    conn,
                    data,
                    orig_filename=filename,
                    project_id=pid,
                    unit_id=unit["id"] if unit else None,
                    mime_type=mime_type or "application/pdf",
                    media_kind="pdf",
                    uploaded_by=uploaded_by,
                    invoice_no=inv_no,
                    extracted_meta={"collection_key": "invoices", "invoice": inv_info},
                    blobs_root=blobs_root,
                )
                asset_id = asset["id"]
                proposed = {
                    "collection_key": "invoices",
                    "expense_row": {
                        "budget_category": "活动物资费",
                        "item_name": item_name,
                        "amount": amt,
                        "unit_price": amt,
                        "merchant": str(inv_info.get("merchant") or ""),
                        "invoice_no": inv_no,
                        "invoice_date": str(inv_info.get("date") or ""),
                        "invoice_asset_id": asset_id,
                        "is_consumable": is_cons,
                    },
                }
            else:
                signed_key = _match_signed_key(filename, "")
                if signed_key:
                    detected_kind = "signed_scan"
                    confidence = 0.90
                    asset = _blobs.put_blob(
                        conn,
                        data,
                        orig_filename=filename,
                        project_id=pid,
                        unit_id=unit["id"] if unit else None,
                        mime_type=mime_type or "application/pdf",
                        media_kind="pdf",
                        uploaded_by=uploaded_by,
                        extracted_meta={"signed_for": signed_key},
                        blobs_root=blobs_root,
                    )
                    asset_id = asset["id"]
                    proposed = {"bind_signed": {"deliverable_key": signed_key, "asset_id": asset_id}}
                else:
                    detected_kind = "doc"
                    confidence = 0.75
                    asset = _blobs.put_blob(
                        conn,
                        data,
                        orig_filename=filename,
                        project_id=pid,
                        unit_id=unit["id"] if unit else None,
                        mime_type=mime_type or "application/pdf",
                        media_kind="pdf",
                        uploaded_by=uploaded_by,
                        extracted_meta={"collection_key": "extra_evidence"},
                        blobs_root=blobs_root,
                    )
                    asset_id = asset["id"]
                    proposed = {"collection_key": "extra_evidence"}

        # 4. Office 文档：按 suite 规则匹配交付物
        elif ext in _OFFICE_EXTS:
            detected_kind = "doc"
            dkey = _match_office_deliverable_key(filename, suite_name, unit_kind)
            confidence = 0.90 if dkey else 0.65
            asset = _blobs.put_blob(
                conn,
                data,
                orig_filename=filename,
                project_id=pid,
                unit_id=unit["id"] if unit else None,
                mime_type=mime_type,
                media_kind=media_kind,
                uploaded_by=uploaded_by,
                extracted_meta={"collection_key": "extra_evidence"} if not dkey else {},
                blobs_root=blobs_root,
            )
            asset_id = asset["id"]
            if dkey:
                proposed = {"bind_deliverable": {"deliverable_key": dkey, "asset_id": asset_id, "source": "uploaded"}}
            else:
                proposed = {"collection_key": "extra_evidence"}
        elif ext == ".md":
            # 拒绝将旧版 Obsidian .md 摘要文件作为 Word/Excel 交付物或佐证入库，仅提取正文作速记
            detected_kind = "voice_note"
            confidence = 0.72
            md_body = data.decode("utf-8", errors="ignore").strip()
            combined = "\n".join(x for x in (stored_text, md_body) if x).strip()[:4000]
            stored_text = _mask_and_check_pii(combined, warnings) if combined else ""
            fpatch, _ = _parse_text_fact_patch(stored_text) if stored_text else ({}, [])
            proposed = {
                "note": {"content": stored_text, "source": "web"},
                "facts_patch": fpatch,
                "warnings": warnings,
            }
        else:
            detected_kind = "doc"
            confidence = 0.60
            asset = _blobs.put_blob(
                conn,
                data,
                orig_filename=filename,
                project_id=pid,
                unit_id=unit["id"] if unit else None,
                mime_type=mime_type,
                uploaded_by=uploaded_by,
                extracted_meta={"collection_key": "extra_evidence"},
                blobs_root=blobs_root,
            )
            asset_id = asset["id"]
            proposed = {"collection_key": "extra_evidence"}

    else:
        # 5. 纯文本速记
        detected_kind = "voice_note"
        confidence = 0.88
        if stored_text:
            stored_text = _mask_and_check_pii(stored_text, warnings)
            fpatch, _ = _parse_text_fact_patch(stored_text)
            proposed = {
                "note": {"content": stored_text, "source": "web"},
                "facts_patch": fpatch,
                "warnings": warnings,
            }

    item = _create_inbox_row(
        conn,
        project_id=pid,
        unit_id=unit["id"] if unit else None,
        asset_id=asset_id,
        raw_text=stored_text,
        detected_kind=detected_kind,
        confidence=confidence,
        proposed_action=proposed,
        created_by=uploaded_by,
    )

    if auto_apply and unit is not None and not warnings:
        item = resolve_inbox_item(conn, item["id"], decision="apply", resolved_by=uploaded_by)
    return item


def list_inbox_items(
    conn: Any,
    unit_id: str,
    *,
    status: str | None = None,
) -> list[dict[str, Any]]:
    if status:
        rows = _db.fetchall_dict(
            conn,
            "SELECT * FROM v7_inbox_items WHERE unit_id = %s AND status = %s ORDER BY created_at DESC, id DESC",
            (unit_id, status),
        )
    else:
        rows = _db.fetchall_dict(
            conn,
            "SELECT * FROM v7_inbox_items WHERE unit_id = %s ORDER BY created_at DESC, id DESC",
            (unit_id,),
        )
    return [_hydrate_inbox_row(r) for r in rows if r is not None]


def resolve_inbox_item(
    conn: Any,
    inbox_id: str,
    *,
    decision: str = "apply",
    override_action: dict[str, Any] | None = None,
    resolved_by: str = "",
) -> dict[str, Any]:
    """确认采纳或忽略收件箱提议，落库 `notes / facts / expenses / deliverables`。"""
    row = _hydrate_inbox_row(
        _db.fetchone_dict(conn, "SELECT * FROM v7_inbox_items WHERE id = %s", (inbox_id,))
    )
    if row is None:
        raise FileNotFoundError(f"收件箱条目不存在：{inbox_id}")
    if row["status"] != "pending":
        return row

    dec = str(decision or "apply").strip().lower()
    if dec in ("dismiss", "ignore", "cancel"):
        _db.execute_write(
            conn,
            "UPDATE v7_inbox_items SET status = 'dismissed', resolved_at = %s WHERE id = %s",
            (_now_iso(), inbox_id),
        )
        # 若该废片未被任何正式交付物引用，解绑 unit_id 以防持续触发跨活动重图/重票红灯死锁
        aid = row.get("asset_id")
        if aid:
            ref = _db.fetchone_dict(
                conn,
                "SELECT id FROM v7_deliverables WHERE current_asset_id = %s OR signed_asset_id = %s LIMIT 1",
                (aid, aid),
            )
            if ref is None:
                _db.execute_write(conn, "UPDATE v7_assets SET unit_id = NULL WHERE id = %s", (aid,))
                _db.execute_write(conn, "DELETE FROM v7_unit_photo_slots WHERE asset_id = %s", (aid,))
        conn.commit()
        return _hydrate_inbox_row(
            _db.fetchone_dict(conn, "SELECT * FROM v7_inbox_items WHERE id = %s", (inbox_id,))
        ) or row

    action = dict(row.get("proposed_action") or {})
    if isinstance(override_action, dict):
        action.update(override_action)

    pid = row["project_id"]
    uid = row.get("unit_id")

    def _assert_asset_in_project(asset_id: str) -> None:
        a = _blobs.get_asset(conn, asset_id)
        if a is None or str(a.get("project_id") or "") != str(pid):
            raise PermissionError(f"资产 {asset_id} 不属于当前项目，拒绝跨项目绑定")

    # 1. 绑定主交付物
    bind_dlv = action.get("bind_deliverable")
    if isinstance(bind_dlv, dict) and bind_dlv.get("deliverable_key") and bind_dlv.get("asset_id"):
        _assert_asset_in_project(str(bind_dlv["asset_id"]))
        _repo.upsert_deliverable(
            conn,
            project_id=pid,
            unit_id=uid,
            deliverable_key=str(bind_dlv["deliverable_key"]),
            current_asset_id=str(bind_dlv["asset_id"]),
            source=str(bind_dlv.get("source") or "uploaded"),
            commit=False,
        )

    # 2. 绑定签字扫描件
    bind_sig = action.get("bind_signed")
    if isinstance(bind_sig, dict) and bind_sig.get("deliverable_key") and bind_sig.get("asset_id"):
        _assert_asset_in_project(str(bind_sig["asset_id"]))
        _repo.upsert_deliverable(
            conn,
            project_id=pid,
            unit_id=uid,
            deliverable_key=str(bind_sig["deliverable_key"]),
            signed_asset_id=str(bind_sig["asset_id"]),
            commit=False,
        )

    # 3. 写入发票支出行
    exp = action.get("expense_row")
    if isinstance(exp, dict) and uid and str(exp.get("item_name") or "").strip():
        cur_cnt = len(_repo.list_unit_expenses(conn, uid))
        _repo.add_unit_expense(
            conn,
            uid,
            str(exp["item_name"]).strip(),
            budget_category=str(exp.get("budget_category") or "活动物资费"),
            spec=str(exp.get("spec") or ""),
            quantity=float(exp.get("quantity") or 1.0),
            unit_price=float(exp.get("unit_price") or exp.get("amount") or 0.0),
            amount=float(exp.get("amount") or 0.0),
            merchant=str(exp.get("merchant") or ""),
            invoice_no=str(exp.get("invoice_no") or ""),
            invoice_date=str(exp.get("invoice_date") or ""),
            invoice_asset_id=exp.get("invoice_asset_id") or row.get("asset_id"),
            is_consumable=bool(exp.get("is_consumable")),
            sort_order=cur_cnt,
            commit=False,
        )

    # 4. 写入现场速记
    note_cfg = action.get("note")
    if isinstance(note_cfg, dict) and uid and str(note_cfg.get("content") or "").strip():
        _repo.add_unit_note(
            conn,
            uid,
            str(note_cfg["content"]).strip(),
            source=str(note_cfg.get("source") or "web"),
            author=str(resolved_by or row.get("created_by") or ""),
            audio_asset_id=note_cfg.get("audio_asset_id"),
            extracted_patch=action.get("facts_patch") if isinstance(action.get("facts_patch"), dict) else {},
            commit=False,
        )

    # 5. 应用事实增量（highlights 做合并去重，其余标量直接更新）
    fpatch = action.get("facts_patch")
    if isinstance(fpatch, dict) and uid and fpatch:
        cur_facts = _repo.ensure_unit_facts(conn, uid, commit=False)
        merged_patch = dict(fpatch)
        if isinstance(merged_patch.get("highlights"), list):
            existing_hl = list(cur_facts.get("highlights") or [])
            for hl in merged_patch["highlights"]:
                h = str(hl or "").strip()
                if h and h not in existing_hl:
                    existing_hl.append(h)
            merged_patch["highlights"] = existing_hl
        _repo.update_unit_facts(conn, uid, merged_patch, updated_by=resolved_by, commit=False)

    _db.execute(
        conn,
        "UPDATE v7_inbox_items SET status = 'applied', proposed_action = %s, resolved_at = %s WHERE id = %s",
        (_db.json_dumps(action), _now_iso(), inbox_id),
    )
    conn.commit()
    return _hydrate_inbox_row(
        _db.fetchone_dict(conn, "SELECT * FROM v7_inbox_items WHERE id = %s", (inbox_id,))
    ) or row
