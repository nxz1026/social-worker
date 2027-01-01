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
from engine.common import sha256_of


def _compress_image(data: bytes, max_edge: int = 1600, quality: int = 85) -> tuple[bytes, int, int]:
    """防膨胀压缩图片（内联自 engine/photos.py）：EXIF 方向转正、超边缩放、不比原图大才替换。"""
    from io import BytesIO
    from PIL import Image, ImageOps

    if not data:
        raise ValueError("图片内容为空")
    with Image.open(BytesIO(data)) as raw_img:
        raw_img.load()
        exif = raw_img.getexif()
        has_orient = exif.get(274, 1) not in (1, None)
        transposed = ImageOps.exif_transpose(raw_img)
        try:
            orig_size = transposed.size
            if transposed.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", transposed.size, (255, 255, 255))
                rgba = transposed.convert("RGBA")
                try:
                    bg.paste(rgba, mask=rgba.split()[3])
                finally:
                    rgba.close()
                rgb = bg
            else:
                rgb = transposed.convert("RGB")
        finally:
            if transposed is not raw_img:
                transposed.close()
    try:
        if max(rgb.size) > max_edge:
            rgb.thumbnail((max_edge, max_edge), Image.Resampling.LANCZOS)
        out = BytesIO()
        rgb.save(out, format="JPEG", quality=quality, optimize=True)
        enc = out.getvalue()
        if len(enc) >= len(data) and not has_orient:
            return data, orig_size[0], orig_size[1]
        return enc, rgb.width, rgb.height
    finally:
        rgb.close()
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
                log.debug("OCR 金额无法转为浮点: %s", raw_amt)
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
_ID_CARD_15_RE = re.compile(
    r"(?<![A-Za-z0-9])([1-9]\d{5})(\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])\d{2})(\d)(?![A-Za-z0-9])"
)
_BANK_CARD_RE = re.compile(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)")


def mask_high_risk_pii(text: str) -> str:
    """脱敏手机号（含连字符/空格）、15/18 位身份证号与银行卡号，防止明文高敏信息落库。"""
    s = str(text or "")
    s = re.sub(r"(?<!\d)(1[3-9]\d)[-\s]?(\d{4})[-\s]?(\d{4})(?!\d)", r"\1****\3", s)
    s, _ = _guardrails.mask_phones(s)
    s = _ID_CARD_RE.sub(lambda m: f"{m.group(1)}********{m.group(3)}", s)
    s = _ID_CARD_15_RE.sub(lambda m: f"{m.group(1)}******{m.group(3)}", s)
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


def _store_invoice_asset(
    conn: Any,
    *,
    data: bytes,
    filename: str,
    pid: str,
    uid: str | None,
    mime_type: str,
    media_kind: str,
    uploaded_by: str,
    ocr_text: str,
    inv_info: dict[str, Any],
    wl: tuple[str, ...] | set[str],
    blobs_root: Path | str | None,
) -> tuple[str, str, float, dict[str, Any]]:
    inv_no = str(inv_info.get("invoice_no") or "").strip()
    item_name = str(inv_info.get("item") or inv_info.get("merchant") or "未命名报销项").strip()
    amt = float(inv_info.get("amount") or 0.0)
    asset = _blobs.put_blob(
        conn,
        data,
        orig_filename=filename,
        project_id=pid,
        unit_id=uid,
        mime_type=mime_type,
        media_kind=media_kind,
        uploaded_by=uploaded_by,
        ocr_text=ocr_text,
        invoice_no=inv_no,
        extracted_meta={"collection_key": "invoices", "invoice": inv_info},
        blobs_root=blobs_root,
    )
    aid = asset["id"]
    base_conf = 0.94 if media_kind == "pdf" else 0.92
    low_conf = 0.72 if media_kind == "pdf" else 0.70
    return (
        aid,
        "invoice",
        base_conf if inv_info.get("amount") is not None else low_conf,
        {
            "collection_key": "invoices",
            "expense_row": {
                "budget_category": "活动物资费",
                "item_name": item_name,
                "amount": amt,
                "unit_price": amt,
                "merchant": str(inv_info.get("merchant") or ""),
                "invoice_no": inv_no,
                "invoice_date": str(inv_info.get("date") or ""),
                "invoice_asset_id": aid,
                "is_consumable": any(w in item_name for w in wl),
            },
        },
    )


