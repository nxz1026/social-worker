"""v7 单元 15 项归档清单「活动目录.docx」生成引擎。

设计要点：
- 与机构标准 15 项归档清单（1-14 项业务交付物 + 第 15 项「其他」）一一对应；
- `build_catalog_context` 严格只读（绝不调用写库函数），确保 GET 下载对 viewer / 只读 Key 零副作用；
- 优先使用套系内经结构校验通过的 15 项 `活动目录.docx` 模板（保留机构页眉 Logo 与方正字体排版），
  若模板缺失、行数不足 15 项或含硬编码旧数据（如昱辰 12 行目录），自动降级为内置程序化 A4 公文版式生成；
- `generate_unit_catalog` 遵循 `source='wps_edited'` 精修保护锁，未经 `force=True` 禁止静默覆盖人工定稿。
"""
from __future__ import annotations

import logging
import os
import re
import tempfile
from datetime import date
from io import BytesIO
from pathlib import Path
from typing import Any, Callable

from engine import fill as _fill
from engine import suites
from . import blob_store as _blobs
from . import db as _db
from . import repo as _repo

log = logging.getLogger("socialwork.v7.catalog")

CATALOG_FILENAME = "活动目录.docx"
CATALOG_DELIVERABLE_KEY = "catalog"

# 与机构标准「活动目录.docx」模板及 activity_deliverables(seq: 1..14) 一一对应的 15 项归档清单
CATALOG_ITEMS: tuple[dict[str, Any], ...] = (
    {"seq": 1, "name": "活动计划", "key": "plan", "default_remark": ""},
    {"seq": 2, "name": "活动通知", "key": "notice", "default_remark": ""},
    {"seq": 3, "name": "签到表", "key": "signin", "default_remark": ""},
    {"seq": 4, "name": "满意度测评汇总表", "key": "satisfaction_summary", "default_remark": ""},
    {"seq": 5, "name": "总结报告", "key": "summary", "default_remark": ""},
    {"seq": 6, "name": "简报", "key": "brief", "default_remark": ""},
    {"seq": 7, "name": "决算表", "key": "settlement", "default_remark": ""},
    {"seq": 8, "name": "监督记录表", "key": "supervision", "default_remark": ""},
    {"seq": 9, "name": "报销单", "key": "reimbursement", "default_remark": ""},
    {"seq": 10, "name": "物资照片", "key": "photos_material", "default_remark": "电子档案"},
    {"seq": 11, "name": "活动照片", "key": "photos_activity", "default_remark": "电子档案"},
    {"seq": 12, "name": "发票照片", "key": "invoices", "default_remark": "电子档案"},
    {"seq": 13, "name": "其他佐证", "key": "extra_evidence", "default_remark": "电子档案"},
    {"seq": 14, "name": "满意度测评表", "key": "satisfaction_raw", "default_remark": ""},
    {"seq": 15, "name": "其他", "key": None, "default_remark": ""},
)

_COLLECTION_KEYS = {"photos_material", "photos_activity", "invoices", "extra_evidence"}
_ISO_DATE_RE = re.compile(r"^(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})$")


class CatalogWpsLockError(ValueError):
    """尝试重新生成处于 wps_edited 人工精修锁状态的活动目录但未显式传 force=True。"""

    def __init__(self, message: str, *, current_asset_id: str | None, current_sha256: str) -> None:
        super().__init__(message)
        self.current_asset_id = current_asset_id
        self.current_sha256 = current_sha256


def _cn_date_text(raw_date: str) -> str:
    raw = str(raw_date or "").strip()
    if not raw:
        return ""
    m = _ISO_DATE_RE.match(raw)
    if m:
        return f"{int(m.group(1))}年{int(m.group(2))}月{int(m.group(3))}日"
    return raw


def _snapshot_of(facts: dict[str, Any]) -> dict[str, Any]:
    return {
        "occurred_date": str(facts.get("occurred_date") or ""),
        "location": str(facts.get("location") or ""),
        "actual_count": facts.get("actual_count"),
        "expected_count": facts.get("expected_count"),
        "questionnaire_count": facts.get("questionnaire_count"),
        "settled_amount": facts.get("settled_amount"),
    }


