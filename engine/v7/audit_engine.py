"""v7 红黄灯迎检与报账体检引擎。

严格遵循一线真实作业时序（先办活动写简报交差，月底票齐才做决算报销）：
- 🔴 红灯（硬错误，阻断 `can_submit_review`）：三表金额/大写不平、跨活动重票、跨活动重图/相似图、合同周期越界。
- 🟡 黄灯（软提醒，绝不阻断 `can_submit_review`，支持按指纹忽略）：
  后置报销物资未在简报正文或配图中检出（跳过耗材白名单）、跨表人数不一致、日期先后软逻辑、文档快照过期。
"""
from __future__ import annotations

import hashlib
import re
from datetime import date, datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any

from engine import calc as _calc
from engine import suites
from . import blob_store as _blobs
from . import db as _db
from . import repo as _repo

_EPS = 0.01
_BRIEF_COUNT_RE = re.compile(r"(?:实到|实际到场|实际参与|共有|吸引|覆盖|参与人数[：:\s]*)\s*(\d{1,4})\s*(?:位|名|人)")
_UPPER_RE = re.compile(r"[零壹贰叁肆伍陆柒捌玖拾佰仟万亿元角分整]{2,}")
_ISO_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_CN_DATE_RE = re.compile(r"(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日")
_SNAPSHOT_KEYS = ("occurred_date", "location", "actual_count", "expected_count", "questionnaire_count", "settled_amount")

_MATERIAL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "牛奶": ("纯牛奶", "盒装奶", "酸奶", "饮品"),
    "水果": ("果盘", "苹果", "橘子", "香蕉", "果蔬"),
    "横幅": ("条幅", "宣传横幅", "主题横幅"),
    "剪纸": ("剪纸材料", "剪纸工具", "窗花"),
    "香囊": ("香囊材料", "艾草香囊"),
    "马甲": ("红马甲", "志愿者马甲", "背心"),
    "礼品": ("奖品", "慰问品", "小礼品", "纪念品"),
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _fp(*parts: Any) -> str:
    raw = "|".join(str(p or "") for p in parts)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _parse_date(val: str) -> date | None:
    s = str(val or "").strip()
    m = _ISO_DATE_RE.search(s)
    if m:
        try:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    mc = _CN_DATE_RE.search(s)
    if mc:
        try:
            return date(int(mc.group(1)), int(mc.group(2)), int(mc.group(3)))
        except ValueError:
            return None
    return None


def _docx_bytes_text(data: bytes) -> str:
    if not data:
        return ""
    try:
        from docx import Document

        doc = Document(BytesIO(data))
        parts = [p.text for p in doc.paragraphs]
        for tbl in doc.tables:
            for row in tbl.rows:
                for cell in row.cells:
                    parts.append(cell.text)
        return "\n".join(parts)
    except Exception:
        return ""


def _xlsx_reimburse_totals(data: bytes) -> tuple[float | None, str | None]:
    """从报销单 .xlsx 字节读取「合计金额」数值与「人民币大写」文本。"""
    if not data:
        return None, None
    try:
        import openpyxl

        wb = openpyxl.load_workbook(BytesIO(data), data_only=True)
    except Exception:
        return None, None

    total: float | None = None
    upper: str | None = None
    try:
        for ws in wb.worksheets:
            for row in ws.iter_rows():
                for idx, cell in enumerate(row):
                    val = str(cell.value or "")
                    if total is None and "合计金额" in val:
                        for other in row[idx + 1 :]:
                            if isinstance(other.value, (int, float)) and not isinstance(other.value, bool):
                                total = float(other.value)
                                break
                    if upper is None and "大写" in val:
                        for other in row[idx + 1 :]:
                            m = _UPPER_RE.search(str(other.value or ""))
                            if m:
                                upper = m.group(0)
                                break
    finally:
        wb.close()
    return total, upper


def _norm_upper(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).replace("整", "")