def _ingest_audio_file(
    conn: Any,
    *,
    data: bytes,
    filename: str,
    pid: str,
    uid: str | None,
    mime_type: str,
    uploaded_by: str,
    stored_text: str,
    do_asr: Callable[..., dict[str, Any]],
    blobs_root: Path | str | None,
    warnings: list[str],
) -> tuple[str, str, float, dict[str, Any], str]:
    asset = _blobs.put_blob(
        conn, data, orig_filename=filename, project_id=pid, unit_id=uid,
        mime_type=mime_type, media_kind="audio", uploaded_by=uploaded_by,
        extracted_meta={"collection_key": "extra_evidence"}, blobs_root=blobs_root,
    )
    aid = asset["id"]
    confidence = 0.80
    try:
        transcribed = str((do_asr(data, filename=filename, language="zh") or {}).get("text") or "").strip()
        if transcribed:
            stored_text = transcribed if not stored_text else f"{stored_text}\n{transcribed}"
            confidence = 0.90
    except Exception as exc:
        warnings.append(f"语音转写不可用，已保留原音频：{exc}")
        confidence = 0.40
    if not stored_text:
        return aid, "voice_note", confidence, {"warnings": warnings}, stored_text
    stored_text = _mask_and_check_pii(stored_text, warnings)
    fpatch, _ = _parse_text_fact_patch(stored_text)
    proposed = {
        "note": {"content": stored_text, "source": "feishu_voice", "audio_asset_id": aid},
        "facts_patch": fpatch,
        "warnings": warnings,
    }
    return aid, "voice_note", confidence, proposed, stored_text