def _collect_unit_collection_counts(
    conn: Any,
    unit_id: str,
    deliverables: list[dict[str, Any]],
) -> dict[str, int]:
    """只读统计集合型目录（10-物资/11-活动照片/12-发票/13-其他佐证）的有效资产数。

    规则与 `engine.v7.exporter.build_unit_export_plan` 保持一致。
    """
    used_asset_ids: set[str] = set()
    excluded_asset_ids: set[str] = set()
    for d in deliverables:
        if d.get("current_asset_id"):
            used_asset_ids.add(str(d["current_asset_id"]))
        if d.get("signed_asset_id"):
            used_asset_ids.add(str(d["signed_asset_id"]))
        for hid in (d.get("history_asset_ids") or []):
            if hid:
                excluded_asset_ids.add(str(hid))

    inbox_rows = _db.fetchall_dict(
        conn,
        "SELECT asset_id FROM v7_inbox_items WHERE unit_id = %s AND asset_id IS NOT NULL AND status IN ('pending', 'dismissed')",
        (unit_id,),
    )
    for ir in inbox_rows:
        if ir.get("asset_id"):
            excluded_asset_ids.add(str(ir["asset_id"]))

    assets = _db.fetchall_dict(
        conn,
        "SELECT id, media_kind, invoice_no, extracted_meta FROM v7_assets WHERE unit_id = %s",
        (unit_id,),
    )
    counts: dict[str, int] = {k: 0 for k in _COLLECTION_KEYS}
    for asset in assets:
        aid = str(asset.get("id") or "")
        if not aid or aid in used_asset_ids or aid in excluded_asset_ids:
            continue
        meta = _db.json_loads(asset.get("extracted_meta"), {})
        if meta.get("deliverable_key") or meta.get("signed_for"):
            continue
        ckey = str(meta.get("collection_key") or "").strip()
        if not ckey:
            if str(asset.get("invoice_no") or "").strip():
                ckey = "invoices"
            elif asset.get("media_kind") == "photo":
                ckey = "photos_activity"
            else:
                ckey = "extra_evidence"
        if ckey in counts:
            counts[ckey] += 1
    return counts