def _settlement_docx_total(data: bytes) -> float | None:
    text = _docx_bytes_text(data)
    if not text:
        return None
    found = re.findall(r"(?:合计|决算金额)[^0-9]*([\d,]+(?:\.\d+)?)", text)
    for raw in reversed(found):
        try:
            return float(raw.replace(",", ""))
        except ValueError:
            continue
    return None


def _item_mentioned(item_name: str, hay_text: str, tagged_items: set[str]) -> bool:
    """检查报销品名是否在简报全文/图注或已选配图标签中体现（支持词根与同义词）。"""
    clean = re.sub(r"[（）()\[\]【】\s]+", "", str(item_name or "")).strip().lower()
    if not clean:
        return True
    hay = str(hay_text or "").lower()
    if clean in hay:
        return True
    for tag in tagged_items:
        tl = str(tag or "").strip().lower()
        if not tl:
            continue
        if clean in tl or tl in clean:
            return True
    # 同义词组命中
    for root_kw, syns in _MATERIAL_SYNONYMS.items():
        group = (root_kw, *syns)
        if any(g in clean for g in group):
            if any(g in hay for g in group) or any(any(g in t.lower() for g in group) for t in tagged_items):
                return True
    # 去常见前缀后取 >=2 字核心词（如「伊利纯牛奶」->「纯牛奶」「牛奶」）
    for sub_len in (3, 2):
        if len(clean) >= sub_len:
            tail = clean[-sub_len:]
            if tail in hay:
                return True
    return False


def _load_dismissals(conn: Any, unit_id: str) -> dict[str, dict[str, Any]]:
    rows = _db.fetchall_dict(
        conn, "SELECT * FROM v7_audit_dismissals WHERE unit_id = %s", (unit_id,)
    )
    return {str(r["rule_code"]): r for r in rows}


