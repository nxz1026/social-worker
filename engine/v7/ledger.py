"""v7 项目级预算科目与量化指标活账本。"""
from __future__ import annotations

from datetime import date
from typing import Any

from . import db as _db
from . import repo as _repo


def _parse_iso_date(val: str) -> date | None:
    parts = str(val or "").strip().split("-")
    if len(parts) == 3 and all(p.isdigit() for p in parts):
        try:
            return date(int(parts[0]), int(parts[1]), int(parts[2]))
        except ValueError:
            return None
    return None


def project_ledger(
    conn: Any,
    project_id: str,
    *,
    today: date | None = None,
) -> dict[str, Any]:
    """实时聚合项目预算执行率、量化指标达成率与结项倒计时。"""
    proj = _repo.get_project(conn, project_id)
    if proj is None:
        raise FileNotFoundError(f"项目不存在：{project_id}")
    pid = proj["id"]

    budget_lines = _repo.list_budget_lines(conn, pid)
    indicators = _repo.list_indicators(conn, pid)
    units = _repo.list_units(conn, pid)

    # 批量聚合支出与实到人次（消除逐单元 N+1 查询）
    spent_by_cat: dict[str, float] = {}
    total_spent = 0.0
    units_by_ind: dict[str, list[dict[str, Any]]] = {}
    people_by_ind: dict[str, int] = {}

    for u in units:
        ind_id = str(u.get("indicator_id") or "")
        if ind_id and u.get("unit_kind") != "group_session":
            units_by_ind.setdefault(ind_id, []).append(u)

    if units:
        ppl_rows = _db.fetchall_dict(
            conn,
            """
            SELECT u.indicator_id, SUM(COALESCE(f.actual_count, 0)) AS total_people
            FROM v7_service_units u
            JOIN v7_unit_facts f ON f.unit_id = u.id
            WHERE u.project_id = %s
              AND u.deleted_at IS NULL
              AND u.indicator_id IS NOT NULL
              AND u.indicator_id <> ''
            GROUP BY u.indicator_id
            """,
            (pid,),
        )
        for r in ppl_rows:
            people_by_ind[str(r["indicator_id"])] = int(r.get("total_people") or 0)

        exp_rows = _db.fetchall_dict(
            conn,
            """
            SELECT e.budget_category, SUM(COALESCE(e.amount, 0)) AS total_amount
            FROM v7_unit_expenses e
            JOIN v7_service_units u ON u.id = e.unit_id
            WHERE u.project_id = %s
              AND u.deleted_at IS NULL
            GROUP BY e.budget_category
            """,
            (pid,),
        )
        for r in exp_rows:
            cat = str(r.get("budget_category") or "活动物资费").strip()
            amt = round(float(r.get("total_amount") or 0.0), 2)
            spent_by_cat[cat] = round(spent_by_cat.get(cat, 0.0) + amt, 2)
            total_spent += amt

    # 合并项目级非活动支出（薪酬/管理费/税费/督导费/办公费等）
    try:
        pexp_rows = _db.fetchall_dict(
            conn,
            """
            SELECT budget_category, SUM(COALESCE(amount, 0)) AS total_amount
            FROM v7_project_expenses
            WHERE project_id = %s
            GROUP BY budget_category
            """,
            (pid,),
        )
        for r in pexp_rows:
            cat = str(r.get("budget_category") or "管理费").strip() or "管理费"
            amt = round(float(r.get("total_amount") or 0.0), 2)
            spent_by_cat[cat] = round(spent_by_cat.get(cat, 0.0) + amt, 2)
            total_spent += amt
    except Exception:
        pass

    total_spent = round(total_spent, 2)

    budget_summary: list[dict[str, Any]] = []
    seen_cats: set[str] = set()
    for line in budget_lines:
        cat = str(line.get("category") or "").strip()
        seen_cats.add(cat)
        planned = round(float(line.get("planned_amount") or 0.0), 2)
        spent = round(spent_by_cat.get(cat, 0.0), 2)
        remaining = round(planned - spent, 2)
        rate = round(spent / planned * 100, 1) if planned > 0 else 0.0
        budget_summary.append(
            {
                "id": line["id"],
                "category": cat,
                "planned_amount": planned,
                "spent_amount": spent,
                "remaining_amount": remaining,
                "execution_rate": rate,
                "over_budget": spent > planned and planned > 0,
            }
        )
    # 若有未在科目表登记但已发生的支出科目，也如实列示
    for cat, spent in sorted(spent_by_cat.items()):
        if cat not in seen_cats:
            budget_summary.append(
                {
                    "id": "",
                    "category": cat,
                    "planned_amount": 0.0,
                    "spent_amount": round(spent, 2),
                    "remaining_amount": round(-spent, 2),
                    "execution_rate": 0.0,
                    "over_budget": True,
                }
            )

    total_planned = round(float(proj.get("total_budget") or 0.0), 2)
    if total_planned <= 0 and budget_lines:
        total_planned = round(sum(float(b.get("planned_amount") or 0.0) for b in budget_lines), 2)

    indicator_summary: list[dict[str, Any]] = []
    for ind in indicators:
        iid = ind["id"]
        target_u = int(ind.get("target_units") or 0)
        done_units = units_by_ind.get(iid, [])
        approved_cnt = sum(1 for u in done_units if u.get("workflow_stage") == "approved")
        target_p = int(ind.get("target_people") or 0)
        actual_p = int(people_by_ind.get(iid, 0))
        indicator_summary.append(
            {
                "id": iid,
                "name": ind.get("name") or "",
                "unit_kind": ind.get("unit_kind") or "activity",
                "target_units": target_u,
                "created_units": len(done_units),
                "approved_units": approved_cnt,
                "unit_rate": round(len(done_units) / target_u * 100, 1) if target_u > 0 else 0.0,
                "target_people": target_p,
                "actual_people": actual_p,
                "people_rate": round(actual_p / target_p * 100, 1) if target_p > 0 else 0.0,
            }
        )

    cur_day = today or date.today()
    end_day = _parse_iso_date(str(proj.get("period_end") or ""))
    days_left = (end_day - cur_day).days if end_day else None
    warnings: list[str] = []
    if days_left is not None and 0 <= days_left <= 30:
        warnings.append(f"距离项目结项仅剩 {days_left} 天")
    elif days_left is not None and days_left < 0:
        warnings.append(f"项目已超结项日期 {abs(days_left)} 天")
    if total_planned > 0 and total_spent > total_planned:
        warnings.append(f"总支出 {total_spent:.2f} 元已超项目总预算 {total_planned:.2f} 元")
    for b in budget_summary:
        if not b.get("over_budget"):
            continue
        if float(b.get("planned_amount") or 0.0) > 0:
            warnings.append(
                f"科目「{b['category']}」已支出 {b['spent_amount']:.2f} 元，超出科目预算 {b['planned_amount']:.2f} 元"
            )
        else:
            warnings.append(
                f"科目「{b['category']}」已发生支出 {b['spent_amount']:.2f} 元，但尚未登记科目预算"
            )

    return {
        "project_id": pid,
        "total_budget": total_planned,
        "total_spent": total_spent,
        "total_remaining": round(total_planned - total_spent, 2),
        "budget_execution_rate": round(total_spent / total_planned * 100, 1) if total_planned > 0 else 0.0,
        "budget_lines": budget_summary,
        "indicators": indicator_summary,
        "days_until_end": days_left,
        "warnings": warnings,
    }
