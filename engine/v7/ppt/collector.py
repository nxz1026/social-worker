"""PPT 4 层框架 · 第 1 层：确定性素材采集。

从项目库中按时间范围 + 已开展硬校验双过滤活动，输出结构稳定的素材字典。
"""
from __future__ import annotations

from typing import Any

from engine.v7 import repo as _repo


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