def build_catalog_context(
    conn: Any,
    unit_id: str,
    *,
    title: str | None = None,
    project_code: str | None = None,
    worker_names: str | None = None,
    leader_name: str | None = None,
    archiver: str | None = None,
    archive_date: str | None = None,
    fallback_archiver: str = "",
) -> dict[str, Any]:
    """严格只读构建 15 项活动目录上下文（不写库，可供 GET 下载与测试安全复用）。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    proj = _repo.get_project(conn, unit["project_id"]) or {}
    facts = _repo.get_unit_facts(conn, unit_id) or {}
    deliverables = _repo.list_deliverables(conn, unit["project_id"], unit_id=unit_id)
    dlv_by_key = {str(d["deliverable_key"]): d for d in deliverables}
    coll_counts = _collect_unit_collection_counts(conn, unit_id, deliverables)
    na_set = {str(x).strip() for x in (unit.get("na_deliverables") or []) if str(x).strip()}

    resolved_title = str(title).strip() if title is not None and str(title).strip() else str(unit.get("title") or "")
    resolved_project_name = str(proj.get("name") or proj.get("slug") or "").strip()
    resolved_code = (
        str(project_code).strip()
        if project_code is not None and str(project_code).strip()
        else str(unit.get("code") or proj.get("code_prefix") or "").strip()
    )
    resolved_workers = (
        str(worker_names).strip()
        if worker_names is not None and str(worker_names).strip()
        else str(facts.get("worker_names") or proj.get("worker_names") or "").strip()
    )
    resolved_leader = (
        str(leader_name).strip()
        if leader_name is not None and str(leader_name).strip()
        else str(facts.get("leader_name") or proj.get("leader_name") or "").strip()
    )
    if archiver is not None and str(archiver).strip():
        resolved_archiver = str(archiver).strip()
    else:
        resolved_archiver = resolved_workers or resolved_leader or str(fallback_archiver or "").strip()

    if archive_date is not None and str(archive_date).strip():
        raw_date = str(archive_date).strip()
    else:
        raw_date = str(facts.get("occurred_date") or "").strip() or date.today().isoformat()
    date_cn = _cn_date_text(raw_date)

    items: list[dict[str, Any]] = []
    archived_count = 0
    for spec in CATALOG_ITEMS:
        key = spec["key"]
        default_remark = str(spec["default_remark"] or "")
        is_na = bool(key and key in na_set)
        if key is None:
            archived = False
        elif key in _COLLECTION_KEYS:
            archived = coll_counts.get(key, 0) > 0
        else:
            dlv = dlv_by_key.get(key)
            archived = bool(dlv and (dlv.get("current_asset_id") or dlv.get("signed_asset_id")))
        if archived:
            archived_count += 1
        if is_na:
            remark = f"{default_remark}（不适用）" if default_remark else "不适用"
        else:
            remark = default_remark
        items.append(
            {
                "seq": int(spec["seq"]),
                "name": str(spec["name"]),
                "key": key,
                "archiver": resolved_archiver,
                "remark": remark,
                "default_remark": default_remark,
                "archived": archived,
                "na": is_na,
            }
        )

    return {
        "unit_id": unit_id,
        "project_id": unit["project_id"],
        "suite_id": str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME),
        "title": resolved_title,
        "project_name": resolved_project_name,
        "project_code": resolved_code,
        "worker_names": resolved_workers,
        "leader_name": resolved_leader,
        "archiver": resolved_archiver,
        "archive_date": date_cn,
        "archive_date_raw": raw_date,
        "item_count": len(items),
        "archived_count": archived_count,
        "items": items,
    }


def _resolve_catalog_template(
    suite_name: str,
    template_resolver: Callable[[str, str], Path] | None = None,
) -> Path | None:
    profile = suites.suite_unit_profile(suite_name, unit_kind="activity")
    spec = next((s for s in (profile.get("deliverables") or []) if s.get("key") == CATALOG_DELIVERABLE_KEY), None)
    tpl_filename = str((spec or {}).get("template") or CATALOG_FILENAME).strip() or CATALOG_FILENAME
    if template_resolver is not None:
        p = template_resolver(suite_name, tpl_filename)
        return Path(p) if p and Path(p).is_file() else None
    try:
        cand = suites.find_template(Path(tpl_filename).stem, suite=suite_name)
    except Exception:
        return None
    if cand and cand.is_file() and _is_valid_15_item_catalog_template(cand):
        return cand
    return None


def _is_valid_15_item_catalog_template(tpl_path: Path) -> bool:
    """校验套系目录模板确为标准 15 项 4 列含占位符版本，避免误用 12 行硬编码旧模板。"""
    try:
        from docx import Document

        doc = Document(str(tpl_path))
        has_table = any(len(t.rows) >= 16 and len(t.columns) >= 4 for t in doc.tables)
        if not has_table:
            return False
        chunks = [p.text for p in doc.paragraphs]
        for t in doc.tables:
            for row in t.rows:
                for cell in row.cells:
                    chunks.append(cell.text)
        for sec in doc.sections:
            chunks.extend(p.text for p in sec.header.paragraphs)
        full_text = "\n".join(chunks)
        return "{{活动名称}}" in full_text or "{{归档人}}" in full_text
    except Exception as exc:
        log.debug("校验活动目录模板失败 (%s): %s", tpl_path, exc)
        return False


def _set_cell_text_keep_style(cell: Any, text: str) -> None:
    if not cell.paragraphs:
        cell.text = text
        return
    p = cell.paragraphs[0]
    if p.runs:
        p.runs[0].text = text
        for extra in p.runs[1:]:
            extra._element.getparent().remove(extra._element)
    else:
        p.add_run(text)


def _apply_na_remarks_to_docx(docx_bytes: bytes, items: list[dict[str, Any]]) -> bytes:
    """对基于模板渲染的 15 项表格，补写标记为不适用的备注。"""
    na_items = [it for it in items if it.get("na")]
    if not na_items:
        return docx_bytes
    from docx import Document

    doc = Document(BytesIO(docx_bytes))
    target_tbl = next((t for t in doc.tables if len(t.rows) >= 16 and len(t.columns) >= 4), None)
    if target_tbl is None:
        return docx_bytes
    for it in na_items:
        row_idx = int(it["seq"])
        if 1 <= row_idx < len(target_tbl.rows):
            _set_cell_text_keep_style(target_tbl.rows[row_idx].cells[3], str(it["remark"] or ""))
    out = BytesIO()
    doc.save(out)
    return out.getvalue()


def _set_run_font(run: Any, *, size_pt: float, font_name: str = "仿宋_GB2312", bold: bool = False) -> None:
    from docx.oxml.ns import qn
    from docx.shared import Pt

    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.bold = bold
    rpr = run._element.get_or_add_rPr()
    rfonts = rpr.get_or_add_rFonts()
    rfonts.set(qn("w:ascii"), font_name)
    rfonts.set(qn("w:hAnsi"), font_name)
    rfonts.set(qn("w:eastAsia"), font_name)


def _build_catalog_docx_fallback(ctx: dict[str, Any]) -> bytes:
    """内置程序化 A4 公文版式生成 15 项活动目录.docx（不依赖外部模板库）。"""
    from docx import Document
    from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Cm

    doc = Document()
    section = doc.sections[0]
    section.page_width = Cm(21.0)
    section.page_height = Cm(29.7)
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(2.2)
    section.right_margin = Cm(2.2)

    if ctx.get("project_name"):
        hp = section.header.paragraphs[0]
        hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        hr = hp.add_run(str(ctx["project_name"]))
        _set_run_font(hr, size_pt=10.5)

    raw_title = str(ctx.get("title") or "活动").strip()
    title_line = raw_title if raw_title.endswith("管理") else f"{raw_title}管理"
    p_title = doc.add_paragraph()
    p_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_title.paragraph_format.space_before = Cm(0.2)
    p_title.paragraph_format.space_after = Cm(0.1)
    _set_run_font(p_title.add_run(title_line), size_pt=18, font_name="方正小标宋简体", bold=True)

    p_sub = doc.add_paragraph()
    p_sub.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p_sub.paragraph_format.space_before = Cm(0)
    p_sub.paragraph_format.space_after = Cm(0.4)
    _set_run_font(p_sub.add_run("归档目录"), size_pt=18, font_name="方正小标宋简体", bold=True)

    p_code = doc.add_paragraph()
    p_code.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    p_code.paragraph_format.space_after = Cm(0.25)
    _set_run_font(p_code.add_run(f"项目编号：{ctx.get('project_code') or ''}"), size_pt=12)

    table = doc.add_table(rows=1 + len(ctx["items"]), cols=4)
    table.style = "Table Grid"
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False
    col_widths = (Cm(1.8), Cm(6.2), Cm(3.2), Cm(3.8))
    headers = ("序号", "文档内容", "归档人", "备注")

    def _fill_cell(cell: Any, text: str, width: Any, align: Any, *, bold: bool = False, size_pt: float = 12) -> None:
        cell.width = width
        cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        p = cell.paragraphs[0]
        p.alignment = align
        p.paragraph_format.space_before = Cm(0.12)
        p.paragraph_format.space_after = Cm(0.12)
        _set_run_font(p.add_run(text), size_pt=size_pt, bold=bold)

    for ci, h in enumerate(headers):
        _fill_cell(table.rows[0].cells[ci], h, col_widths[ci], WD_ALIGN_PARAGRAPH.CENTER, bold=True)

    for ri, item in enumerate(ctx["items"], start=1):
        row = table.rows[ri]
        _fill_cell(row.cells[0], str(item["seq"]), col_widths[0], WD_ALIGN_PARAGRAPH.CENTER)
        _fill_cell(row.cells[1], str(item["name"]), col_widths[1], WD_ALIGN_PARAGRAPH.LEFT)
        _fill_cell(row.cells[2], str(item["archiver"] or ""), col_widths[2], WD_ALIGN_PARAGRAPH.CENTER)
        _fill_cell(row.cells[3], str(item["remark"] or ""), col_widths[3], WD_ALIGN_PARAGRAPH.CENTER)

    p_sig = doc.add_paragraph()
    p_sig.paragraph_format.space_before = Cm(0.6)
    p_sig.paragraph_format.space_after = Cm(0.3)
    sig_text = f"项目社工：{ctx.get('worker_names') or ''}                        项目负责人：{ctx.get('leader_name') or ''}"
    _set_run_font(p_sig.add_run(sig_text), size_pt=14)

    p_date = doc.add_paragraph()
    p_date.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    _set_run_font(p_date.add_run(str(ctx.get("archive_date") or "")), size_pt=14)

    buf = BytesIO()
    doc.save(buf)
    return buf.getvalue()


def _fill_data_for_template(ctx: dict[str, Any]) -> dict[str, Any]:
    return {
        "项目名称": ctx["project_name"],
        "活动名称": ctx["title"],
        "项目编号": ctx["project_code"],
        "活动编号": ctx["project_code"],
        "项目社工": ctx["worker_names"],
        "执行社工": ctx["worker_names"],
        "项目负责人": ctx["leader_name"],
        "归档人": ctx["archiver"],
        "年月日": ctx["archive_date"],
        "填表日期": ctx["archive_date"],
        "归档日期": ctx["archive_date"],
    }


def render_unit_catalog_docx(
    conn: Any,
    unit_id: str,
    *,
    title: str | None = None,
    project_code: str | None = None,
    worker_names: str | None = None,
    leader_name: str | None = None,
    archiver: str | None = None,
    archive_date: str | None = None,
    fallback_archiver: str = "",
    template_resolver: Callable[[str, str], Path] | None = None,
) -> tuple[bytes, dict[str, Any]]:
    """渲染指定服务单元的 15 项归档清单 `活动目录.docx` 字节与结构化元数据（严格只读）。"""
    ctx = build_catalog_context(
        conn,
        unit_id,
        title=title,
        project_code=project_code,
        worker_names=worker_names,
        leader_name=leader_name,
        archiver=archiver,
        archive_date=archive_date,
        fallback_archiver=fallback_archiver,
    )
    tpl_path = _resolve_catalog_template(ctx["suite_id"], template_resolver=template_resolver)
    if tpl_path is not None and tpl_path.is_file():
        fd, tmp_name = tempfile.mkstemp(prefix="sw-v7-catalog-", suffix=".docx")
        os.close(fd)
        out_path = Path(tmp_name)
        try:
            _fill.render(tpl_path, out_path, _fill_data_for_template(ctx))
            raw = _apply_na_remarks_to_docx(out_path.read_bytes(), ctx["items"])
            return raw, ctx
        except Exception as exc:
            log.warning("使用活动目录模板渲染失败 (%s)，回退程序化生成: %s", tpl_path, exc)
        finally:
            out_path.unlink(missing_ok=True)
    return _build_catalog_docx_fallback(ctx), ctx


def generate_unit_catalog(
    conn: Any,
    unit_id: str,
    *,
    title: str | None = None,
    project_code: str | None = None,
    worker_names: str | None = None,
    leader_name: str | None = None,
    archiver: str | None = None,
    archive_date: str | None = None,
    force: bool = False,
    save_as_deliverable: bool = True,
    template_resolver: Callable[[str, str], Path] | None = None,
    blobs_root: Path | str | None = None,
    uploaded_by: str = "",
    fallback_archiver: str = "",
) -> dict[str, Any]:
    """生成 15 项 `活动目录.docx` 并可选落库为单元 `catalog` 交付物（尊重 WPS 精修保护锁）。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    pid = unit["project_id"]

    if save_as_deliverable:
        existing = _repo.get_deliverable(conn, pid, CATALOG_DELIVERABLE_KEY, unit_id=unit_id)
        if existing and existing.get("source") == "wps_edited" and not force:
            cur_aid = existing.get("current_asset_id")
            cur_asset = _blobs.get_asset(conn, cur_aid) if cur_aid else None
            raise CatalogWpsLockError(
                "当前活动目录为 WPS 人工精修稿，为防误覆盖请显式传 force: true",
                current_asset_id=cur_aid,
                current_sha256=str((cur_asset or {}).get("sha256") or ""),
            )

    raw_bytes, ctx = render_unit_catalog_docx(
        conn,
        unit_id,
        title=title,
        project_code=project_code,
        worker_names=worker_names,
        leader_name=leader_name,
        archiver=archiver,
        archive_date=archive_date,
        fallback_archiver=fallback_archiver,
        template_resolver=template_resolver,
    )

    asset: dict[str, Any] | None = None
    dlv: dict[str, Any] | None = None
    if save_as_deliverable:
        facts = _repo.ensure_unit_facts(conn, unit_id)
        asset, dlv = _blobs.store_generated_deliverable(
            conn,
            raw_bytes,
            project_id=pid,
            unit_id=unit_id,
            deliverable_key=CATALOG_DELIVERABLE_KEY,
            filename=CATALOG_FILENAME,
            media_kind="docx",
            uploaded_by=uploaded_by,
            extracted_meta={
                "deliverable_key": CATALOG_DELIVERABLE_KEY,
                "item_count": ctx["item_count"],
                "archived_count": ctx["archived_count"],
            },
            based_on_facts_rev=int(facts.get("facts_rev") or 1),
            facts_snapshot=_snapshot_of(facts),
            blobs_root=blobs_root,
        )

    return {
        "unit_id": unit_id,
        "filename": CATALOG_FILENAME,
        "bytes": raw_bytes,
        "asset": asset,
        "deliverable": dlv,
        "meta": ctx,
    }
