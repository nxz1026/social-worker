"""PPT 4 层框架 · 第 1 层：确定性素材采集。

从项目库中按时间范围 + 已开展硬校验双过滤活动，输出结构稳定的素材字典。
全流程纯代码 0 Token；可选从已生成的 brief / summary .docx 资产中静默提取
简报摘录与内嵌图片，任何异常都不阻塞采集。
"""
from __future__ import annotations

import io
import logging
import zipfile
from pathlib import Path
from typing import Any

from engine.v7 import repo as _repo

log = logging.getLogger("social-work.v7.ppt.collector")

_MAX_BRIEF_EXCERPT_CHARS = 600
_MAX_BRIEF_IMAGES = 2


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


def _extract_docx_text(raw: bytes) -> str:
    try:
        from docx import Document

        doc = Document(io.BytesIO(raw))
        parts = [str(p.text or "").strip() for p in doc.paragraphs]
        text = "\n".join(x for x in parts if x)
        return text[:_MAX_BRIEF_EXCERPT_CHARS]
    except Exception as exc:  # noqa: BLE001 - 任何异常静默跳过
        log.debug("解析 docx 简报正文失败，静默跳过：%s", exc)
        return ""


def _extract_docx_images(raw: bytes) -> list[bytes]:
    out: list[bytes] = []
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = sorted(
                n for n in zf.namelist()
                if n.startswith("word/media/") and not n.endswith("/")
            )
            for name in names:
                try:
                    blob = zf.read(name)
                except Exception:  # noqa: BLE001
                    continue
                if blob:
                    out.append(blob)
                if len(out) >= _MAX_BRIEF_IMAGES:
                    break
    except Exception as exc:  # noqa: BLE001 - 任何异常静默跳过
        log.debug("提取 docx 内嵌图片失败，静默跳过：%s", exc)
    return out


def _extract_brief_from_deliverables(
    conn: Any,
    deliverables: list[dict[str, Any]],
    blobs_root: Path | str | None,
) -> tuple[str, list[bytes]]:
    if blobs_root is None or not deliverables:
        return "", []
    from engine.v7 import blob_store as _blobs

    ordered = sorted(
        deliverables,
        key=lambda d: 0 if str(d.get("deliverable_key") or "") == "brief" else 1,
    )
    for d in ordered:
        if d.get("deliverable_key") not in ("brief", "summary"):
            continue
        asset_id = str(d.get("current_asset_id") or "").strip()
        if not asset_id:
            continue
        try:
            asset = _blobs.get_asset(conn, asset_id)
            if not asset:
                continue
            rel = str(asset.get("blob_rel_path") or "").strip()
            if not rel:
                continue
            raw = _blobs.read_blob(rel, blobs_root=blobs_root)
            excerpt = _extract_docx_text(raw)
            images = _extract_docx_images(raw)
            if excerpt or images:
                return excerpt, images
        except Exception as exc:  # noqa: BLE001 - 静默跳过
            log.debug("读取交付物 docx 资产失败 (%s)，静默跳过：%s", asset_id, exc)
            continue
    return "", []


def collect_project_ppt_materials(
    conn: Any,
    project_id: str,
    *,
    unit_ids: list[str] | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    blobs_root: Path | str | None = None,
) -> dict[str, Any]:
    proj = _repo.get_project(conn, project_id)
    if proj is None:
        raise FileNotFoundError(f"项目不存在：{project_id}")

    all_units = _repo.list_units(conn, project_id)
    indicators = _repo.list_indicators(conn, project_id)
    budget_lines = _repo.list_budget_lines(conn, project_id)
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
        photos, _mat_photos = _pack.select_unit_photos_for_doc(
            conn, uid, doc_key="brief", max_activity=4, max_material=0
        )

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

        brief_excerpt, brief_image_blobs = _extract_brief_from_deliverables(
            conn, deliverables, blobs_root
        )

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
            "brief_excerpt": brief_excerpt,
            "brief_image_blobs": brief_image_blobs,
            "brief_images": brief_image_blobs,
        })

    avg_sat = round(sum(sat_scores) / len(sat_scores), 2) if sat_scores else None

    budget_sum = round(sum(float(b.get("planned_amount") or 0.0) for b in budget_lines), 2)
    proj_budget = float(proj.get("total_budget") or 0.0)
    total_budget = round(budget_sum if budget_sum > 0 else proj_budget, 2)
    budget_exec_pct = (
        round(total_expense / total_budget * 100.0, 1) if total_budget > 0 else None
    )

    total_units = len(all_units)
    completion_pct = round(len(included) / total_units * 100.0, 1) if total_units > 0 else 0.0

    evidence_sources: list[str] = [
        f"已开展活动硬校验台账（纳入 {len(included)} 场 / 项目活动共 {total_units} 场）",
        f"现场实到与志愿者签到汇总（服务 {total_actual} 人次 / 志愿者 {total_volunteers} 人次）",
    ]
    if avg_sat is not None:
        evidence_sources.append(f"服务对象满意度测评记录（平均 {avg_sat} 分）")
    if total_expense > 0:
        evidence_sources.append(f"活动决算与报销明细汇总（¥{round(total_expense, 2):.2f}）")
    if indicators:
        evidence_sources.append(f"项目指标表（{len(indicators)} 项）")
    if budget_lines:
        evidence_sources.append(
            f"项目预算行汇总（{len(budget_lines)} 条，合计 ¥{total_budget:.2f}）"
        )

    return {
        "project": proj,
        "date_start": ds,
        "date_end": de,
        "indicators": indicators,
        "budget_lines": budget_lines,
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
            "total_units": total_units,
            "completion_pct": completion_pct,
            "total_budget": total_budget,
            "budget_exec_pct": budget_exec_pct,
            "evidence_sources": evidence_sources,
        },
    }