def _decode_plain_text(data: bytes) -> str:
    """按 utf-8-sig → gb18030 → utf-8(replace) 顺序安全解码纯文本附件。"""
    for enc in ("utf-8-sig", "gb18030"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _find_unit_duplicate_by_sha256(
    conn: Any,
    unit_id: str,
    raw_sha: str,
) -> dict[str, Any] | None:
    """在当前服务单元的收件箱条目（pending/applied）内按原始字节 sha256 查重。

    - 若条目关联资产已被解绑（asset_row 不存在或 unit_id 变更），则跳过以允许重新投喂；
    - 不拦截仅通过 deliverables/.../upload 直传而未经收件箱投喂的资产；
    - 兼容图片压缩后的 extracted_meta.orig_sha256 以及纯文本附件（.txt/.md）的 proposed_action.source_sha256。
    """
    if not unit_id or not raw_sha:
        return None
    norm_sha = str(raw_sha).strip().lower()
    inb_rows = _db.fetchall_dict(
        conn,
        """
        SELECT * FROM v7_inbox_items
        WHERE unit_id = %s AND status IN ('pending', 'applied')
        ORDER BY created_at DESC, id DESC
        """,
        (unit_id,),
    )
    for ir in inb_rows:
        pa = _db.json_loads(ir.get("proposed_action"), {})
        if not isinstance(pa, dict):
            pa = {}
        pa_sha = str(pa.get("source_sha256") or "").strip().lower()
        aid = ir.get("asset_id")
        if aid:
            asset_row = _db.fetchone_dict(
                conn,
                "SELECT id, unit_id, orig_filename, sha256, extracted_meta FROM v7_assets WHERE id = %s",
                (aid,),
            )
            if asset_row is None or str(asset_row.get("unit_id") or "") != str(unit_id):
                continue
            meta = _db.json_loads(asset_row.get("extracted_meta"), {})
            if not isinstance(meta, dict):
                meta = {}
            asset_sha = str(asset_row.get("sha256") or "").strip().lower()
            orig_sha = str(meta.get("orig_sha256") or "").strip().lower()
            if norm_sha in (asset_sha, orig_sha, pa_sha):
                return {
                    "asset_id": asset_row["id"],
                    "inbox_item": _hydrate_inbox_row(ir),
                    "orig_filename": str(asset_row.get("orig_filename") or pa.get("orig_filename") or ""),
                }
        elif pa_sha == norm_sha:
            return {
                "asset_id": None,
                "inbox_item": _hydrate_inbox_row(ir),
                "orig_filename": str(pa.get("orig_filename") or ""),
            }
    return None


def _ingest_photo_file(
    conn: Any,
    *,
    data: bytes,
    filename: str,
    pid: str,
    uid: str | None,
    mime_type: str,
    uploaded_by: str,
    wl: tuple[str, ...] | set[str],
    known_items: list[str],
    do_ocr: Callable[[bytes], str],
    blobs_root: Path | str | None,
) -> tuple[str, str, float, dict[str, Any]]:
    raw_sha = sha256_of(data)
    ocr_text = ""
    try:
        ocr_text = str(do_ocr(data) or "").strip()
    except Exception as exc:
        log.debug("OCR 失败 (%s): %s", filename, exc)
    inv_info = _parse_invoice_bytes(data, filename, ocr_text)
    signed_key = _match_signed_key(filename, ocr_text) if inv_info is None else None
    matched_items_raw = f"{filename}\n{ocr_text}"
    ocr_stored = mask_high_risk_pii(ocr_text) if ocr_text else ""
    if inv_info is not None:
        return _store_invoice_asset(
            conn, data=data, filename=filename, pid=pid, uid=uid, mime_type=mime_type,
            media_kind="photo", uploaded_by=uploaded_by, ocr_text=ocr_stored,
            inv_info=inv_info, wl=wl, blobs_root=blobs_root,
        )
    if signed_key:
        asset = _blobs.put_blob(
            conn, data, orig_filename=filename, project_id=pid, unit_id=uid,
            mime_type=mime_type, media_kind="photo", uploaded_by=uploaded_by,
            ocr_text=ocr_stored, extracted_meta={"signed_for": signed_key}, blobs_root=blobs_root,
        )
        return asset["id"], "signed_scan", 0.88, {"bind_signed": {"deliverable_key": signed_key, "asset_id": asset["id"]}}

    save_filename = filename
    save_mime = mime_type
    try:
        compressed, _w, _h = _compress_image(data)
        if compressed is not data:
            save_filename = str(Path(filename).with_suffix(".jpg"))
            save_mime = "image/jpeg"
    except Exception:
        compressed = data
    hay = matched_items_raw
    matched_items = _match_expense_items(hay, known_items)
    is_material = bool(matched_items) or any(kw in hay for kw in _MATERIAL_KEYWORDS)
    ckey = "photos_material" if is_material else "photos_activity"
    photo_meta: dict[str, Any] = {"collection_key": ckey, "matched_items": matched_items}
    if compressed is not data:
        photo_meta["orig_sha256"] = raw_sha
    asset = _blobs.put_blob(
        conn, compressed, orig_filename=save_filename, project_id=pid, unit_id=uid,
        mime_type=save_mime, media_kind="photo", uploaded_by=uploaded_by,
        ocr_text=ocr_stored, extracted_meta=photo_meta,
        blobs_root=blobs_root,
    )
    return asset["id"], ("photo_material" if is_material else "photo_activity"), (0.86 if is_material else 0.82), {
        "collection_key": ckey,
        "matched_items": matched_items,
    }


def _ingest_pdf_file(
    conn: Any,
    *,
    data: bytes,
    filename: str,
    pid: str,
    uid: str | None,
    mime_type: str,
    uploaded_by: str,
    wl: tuple[str, ...] | set[str],
    blobs_root: Path | str | None,
    ocr_fn: Callable[[bytes], str] | None = None,
) -> tuple[str, str, float, dict[str, Any], str]:
    eff_mime = mime_type or "application/pdf"
    page1_ocr = ""
    inv_info = _parse_invoice_bytes(data, filename, "")
    signed_key = _match_signed_key(filename, "")

    # 仅凭文件名未命中时，提取 PDF 首页文本/OCR（兼容无文本层 1-bit 扫描 PDF）
    if inv_info is None and not signed_key:
        try:
            from . import satisfaction as _sat

            raw_ocr = _sat.extract_pdf_page1_ocr(data, filename, ocr_fn=ocr_fn)
            page1_ocr = mask_high_risk_pii(raw_ocr) if raw_ocr else ""
        except Exception as exc:
            log.debug("PDF 首页 OCR 提取跳过 (%s): %s", filename, exc)
            page1_ocr = ""
        if page1_ocr:
            inv_info = _parse_invoice_bytes(data, filename, page1_ocr)
            signed_key = _match_signed_key(filename, page1_ocr)

    ocr_stored = page1_ocr[:2000]
    if inv_info is not None:
        aid, kind, conf, prop = _store_invoice_asset(
            conn, data=data, filename=filename, pid=pid, uid=uid, mime_type=eff_mime,
            media_kind="pdf", uploaded_by=uploaded_by, ocr_text=ocr_stored,
            inv_info=inv_info, wl=wl, blobs_root=blobs_root,
        )
        return aid, kind, conf, prop, ocr_stored
    if signed_key:
        asset = _blobs.put_blob(
            conn, data, orig_filename=filename, project_id=pid, unit_id=uid,
            mime_type=eff_mime, media_kind="pdf", uploaded_by=uploaded_by,
            ocr_text=ocr_stored, extracted_meta={"signed_for": signed_key}, blobs_root=blobs_root,
        )
        return asset["id"], "signed_scan", 0.90, {"bind_signed": {"deliverable_key": signed_key, "asset_id": asset["id"]}}, ocr_stored
    asset = _blobs.put_blob(
        conn, data, orig_filename=filename, project_id=pid, unit_id=uid,
        mime_type=eff_mime, media_kind="pdf", uploaded_by=uploaded_by,
        ocr_text=ocr_stored, extracted_meta={"collection_key": "extra_evidence"}, blobs_root=blobs_root,
    )
    return asset["id"], "doc", 0.75, {"collection_key": "extra_evidence"}, ocr_stored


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
    uid = unit["id"] if unit else None
    unit_kind = str((unit or {}).get("unit_kind") or "activity")
    known_items = _known_material_names(conn, uid)

    do_ocr = ocr_fn or (lambda b: _local_ocr.recognize_image_bytes(b, filename=orig_filename or "image.jpg"))
    do_asr = asr_fn or _asr.transcribe_audio_bytes

    filename = Path(str(orig_filename or "")).name if orig_filename else ""
    ext = Path(filename).suffix.lower() if filename else ""
    media_kind = _blobs.infer_media_kind(filename, mime_type) if (data is not None and filename) else ""

    asset_id: str | None = None
    detected_kind = "text_note"
    confidence = 0.88
    proposed: dict[str, Any] = {}
    stored_text = str(raw_text or "").strip()
    warnings: list[str] = []

    if data is not None and filename:
        raw_sha = sha256_of(data)
        if uid is not None:
            dup = _find_unit_duplicate_by_sha256(conn, uid, raw_sha)
            if dup is not None:
                existing_inb = dup.get("inbox_item")
                return {
                    **(existing_inb or {"id": None, "project_id": pid, "unit_id": uid, "asset_id": dup.get("asset_id"), "status": "duplicate"}),
                    "duplicate": True,
                    "duplicate_of_asset_id": dup.get("asset_id"),
                    "duplicate_of_inbox_id": existing_inb["id"] if existing_inb else None,
                    "duplicate_of_filename": dup.get("orig_filename") or "",
                    "orig_filename": filename,
                    "sha256": raw_sha,
                    "duplicate_reason": "同单元已存在相同字节文件（sha256 重复），已自动拦截",
                }
        if media_kind == "audio":
            asset_id, detected_kind, confidence, proposed, stored_text = _ingest_audio_file(
                conn, data=data, filename=filename, pid=pid, uid=uid, mime_type=mime_type,
                uploaded_by=uploaded_by, stored_text=stored_text, do_asr=do_asr,
                blobs_root=blobs_root, warnings=warnings,
            )
        elif media_kind == "photo":
            asset_id, detected_kind, confidence, proposed = _ingest_photo_file(
                conn, data=data, filename=filename, pid=pid, uid=uid, mime_type=mime_type,
                uploaded_by=uploaded_by, wl=wl, known_items=known_items, do_ocr=do_ocr,
                blobs_root=blobs_root,
            )
        elif media_kind == "pdf":
            asset_id, detected_kind, confidence, proposed, pdf_ocr = _ingest_pdf_file(
                conn, data=data, filename=filename, pid=pid, uid=uid, mime_type=mime_type,
                uploaded_by=uploaded_by, wl=wl, blobs_root=blobs_root, ocr_fn=ocr_fn,
            )
            if pdf_ocr and not stored_text:
                stored_text = pdf_ocr
        elif ext in _OFFICE_EXTS:
            detected_kind = "doc"
            dkey = _match_office_deliverable_key(filename, suite_name, unit_kind)
            confidence = 0.90 if dkey else 0.65
            asset = _blobs.put_blob(
                conn, data, orig_filename=filename, project_id=pid, unit_id=uid,
                mime_type=mime_type, media_kind=media_kind, uploaded_by=uploaded_by,
                extracted_meta={"collection_key": "extra_evidence"} if not dkey else {},
                blobs_root=blobs_root,
            )
            asset_id = asset["id"]
            proposed = (
                {"bind_deliverable": {"deliverable_key": dkey, "asset_id": asset_id, "source": "uploaded"}}
                if dkey else {"collection_key": "extra_evidence"}
            )
        elif ext in (".md", ".txt"):
            # 纯文本附件不作为 Word/Excel 交付物或佐证文件落盘，仅提取正文归类为 text_note 速记
            detected_kind = "text_note"
            confidence = 0.85 if ext == ".txt" else 0.72
            text_body = _decode_plain_text(data).strip()
            combined = "\n".join(x for x in (stored_text, text_body) if x).strip()[:4000]
            stored_text = _mask_and_check_pii(combined, warnings) if combined else ""
            fpatch, _ = _parse_text_fact_patch(stored_text) if stored_text else ({}, [])
            proposed = {
                "note": {"content": stored_text, "source": "web"},
                "facts_patch": fpatch,
                "warnings": warnings,
                "source_sha256": raw_sha,
                "orig_filename": filename,
            }
        else:
            detected_kind, confidence = "doc", 0.60
            asset = _blobs.put_blob(
                conn, data, orig_filename=filename, project_id=pid, unit_id=uid,
                mime_type=mime_type, uploaded_by=uploaded_by,
                extracted_meta={"collection_key": "extra_evidence"}, blobs_root=blobs_root,
            )
            asset_id = asset["id"]
            proposed = {"collection_key": "extra_evidence"}
        if isinstance(proposed, dict):
            proposed.setdefault("source_sha256", raw_sha)
            proposed.setdefault("orig_filename", filename)
    elif stored_text:
        stored_text = _mask_and_check_pii(stored_text, warnings)
        fpatch, _ = _parse_text_fact_patch(stored_text)
        proposed = {"note": {"content": stored_text, "source": "web"}, "facts_patch": fpatch, "warnings": warnings}

    item = _create_inbox_row(
        conn, project_id=pid, unit_id=uid, asset_id=asset_id,
        raw_text=stored_text, detected_kind=detected_kind, confidence=confidence,
        proposed_action=proposed, created_by=uploaded_by,
    )
    if auto_apply and unit is not None and not warnings:
        item = resolve_inbox_item(conn, item["id"], decision="apply", resolved_by=uploaded_by, blobs_root=blobs_root)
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
    blobs_root: Path | str | None = None,
) -> dict[str, Any]:
    """确认采纳或忽略收件箱提议，落库 `notes / facts / expenses / deliverables`。"""
    lock_sql = (
        "SELECT * FROM v7_inbox_items WHERE id = %s"
        if _db.is_sqlite(conn)
        else "SELECT * FROM v7_inbox_items WHERE id = %s FOR UPDATE"
    )
    row = _hydrate_inbox_row(_db.fetchone_dict(conn, lock_sql, (inbox_id,)))
    if row is None:
        raise FileNotFoundError(f"收件箱条目不存在：{inbox_id}")
    if row["status"] != "pending":
        return row

    dec = str(decision or "apply").strip().lower()
    if dec in ("dismiss", "ignore", "cancel"):
        cur_upd = _db.execute(
            conn,
            "UPDATE v7_inbox_items SET status = 'dismissed', resolved_at = %s WHERE id = %s AND status = 'pending'",
            (_now_iso(), inbox_id),
        )
        claimed = getattr(cur_upd, "rowcount", 0)
        try:
            cur_upd.close()
        except Exception:
            pass
        if not claimed:
            return _hydrate_inbox_row(
                _db.fetchone_dict(conn, "SELECT * FROM v7_inbox_items WHERE id = %s", (inbox_id,))
            ) or row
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

    def _safe_float(val: Any, default: float = 0.0) -> float:
        if val is None or val == "":
            return default
        try:
            return float(val)
        except (TypeError, ValueError):
            raise ValueError(f"非法数值：{val}") from None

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
        inv_aid = exp.get("invoice_asset_id") or row.get("asset_id")
        if inv_aid:
            _assert_asset_in_project(str(inv_aid))
        cur_cnt = len(_repo.list_unit_expenses(conn, uid))
        amt = _safe_float(exp.get("amount"), 0.0)
        qty = _safe_float(exp.get("quantity"), 1.0)
        uprice = _safe_float(exp.get("unit_price"), amt) if exp.get("unit_price") is not None else amt
        _repo.add_unit_expense(
            conn,
            uid,
            str(exp["item_name"]).strip(),
            budget_category=str(exp.get("budget_category") or "活动物资费"),
            spec=str(exp.get("spec") or ""),
            quantity=qty,
            unit_price=uprice,
            amount=amt,
            merchant=str(exp.get("merchant") or ""),
            invoice_no=str(exp.get("invoice_no") or ""),
            invoice_date=str(exp.get("invoice_date") or ""),
            invoice_asset_id=inv_aid,
            is_consumable=bool(exp.get("is_consumable")),
            sort_order=cur_cnt,
            commit=False,
        )

    # 4. 写入现场速记
    note_cfg = action.get("note")
    if isinstance(note_cfg, dict) and uid and str(note_cfg.get("content") or "").strip():
        aud_aid = note_cfg.get("audio_asset_id")
        if aud_aid:
            _assert_asset_in_project(str(aud_aid))
        _repo.add_unit_note(
            conn,
            uid,
            str(note_cfg["content"]).strip(),
            source=str(note_cfg.get("source") or "web"),
            author=str(resolved_by or row.get("created_by") or ""),
            audio_asset_id=aud_aid,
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

    cur_done = _db.execute(
        conn,
        "UPDATE v7_inbox_items SET status = 'applied', proposed_action = %s, resolved_at = %s WHERE id = %s AND status = 'pending'",
        (_db.json_dumps(action), _now_iso(), inbox_id),
    )
    applied_ok = getattr(cur_done, "rowcount", 0)
    try:
        cur_done.close()
    except Exception:
        pass
    if not applied_ok:
        conn.rollback()
        return _hydrate_inbox_row(
            _db.fetchone_dict(conn, "SELECT * FROM v7_inbox_items WHERE id = %s", (inbox_id,))
        ) or row
    conn.commit()
    # 若绑定了签到表 / 满意度问卷扫描件，commit 后防御性自动触发人数/分数识别（不影响主绑定）
    if uid and isinstance(bind_sig, dict) and bind_sig.get("deliverable_key") and bind_sig.get("asset_id"):
        sig_key = str(bind_sig["deliverable_key"])
        sig_aid = str(bind_sig["asset_id"])
        if sig_key in ("signin", "satisfaction_raw"):
            try:
                from . import satisfaction as _sat

                if sig_key == "signin":
                    _sat.scan_unit_signin(conn, uid, asset_id=sig_aid, apply_to_facts=True, blobs_root=blobs_root, uploaded_by=resolved_by)
                else:
                    _sat.scan_unit_satisfaction(conn, uid, asset_id=sig_aid, auto_fill=True, blobs_root=blobs_root, uploaded_by=resolved_by)
            except Exception as exc:
                log.warning("收件箱绑定后自动扫描跳过 (%s/%s): %s", uid, sig_key, exc)
    return _hydrate_inbox_row(
        _db.fetchone_dict(conn, "SELECT * FROM v7_inbox_items WHERE id = %s", (inbox_id,))
    ) or row
