"""人员通讯录查询、查重与统计汇总。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from .common import (
    CATEGORIES,
    MAX_PAGE,
    STATUSES,
    Actor,
    PeopleError,
    _SELECT,
    _cur,
    _like,
    _scope_sql,
    digits,
    normalize_category,
    serialize,
)

def list_people(conn, actor: Actor, *, q: str = "", category: str = "", tag: str = "",
                status: str = "active", project: str = "", building: str = "",
                overdue_days: int = 0, follow_due: bool = False, mine: bool = False,
                sort: str = "name", limit: int = 50, offset: int = 0,
                today: date | None = None) -> dict:
    today = today or date.today()
    where, params = [], []
    scope, sp = _scope_sql(actor)
    where.append(scope)
    params += sp

    if status == "inactive":          # 搬离 / 离职 / 已故 / 归档（不含合并）
        where.append("p.status NOT IN ('active', 'merged')")
    elif status and status != "all":
        if status not in STATUSES:
            raise PeopleError(400, "VALIDATION", f"未知状态：{status}")
        where.append("p.status = %s")
        params.append(status)
    elif status == "all":
        where.append("p.status <> 'merged'")
    if category:
        where.append("p.category = %s")
        params.append(normalize_category(category))
    if tag:
        where.append("%s = ANY(p.tags)")
        params.append(tag.strip())
    if building:
        where.append("p.address_building ILIKE %s")
        params.append(_like(building.strip()))
    if project:
        where.append("EXISTS (SELECT 1 FROM person_projects x WHERE x.person_id = p.id AND x.project = %s)")
        params.append(project)
    if mine:
        where.append("p.follow_owner_id = %s")
        params.append(actor.user_id)
    if follow_due:
        if not actor.sees_contact:
            raise PeopleError(403, "FORBIDDEN", "无权查看跟进信息")
        where.append("p.next_follow_at IS NOT NULL AND p.next_follow_at <= %s")
        params.append(today)
    if overdue_days and overdue_days > 0:
        if not actor.sees_contact:
            raise PeopleError(403, "FORBIDDEN", "无权查看跟进信息")
        where.append("p.status = 'active' AND p.category = 'resident' AND "
                     "(p.last_contact_at IS NULL OR p.last_contact_at < %s)")
        params.append(today - timedelta(days=overdue_days))

    q = (q or "").strip()
    if q:
        ors, qp = [], []
        like = _like(q)
        for col in ("p.name", "p.address_building", "p.org", "p.position"):
            ors.append(f"{col} ILIKE %s")
            qp.append(like)
        ors.append("p.name_initials LIKE %s")
        qp.append(_like(q.lower()))
        ors.append("EXISTS (SELECT 1 FROM unnest(p.tags) t WHERE t ILIKE %s)")
        qp.append(like)
        d = digits(q)
        if d and d == q.replace(" ", ""):
            if len(d) == 4:
                ors.append("p.phone_tail4 = %s")
                qp.append(d)
            if actor.sees_contact and len(d) >= 3:
                ors.append("p.phone LIKE %s")
                qp.append(f"%{d}%")
        where.append("(" + " OR ".join(ors) + ")")
        params += qp

    order = {
        "name": "p.name, p.id",
        "recent": "p.last_contact_at DESC NULLS LAST, p.id",
        "stale": "p.last_contact_at ASC NULLS FIRST, p.id",
        "follow": "p.next_follow_at ASC NULLS LAST, p.id",
        "new": "p.created_at DESC, p.id DESC",
    }.get(sort, "p.name, p.id")
    limit = max(1, min(int(limit or 50), MAX_PAGE))
    offset = max(0, int(offset or 0))
    where_sql = " AND ".join(where)
    with _cur(conn) as cur:
        cur.execute(f"SELECT count(*) AS n FROM people p WHERE {where_sql}", params)
        total = cur.fetchone()["n"]
        cur.execute(f"{_SELECT} WHERE {where_sql} ORDER BY {order} LIMIT %s OFFSET %s",
                    params + [limit, offset])
        rows = cur.fetchall()
        ids = [r["id"] for r in rows]
        pmap: dict[int, list[str]] = {i: [] for i in ids}
        if ids:
            cur.execute("SELECT person_id, project FROM person_projects "
                        "WHERE person_id = ANY(%s) ORDER BY project", (ids,))
            for r in cur.fetchall():
                pmap[r["person_id"]].append(r["project"])
    return {"total": total, "limit": limit, "offset": offset,
            "items": [serialize(r, actor, pmap[r["id"]]) for r in rows]}


def stats(conn, actor: Actor, *, overdue_days: int = 30, today: date | None = None) -> dict:
    today = today or date.today()
    scope, sp = _scope_sql(actor)
    cats = list(CATEGORIES)
    cols = ["COUNT(*) FILTER (WHERE p.status = 'active') AS active_total"]
    params: list[Any] = []
    for i, c in enumerate(cats):
        cols.append(f"COUNT(*) FILTER (WHERE p.status = 'active' AND p.category = %s) AS cat_{i}")
        params.append(c)
    cols.append("COUNT(*) FILTER (WHERE p.status <> 'active' AND p.status <> 'merged') "
                "AS archived_total")
    cols.append("COUNT(*) FILTER (WHERE p.status = 'active' AND p.created_at >= %s) "
                "AS new_this_week")
    params.append(datetime.combine(today - timedelta(days=7), datetime.min.time()))
    if actor.sees_contact:
        cols.append("COUNT(*) FILTER (WHERE p.status = 'active' "
                    "AND p.next_follow_at IS NOT NULL AND p.next_follow_at <= %s) AS follow_due")
        params.append(today)
        cols.append("COUNT(*) FILTER (WHERE p.status = 'active' AND p.category = 'resident' "
                    "AND (p.last_contact_at IS NULL OR p.last_contact_at < %s)) AS overdue")
        params.append(today - timedelta(days=overdue_days))
    with _cur(conn) as cur:
        cur.execute(f"SELECT {', '.join(cols)} FROM people p WHERE {scope}", params + sp)
        r = cur.fetchone()
    by_cat = {c: r[f"cat_{i}"] for i, c in enumerate(cats)}
    out: dict[str, Any] = {"active_total": r["active_total"], "by_category": by_cat,
                           "overdue_days": overdue_days,
                           "archived_total": r["archived_total"],
                           "new_this_week": r["new_this_week"]}
    if actor.sees_contact:
        out["follow_due"] = r["follow_due"]
        out["overdue"] = r["overdue"]
    return out


def find_duplicates(conn, actor: Actor, *, name: str, phone: str = "", building: str = "",
                    exclude_id: int | None = None) -> list[dict]:
    """同名且（电话相同 或 楼栋相同 或 两者都没填）视为疑似重复；只在可见范围内找。"""
    scope, sp = _scope_sql(actor)
    where = ["p.name = %s", "p.status <> 'merged'", scope]
    params: list[Any] = [name] + sp
    if exclude_id:
        where.append("p.id <> %s")
        params.append(exclude_id)
    phone, building = digits(phone), (building or "").strip()
    cond = []
    if phone:
        cond.append("p.phone = %s")
        params.append(phone)
    if building:
        cond.append("p.address_building = %s")
        params.append(building)
    if not phone and not building:
        cond.append("TRUE")
    where.append("(" + " OR ".join(cond) + ")")
    with _cur(conn) as cur:
        cur.execute(f"{_SELECT} WHERE {' AND '.join(where)} ORDER BY p.id LIMIT 10", params)
        return [serialize(r, actor) for r in cur.fetchall()]


def due_summary(conn, *, overdue_days: int = 30, today: date | None = None) -> dict:
    """不做权限裁剪的全局汇总，只含计数，供告警使用；不含任何个人信息。"""
    today = today or date.today()
    with _cur(conn) as cur:
        cur.execute("SELECT count(*) AS n FROM people WHERE status='active' AND "
                    "next_follow_at IS NOT NULL AND next_follow_at <= %s", (today,))
        due = cur.fetchone()["n"]
        cur.execute("SELECT count(*) AS n FROM people WHERE status='active' AND category='resident' "
                    "AND (last_contact_at IS NULL OR last_contact_at < %s)",
                    (today - timedelta(days=overdue_days),))
        overdue = cur.fetchone()["n"]
    return {"follow_due": due, "overdue": overdue, "overdue_days": overdue_days}