def dismiss_audit_warning(
    conn: Any,
    unit_id: str,
    rule_code: str,
    *,
    fingerprint: str = "",
    reason: str = "已核实无误",
    dismissed_by: str = "",
) -> dict[str, Any]:
    """忽略某条黄灯提醒并记录指纹；后续关联数据变更导致指纹变化时自动重新提醒。"""
    now = _now_iso()
    existing = _db.fetchone_dict(
        conn,
        "SELECT * FROM v7_audit_dismissals WHERE unit_id = %s AND rule_code = %s",
        (unit_id, rule_code),
    )
    if existing:
        _db.execute(
            conn,
            """
            UPDATE v7_audit_dismissals
            SET fingerprint = %s, reason = %s, dismissed_by = %s, dismissed_at = %s
            WHERE unit_id = %s AND rule_code = %s
            """,
            (str(fingerprint or ""), str(reason or "已核实无误"), str(dismissed_by or ""), now, unit_id, rule_code),
        )
    else:
        _db.execute(
            conn,
            """
            INSERT INTO v7_audit_dismissals (unit_id, rule_code, fingerprint, reason, dismissed_by, dismissed_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (unit_id, rule_code, str(fingerprint or ""), str(reason or "已核实无误"), str(dismissed_by or ""), now),
        )
    conn.commit()
    return {
        "unit_id": unit_id,
        "rule_code": rule_code,
        "fingerprint": str(fingerprint or ""),
        "reason": str(reason or "已核实无误"),
        "dismissed_by": str(dismissed_by or ""),
        "dismissed_at": now,
    }


def clear_audit_dismissal(conn: Any, unit_id: str, rule_code: str) -> None:
    _db.execute(
        conn,
        "DELETE FROM v7_audit_dismissals WHERE unit_id = %s AND rule_code = %s",
        (unit_id, rule_code),
    )
    conn.commit()


def run_unit_audit(
    conn: Any,
    unit_id: str,
    *,
    blobs_root: Path | str | None = None,
    include_docx_scan: bool = True,
    preloaded_photos: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行单场服务单元全量红黄灯迎检与报账体检（驾驶舱可设 `include_docx_scan=False` + `preloaded_photos` 消除 O(N^2) 与重 IO）。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    pid = unit["project_id"]
    proj = _repo.get_project(conn, pid) or {}
    suite_name = str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME)
    consumable_wl = suites.suite_consumable_whitelist(suite_name)

    facts = _repo.ensure_unit_facts(conn, unit_id)
    expenses = _repo.list_unit_expenses(conn, unit_id)
    deliverables = _repo.list_deliverables(conn, pid, unit_id=unit_id)
    dlv_map = {str(d["deliverable_key"]): d for d in deliverables}
    participants = _repo.list_participants(conn, unit_id)
    dismissals = _load_dismissals(conn, unit_id)

    red_lights: list[dict[str, Any]] = []
    amber_raw: list[dict[str, Any]] = []

    def _read_dlv_bytes(key: str) -> bytes:
        if not include_docx_scan:
            return b""
        d = dlv_map.get(key)
        if not d or not d.get("current_asset_id"):
            return b""
        asset = _blobs.get_asset(conn, d["current_asset_id"])
        if not asset:
            return b""
        try:
            return _blobs.read_blob(asset["blob_rel_path"], blobs_root=blobs_root)
        except Exception:
            return b""

    # ------------------------------------------------------------------
    # 🔴 红灯 1：三表金额不平 / 报销单人民币大写不符
    # ------------------------------------------------------------------
    inv_total = round(sum(float(e.get("amount") or 0.0) for e in expenses), 2) if expenses else None
    settlement_bytes = _read_dlv_bytes("settlement")
    decision_total = _settlement_docx_total(settlement_bytes) if settlement_bytes else None
    if decision_total is None and facts.get("settled_amount") is not None:
        decision_total = round(float(facts["settled_amount"]), 2)
    reimb_bytes = _read_dlv_bytes("reimbursement")
    reimb_total, reimb_upper = _xlsx_reimburse_totals(reimb_bytes) if reimb_bytes else (None, None)

    fin_issues: list[str] = []
    if decision_total is not None and inv_total is not None and abs(decision_total - inv_total) > _EPS:
        fin_issues.append(f"决算金额 {decision_total:.2f} 元与发票明细合计 {inv_total:.2f} 元不一致")
    if reimb_total is not None and inv_total is not None and abs(reimb_total - inv_total) > _EPS:
        fin_issues.append(f"报销单合计 {reimb_total:.2f} 元与发票明细合计 {inv_total:.2f} 元不一致")
    if decision_total is not None and reimb_total is not None and abs(decision_total - reimb_total) > _EPS:
        fin_issues.append(f"决算金额 {decision_total:.2f} 元与报销单合计 {reimb_total:.2f} 元不一致")
    if reimb_total is not None and reimb_upper:
        try:
            expected_upper = _calc.rmb_upper(reimb_total)
            if _norm_upper(reimb_upper) != _norm_upper(expected_upper):
                fin_issues.append(f"报销单大写「{reimb_upper}」与合计 {reimb_total:.2f} 元应写「{expected_upper}」不符")
        except Exception:
            pass
    if fin_issues:
        red_lights.append(
            {
                "rule_code": "FINANCE_THREE_TABLE_MISMATCH",
                "level": "red",
                "title": "财务三表金额或大写不一致",
                "detail": "；".join(fin_issues),
                "actions": ["open_finance"],
            }
        )

    # ------------------------------------------------------------------
    # 🔴 红灯 2：跨活动重复发票号
    # ------------------------------------------------------------------
    inv_nos: set[str] = {str(e.get("invoice_no") or "").strip() for e in expenses if str(e.get("invoice_no") or "").strip()}
    unit_assets = _db.fetchall_dict(conn, "SELECT * FROM v7_assets WHERE unit_id = %s", (unit_id,))
    for a in unit_assets:
        ino = str(a.get("invoice_no") or "").strip()
        if ino:
            inv_nos.add(ino)
    for ino in sorted(inv_nos):
        dup_assets = _blobs.find_duplicate_invoices(conn, ino, exclude_unit_id=unit_id)
        dup_exps = _db.fetchall_dict(
            conn,
            "SELECT DISTINCT unit_id FROM v7_unit_expenses WHERE invoice_no = %s AND unit_id <> %s",
            (ino, unit_id),
        )
        other_uids = sorted({str(d.get("unit_id") or "") for d in dup_assets if d.get("unit_id")} | {str(e["unit_id"]) for e in dup_exps})
        if other_uids:
            red_lights.append(
                {
                    "rule_code": f"DUPLICATE_INVOICE_NO:{ino}",
                    "level": "red",
                    "title": "检测到跨活动重复发票号",
                    "detail": f"票号 {ino} 已出现在其他服务单元：{', '.join(other_uids[:3])}",
                    "related_unit_ids": other_uids,
                    "actions": ["remove_duplicate"],
                }
            )

    # ------------------------------------------------------------------
    # 🔴 红灯 3：跨活动重复或高度相似照片（sha256 / dHash 汉明距离 <= 4）
    # 表单/签字扫描件版式天然雷同，仅比对 sha256 原图字节，不做感知哈希 dHash。
    # ------------------------------------------------------------------
    photo_index = preloaded_photos if preloaded_photos is not None else _blobs.load_photo_index(conn)
    non_form_photo_index = [
        p for p in photo_index
        if not _blobs.is_form_or_document_image(str(p.get("orig_filename") or ""), p.get("extracted_meta"))
    ]
    seen_dup_pairs: set[str] = set()
    for a in unit_assets:
        if a.get("media_kind") != "photo":
            continue
        meta = _db.json_loads(a.get("extracted_meta"), {})
        if meta.get("collection_key") == "invoices" or meta.get("signed_for"):
            continue
        is_form = _blobs.is_form_or_document_image(str(a.get("orig_filename") or ""), meta)
        dups = _blobs.find_duplicate_photos(
            conn,
            str(a.get("phash") or ""),
            sha256=str(a.get("sha256") or ""),
            exclude_unit_id=unit_id,
            max_hamming=4,
            exact_only=is_form,
            preloaded_photos=photo_index if is_form else non_form_photo_index,
        )
        if dups:
            other = dups[0]
            pair_key = f"{a['id']}:{other.get('unit_id') or ''}"
            if pair_key in seen_dup_pairs:
                continue
            seen_dup_pairs.add(pair_key)
            red_lights.append(
                {
                    "rule_code": f"DUPLICATE_PHOTO_CROSS_UNIT:{a['id']}",
                    "level": "red",
                    "title": "检测到跨活动重复/相似照片",
                    "detail": f"照片「{a['orig_filename']}」与其他活动的「{other.get('orig_filename')}」高度相似（{other.get('match_type')} 距离={other.get('distance')}）",
                    "asset_id": a["id"],
                    "related_unit_ids": [other.get("unit_id")] if other.get("unit_id") else [],
                    "actions": ["remove_photo"],
                }
            )

    # ------------------------------------------------------------------
    # 🔴 红灯 4：活动日期超出项目合同周期
    # ------------------------------------------------------------------
    occ_date = _parse_date(str(facts.get("occurred_date") or ""))
    p_start = _parse_date(str(proj.get("period_start") or ""))
    p_end = _parse_date(str(proj.get("period_end") or ""))
    if occ_date and ((p_start and occ_date < p_start) or (p_end and occ_date > p_end)):
        red_lights.append(
            {
                "rule_code": "DATE_OUT_OF_CONTRACT",
                "level": "red",
                "title": "活动日期超出项目合同周期",
                "detail": f"活动日期 {occ_date.isoformat()} 不在合同期 {proj.get('period_start') or '—'} 至 {proj.get('period_end') or '—'} 内",
                "actions": ["edit_facts"],
            }
        )

    # ------------------------------------------------------------------
    # 🟡 黄灯 1：后置报销物资未在简报正文或配图中体现（耗材白名单免检，只报黄绝不报红！）
    # ------------------------------------------------------------------
    brief_dlv = dlv_map.get("brief")
    brief_bytes = _read_dlv_bytes("brief") if brief_dlv else b""
    brief_text = _docx_bytes_text(brief_bytes) if brief_bytes else ""
    if brief_dlv and expenses:
        slots = _repo.list_photo_slots(conn, unit_id, doc_key="brief")
        tagged_items: set[str] = set()
        for slt in slots:
            tagged_items.add(str(slt.get("caption") or ""))
            for mi in (slt.get("matched_items") or []):
                if str(mi).strip():
                    tagged_items.add(str(mi).strip())
        for a in unit_assets:
            meta = _db.json_loads(a.get("extracted_meta"), {})
            for mi in (meta.get("matched_items") or []):
                if str(mi).strip():
                    tagged_items.add(str(mi).strip())

        for exp in expenses:
            name = str(exp.get("item_name") or "").strip()
            if not name or exp.get("is_consumable"):
                continue
            if any(w in name for w in consumable_wl):
                continue
            if not _item_mentioned(name, brief_text, tagged_items):
                amt = float(exp.get("amount") or 0.0)
                fp = _fp("EXPENSE_MISSING_IN_BRIEF", name, f"{amt:.2f}", brief_dlv.get("current_asset_id"))
                amber_raw.append(
                    {
                        "rule_code": f"EXPENSE_MISSING_IN_BRIEF:{name}",
                        "level": "amber",
                        "title": f"报销项「{name}」未在简报文字或配图中检出",
                        "detail": f"该支出金额 {amt:.2f} 元（非免检耗材）。因通常先写简报后做决算，此处仅作软提醒，不阻断提交。",
                        "item_name": name,
                        "amount": amt,
                        "fingerprint": fp,
                        "actions": ["dismiss", "match_photos", "open_wps"],
                    }
                )

    # ------------------------------------------------------------------
    # 🟡 黄灯 2：跨表人数不一致
    # ------------------------------------------------------------------
    actual_cnt = facts.get("actual_count")
    quest_cnt = facts.get("questionnaire_count")
    signed_cnt = sum(1 for p in participants if p.get("attended")) if participants else None
    brief_counts = [int(m) for m in _BRIEF_COUNT_RE.findall(brief_text)] if brief_text else []

    hc_issues: list[str] = []
    if actual_cnt is not None and quest_cnt is not None and quest_cnt > actual_cnt:
        hc_issues.append(f"满意度问卷 {quest_cnt} 份大于实到人数 {actual_cnt} 人")
    if actual_cnt is not None and signed_cnt is not None and signed_cnt != actual_cnt:
        hc_issues.append(f"已签到人员记录 {signed_cnt} 人与事实卡实到 {actual_cnt} 人不一致")
    if actual_cnt is not None and brief_counts and actual_cnt not in brief_counts:
        hc_issues.append(f"简报正文提及人数 {sorted(set(brief_counts))} 与事实卡实到 {actual_cnt} 人不一致")
    if hc_issues:
        fp = _fp("HEADCOUNT_MISMATCH", actual_cnt, quest_cnt, signed_cnt, sorted(set(brief_counts)))
        amber_raw.append(
            {
                "rule_code": "HEADCOUNT_MISMATCH",
                "level": "amber",
                "title": "跨表人数口径不一致",
                "detail": "；".join(hc_issues),
                "fingerprint": fp,
                "actions": ["dismiss", "edit_facts"],
            }
        )

    # ------------------------------------------------------------------
    # 🟡 黄灯 3：日期先后软逻辑（开票日期早于项目起始日或晚于活动 >30 天；计划书晚于通知）
    # ------------------------------------------------------------------
    date_warns: list[str] = []
    if occ_date:
        for exp in expenses:
            id_date = _parse_date(str(exp.get("invoice_date") or ""))
            if not id_date:
                continue
            if p_start and id_date < p_start:
                date_warns.append(f"发票「{exp['item_name']}」开票日期 {id_date.isoformat()} 早于项目开始日")
            elif (id_date - occ_date).days > 30:
                date_warns.append(f"发票「{exp['item_name']}」开票日期 {id_date.isoformat()} 晚于活动日超过 30 天")
    plan_bytes = _read_dlv_bytes("plan")
    notice_bytes = _read_dlv_bytes("notice")
    if plan_bytes and notice_bytes:
        plan_d = _parse_date(_docx_bytes_text(plan_bytes))
        notice_d = _parse_date(_docx_bytes_text(notice_bytes))
        if plan_d and notice_d and plan_d > notice_d:
            date_warns.append(f"计划书日期 {plan_d.isoformat()} 晚于活动通知日期 {notice_d.isoformat()}")
    if date_warns:
        amber_raw.append(
            {
                "rule_code": "DATE_SEQUENCE_WARN",
                "level": "amber",
                "title": "文档或开票日期先后需确认",
                "detail": "；".join(date_warns),
                "fingerprint": _fp("DATE_SEQUENCE_WARN", *date_warns),
                "actions": ["dismiss", "edit_facts"],
            }
        )

    # ------------------------------------------------------------------
    # 🟡 黄灯 4：交付物快照过期（facts_rev 已更新且核心快照变化）
    # ------------------------------------------------------------------
    cur_rev = int(facts.get("facts_rev") or 1)
    for dkey, dlv in dlv_map.items():
        base_rev = dlv.get("based_on_facts_rev")
        if base_rev is None or int(base_rev) >= cur_rev:
            continue
        snap = dlv.get("facts_snapshot") if isinstance(dlv.get("facts_snapshot"), dict) else {}
        if not snap:
            continue
        changed_snap: list[str] = []
        for sk in _SNAPSHOT_KEYS:
            old_v = snap.get(sk)
            new_v = facts.get(sk)
            if sk in ("occurred_date", "location"):
                old_v = str(old_v or "")
                new_v = str(new_v or "")
            if old_v != new_v:
                changed_snap.append(f"{sk}:{old_v}→{new_v}")
        if changed_snap:
            fp = _fp("DELIVERABLE_OUT_OF_SYNC", dkey, cur_rev, dlv.get("current_asset_id"), *changed_snap)
            amber_raw.append(
                {
                    "rule_code": f"DELIVERABLE_OUT_OF_SYNC:{dkey}",
                    "level": "amber",
                    "title": f"交付物「{dkey}」基于旧版事实生成",
                    "detail": f"事实卡已更新至 v{cur_rev}（文档基于 v{base_rev}）：{', '.join(changed_snap)}",
                    "deliverable_key": dkey,
                    "fingerprint": fp,
                    "actions": ["dismiss", "regenerate", "open_wps"],
                }
            )

    # 过滤已忽略且指纹未变的黄灯
    amber_lights: list[dict[str, Any]] = []
    dismissed: list[dict[str, Any]] = []
    for item in amber_raw:
        rec = dismissals.get(item["rule_code"])
        if rec and str(rec.get("fingerprint") or "") == str(item.get("fingerprint") or ""):
            d_copy = dict(item)
            d_copy["dismissed_reason"] = rec.get("reason") or ""
            d_copy["dismissed_by"] = rec.get("dismissed_by") or ""
            d_copy["dismissed_at"] = rec.get("dismissed_at") or ""
            dismissed.append(d_copy)
        else:
            amber_lights.append(item)

    return {
        "unit_id": unit_id,
        "red_lights": red_lights,
        "amber_lights": amber_lights,
        "dismissed": dismissed,
        "can_submit_review": len(red_lights) == 0,
        "summary": {
            "red_count": len(red_lights),
            "amber_count": len(amber_lights),
            "dismissed_count": len(dismissed),
        },
    }
