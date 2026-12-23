"""人员通讯录引擎：查询、脱敏、重复检测、合并、导入导出。

不依赖 FastAPI。权限由调用方通过 ``Actor`` 传入：

- ``Actor.read_projects``  该用户能读的项目名集合（API 层按 user_projects 算好）
- ``Actor.write_projects`` 该用户能写（access=write）的项目名集合
- 没有项目归属的人 = 公共库：所有登录用户可读，editor 以上可写

字段分级：
  L1 姓名/类别/楼栋/单位岗位/标签/状态/最后联系   所有角色可见
  L2 电话/详细住址/特征备注/第二电话/跟进信息/互动记录  仅 editor 以上；电话默认脱敏
  L3 ``sensitive`` 预留槽位  当前版本任何接口都不读写
"""
from __future__ import annotations

import csv
import io
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Iterable

from psycopg.rows import dict_row

CATEGORIES = ("resident", "staff", "volunteer", "partner")
STATUSES = ("active", "moved", "left", "deceased", "archived", "merged")
# 手动可设的状态（merged 只能由合并产生）
SETTABLE_STATUSES = ("active", "moved", "left", "deceased", "archived")
ACTIVITY_ROLES = ("participant", "organizer")

CATEGORY_LABELS = {
    "resident": "居民", "staff": "工作人员",
    "volunteer": "志愿者", "partner": "合作单位",
}
STATUS_LABELS = {
    "active": "在册", "moved": "已搬离", "left": "已离职",
    "deceased": "已故", "archived": "已归档", "merged": "已合并",
}
_CATEGORY_ALIASES = {
    **{v: k for k, v in CATEGORY_LABELS.items()},
    **{k: k for k in CATEGORIES},
    "工作者": "staff", "职工": "staff", "社工": "staff", "干部": "staff",
    "单位": "partner", "机构": "partner", "社区居民": "resident",
}

MAX_NAME = 50
MAX_TEXT = 500
MAX_NOTE = 2000
MAX_TAGS = 20
MAX_TAG_LEN = 20
MAX_IMPORT_ROWS = 2000
MAX_PAGE = 200

EDIT_FIELDS = (
    "name", "category", "phone", "phone2", "address_building", "address_detail",
    "org", "position", "traits", "tags", "next_follow_at", "last_contact_at",
    "follow_owner_id",
)


class PeopleError(Exception):
    """业务错误；API 层转成 HTTP 状态码。"""

    def __init__(self, status: int, code: str, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.extra = extra or {}


@dataclass
class Actor:
    user_id: int
    role: str                       # admin / editor / viewer
    read_projects: set[str] = field(default_factory=set)
    write_projects: set[str] = field(default_factory=set)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def can_edit_role(self) -> bool:
        """具备"写"的角色资格（还要叠加项目范围）。"""
        return self.role in ("admin", "editor")

    @property
    def sees_contact(self) -> bool:
        """能看 L2 字段。"""
        return self.role in ("admin", "editor")


# ---------------------------------------------------------------- 基础工具
@contextmanager
def _tx(conn):
    try:
        yield
        conn.commit()
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise


def _cur(conn):
    return conn.cursor(row_factory=dict_row)


def digits(value: Any) -> str:
    return re.sub(r"\D", "", str(value or ""))


def mask_phone(phone: str) -> str:
    d = digits(phone)
    if not d:
        return ""
    if len(d) >= 8:
        return f"{d[:3]}****{d[-4:]}"
    return "*" * max(len(d) - 2, 1) + d[-2:]


def initials(name: str) -> str:
    """姓名拼音首字母（装了 pypinyin 才有；没有就返回空，不影响按汉字搜索）。"""
    try:
        from pypinyin import Style, lazy_pinyin  # type: ignore
    except Exception:
        return ""
    try:
        return "".join(lazy_pinyin(str(name or ""), style=Style.FIRST_LETTER)).lower()
    except Exception:
        return ""


def _like(value: str) -> str:
    esc = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{esc}%"


def _clean_text(value: Any, limit: int = MAX_TEXT) -> str:
    return str(value or "").strip()[:limit]


def _clean_tags(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = re.split(r"[,，、;；\s]+", value)
    if not isinstance(value, (list, tuple)):
        raise PeopleError(400, "VALIDATION", "tags 必须是数组或逗号分隔字符串")
    out: list[str] = []
    for t in value:
        s = str(t or "").strip()[:MAX_TAG_LEN]
        if s and s not in out:
            out.append(s)
    return out[:MAX_TAGS]


def _clean_date(value: Any, field_name: str) -> date | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip()[:10])
    except ValueError:
        raise PeopleError(400, "VALIDATION", f"{field_name} 日期格式应为 YYYY-MM-DD") from None


def normalize_category(value: Any) -> str:
    raw = str(value or "").strip()
    if not raw:
        return "resident"
    cat = _CATEGORY_ALIASES.get(raw) or _CATEGORY_ALIASES.get(raw.lower())
    if not cat:
        raise PeopleError(400, "VALIDATION", f"未知类别：{raw}（可选：居民/工作人员/志愿者/合作单位）")
    return cat


# ---------------------------------------------------------------- 权限判断
def _scope_sql(actor: Actor, alias: str = "p") -> tuple[str, list]:
    if actor.is_admin:
        return "TRUE", []
    sql = (
        f"(NOT EXISTS (SELECT 1 FROM person_projects pp WHERE pp.person_id = {alias}.id)"
        f" OR EXISTS (SELECT 1 FROM person_projects pp WHERE pp.person_id = {alias}.id"
        f" AND pp.project = ANY(%s)))"
    )
    return sql, [sorted(actor.read_projects)]


def _person_projects(conn, person_id: int) -> list[str]:
    with _cur(conn) as cur:
        cur.execute("SELECT project FROM person_projects WHERE person_id=%s ORDER BY project",
                    (person_id,))
        return [r["project"] for r in cur.fetchall()]


def can_read_projects(actor: Actor, projects: Iterable[str]) -> bool:
    projects = list(projects)
    if actor.is_admin or not projects:
        return True
    return any(p in actor.read_projects for p in projects)


def can_write_projects(actor: Actor, projects: Iterable[str]) -> bool:
    projects = list(projects)
    if not actor.can_edit_role:
        return False
    if actor.is_admin or not projects:
        return True
    return any(p in actor.write_projects for p in projects)


def distinct_projects(conn) -> list[str]:
    with _cur(conn) as cur:
        cur.execute("SELECT DISTINCT project FROM person_projects ORDER BY project")
        return [r["project"] for r in cur.fetchall()]


# ---------------------------------------------------------------- 序列化
def _iso(v):
    return v.isoformat() if isinstance(v, (date, datetime)) else v


def serialize(row: dict, actor: Actor, projects: list[str] | None = None) -> dict:
    """按角色输出：L2 字段对 viewer 不可见；电话永远只给脱敏值。"""
    out = {
        "id": row["id"],
        "name": row["name"],
        "category": row["category"],
        "category_label": CATEGORY_LABELS.get(row["category"], row["category"]),
        "status": row["status"],
        "status_label": STATUS_LABELS.get(row["status"], row["status"]),
        "address_building": row["address_building"],
        "org": row["org"],
        "position": row["position"],
        "tags": list(row["tags"] or []),
        "last_contact_at": _iso(row["last_contact_at"]),
        "phone_masked": mask_phone(row["phone"]),
        "has_phone": bool(row["phone"]),
        "merged_into": row.get("merged_into"),
        "created_at": _iso(row["created_at"]),
        "updated_at": _iso(row["updated_at"]),
    }
    if projects is not None:
        out["projects"] = projects
    if actor.sees_contact:
        out.update({
            "phone2_masked": mask_phone(row["phone2"]),
            "address_detail": row["address_detail"],
            "traits": row["traits"],
            "next_follow_at": _iso(row["next_follow_at"]),
            "follow_owner_id": row["follow_owner_id"],
            "follow_owner_name": row.get("follow_owner_name"),
            "status_reason": row["status_reason"],
            "status_changed_at": _iso(row["status_changed_at"]),
        })
    return out


_SELECT = (
    "SELECT p.*, COALESCE(NULLIF(u.real_name, ''), u.username) AS follow_owner_name "
    "FROM people p LEFT JOIN users u ON u.id = p.follow_owner_id"
)


def _load(conn, person_id: int) -> dict | None:
    with _cur(conn) as cur:
        cur.execute(f"{_SELECT} WHERE p.id = %s", (person_id,))
        return cur.fetchone()


def get_person_row(conn, actor: Actor, person_id: int) -> tuple[dict, list[str]]:
    """读权限校验后返回 (行, 项目列表)；无权限与不存在一律 404，不泄露存在性。"""
    row = _load(conn, person_id)
    if not row:
        raise PeopleError(404, "NOT_FOUND", "没有这个人")
    projects = _person_projects(conn, person_id)
    if not can_read_projects(actor, projects):
        raise PeopleError(404, "NOT_FOUND", "没有这个人")
    return row, projects


def _require_write(actor: Actor, projects: list[str]) -> None:
    if not actor.can_edit_role:
        raise PeopleError(403, "FORBIDDEN", "当前账号只有查看权限")
    if not can_write_projects(actor, projects):
        raise PeopleError(403, "READONLY", "该人员所属项目对你是只读的")


# ---------------------------------------------------------------- 查询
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


def person_detail(conn, actor: Actor, person_id: int) -> dict:
    row, projects = get_person_row(conn, actor, person_id)
    out = serialize(row, actor, projects)
    out["activities"] = list_person_activities(conn, actor, person_id)
    out["notes"] = list_notes(conn, actor, person_id) if actor.sees_contact else []
    out["can_write"] = can_write_projects(actor, projects)
    return out


def stats(conn, actor: Actor, *, overdue_days: int = 30, today: date | None = None) -> dict:
    today = today or date.today()
    scope, sp = _scope_sql(actor)
    with _cur(conn) as cur:
        cur.execute(f"SELECT category, count(*) AS n FROM people p "
                    f"WHERE p.status = 'active' AND {scope} GROUP BY category", sp)
        by_cat = {c: 0 for c in CATEGORIES}
        for r in cur.fetchall():
            by_cat[r["category"]] = r["n"]
        out: dict[str, Any] = {"active_total": sum(by_cat.values()), "by_category": by_cat,
                               "overdue_days": overdue_days}
        cur.execute(f"SELECT count(*) AS n FROM people p WHERE p.status <> 'active' "
                    f"AND p.status <> 'merged' AND {scope}", sp)
        out["archived_total"] = cur.fetchone()["n"]
        cur.execute(f"SELECT count(*) AS n FROM people p WHERE p.status='active' "
                    f"AND p.created_at >= %s AND {scope}",
                    [datetime.combine(today - timedelta(days=7), datetime.min.time())] + sp)
        out["new_this_week"] = cur.fetchone()["n"]
        if actor.sees_contact:
            cur.execute(f"SELECT count(*) AS n FROM people p WHERE p.status='active' "
                        f"AND p.next_follow_at IS NOT NULL AND p.next_follow_at <= %s AND {scope}",
                        [today] + sp)
            out["follow_due"] = cur.fetchone()["n"]
            cur.execute(f"SELECT count(*) AS n FROM people p WHERE p.status='active' "
                        f"AND p.category='resident' AND (p.last_contact_at IS NULL "
                        f"OR p.last_contact_at < %s) AND {scope}",
                        [today - timedelta(days=overdue_days)] + sp)
            out["overdue"] = cur.fetchone()["n"]
    return out


# ---------------------------------------------------------------- 新增 / 修改
def _normalize_projects(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    out: list[str] = []
    for p in value:
        s = str(p or "").strip()
        if s and s not in out:
            out.append(s)
    return out


def _build_fields(data: dict, *, partial: bool) -> dict:
    out: dict[str, Any] = {}

    def has(k):
        return (k in data) if partial else True

    if has("name"):
        name = _clean_text(data.get("name"), MAX_NAME)
        if not name:
            raise PeopleError(400, "VALIDATION", "姓名必填")
        out["name"] = name
        out["name_initials"] = initials(name)
    if has("category"):
        out["category"] = normalize_category(data.get("category"))
    for k in ("phone", "phone2"):
        if has(k):
            d = digits(data.get(k))
            if d and not 5 <= len(d) <= 20:
                raise PeopleError(400, "VALIDATION", "电话号码位数不对")
            out[k] = d
            if k == "phone":
                out["phone_tail4"] = d[-4:] if d else ""
    for k in ("address_building", "address_detail", "org", "position", "traits"):
        if has(k):
            out[k] = _clean_text(data.get(k), 200 if k != "traits" else MAX_TEXT)
    if has("tags"):
        out["tags"] = _clean_tags(data.get("tags"))
    for k in ("next_follow_at", "last_contact_at"):
        if has(k):
            out[k] = _clean_date(data.get(k), k)
    if has("follow_owner_id"):
        v = data.get("follow_owner_id")
        out["follow_owner_id"] = int(v) if v not in (None, "") else None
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


def _insert(cur, actor: Actor, fields: dict, projects: list[str]) -> int:
    cols = list(fields.keys()) + ["created_by", "updated_by"]
    vals = list(fields.values()) + [actor.user_id, actor.user_id]
    cur.execute(
        f"INSERT INTO people ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id",
        vals)
    pid = cur.fetchone()["id"]
    for p in projects:
        cur.execute("INSERT INTO person_projects (person_id, project) VALUES (%s,%s) "
                    "ON CONFLICT DO NOTHING", (pid, p))
    return pid


def create_person(conn, actor: Actor, data: dict, *, force: bool = False) -> dict:
    projects = _normalize_projects(data.get("projects"))
    _require_write(actor, projects)
    # 创建时每个归属项目都必须可写（admin 除外），不能把人"塞进"只读项目
    if not actor.is_admin:
        bad = [p for p in projects if p not in actor.write_projects]
        if bad:
            raise PeopleError(403, "READONLY", f"项目 {bad[0]} 你没有写权限")
    fields = _build_fields(data, partial=False)
    if not force:
        dups = find_duplicates(conn, actor, name=fields["name"], phone=fields.get("phone", ""),
                               building=fields.get("address_building", ""))
        if dups:
            raise PeopleError(409, "DUPLICATE", "可能已有这个人", {"duplicates": dups})
    with _tx(conn):
        with _cur(conn) as cur:
            pid = _insert(cur, actor, fields, projects)
    return person_detail(conn, actor, pid)


def update_person(conn, actor: Actor, person_id: int, data: dict) -> dict:
    row, old_projects = get_person_row(conn, actor, person_id)
    _require_write(actor, old_projects)
    if row["status"] == "merged":
        raise PeopleError(409, "MERGED", "该记录已合并到其他人，不能再编辑")
    fields = _build_fields({k: v for k, v in data.items() if k in EDIT_FIELDS}, partial=True)
    new_projects = None
    if "projects" in data:
        new_projects = _normalize_projects(data.get("projects"))
        if not actor.is_admin:
            for p in set(new_projects) ^ set(old_projects):
                if p not in actor.write_projects:
                    raise PeopleError(403, "READONLY", f"项目 {p} 你没有写权限")
    if "follow_owner_id" in fields and fields["follow_owner_id"] is not None:
        with _cur(conn) as cur:
            cur.execute("SELECT 1 FROM users WHERE id=%s AND enabled", (fields["follow_owner_id"],))
            if not cur.fetchone():
                raise PeopleError(400, "VALIDATION", "跟进责任人不存在或已停用")
    with _tx(conn):
        with _cur(conn) as cur:
            if fields:
                sets = ", ".join(f"{k}=%s" for k in fields) + ", updated_by=%s, updated_at=now()"
                cur.execute(f"UPDATE people SET {sets} WHERE id=%s",
                            list(fields.values()) + [actor.user_id, person_id])
            if new_projects is not None:
                cur.execute("DELETE FROM person_projects WHERE person_id=%s", (person_id,))
                for p in new_projects:
                    cur.execute("INSERT INTO person_projects (person_id, project) VALUES (%s,%s)",
                                (person_id, p))
    return person_detail(conn, actor, person_id)


def set_status(conn, actor: Actor, person_id: int, status: str, reason: str = "") -> dict:
    if status not in SETTABLE_STATUSES:
        raise PeopleError(400, "VALIDATION", f"状态只能是：{', '.join(SETTABLE_STATUSES)}")
    row, projects = get_person_row(conn, actor, person_id)
    _require_write(actor, projects)
    if row["status"] == "merged":
        raise PeopleError(409, "MERGED", "已合并的记录不能改状态")
    with _tx(conn):
        with _cur(conn) as cur:
            cur.execute(
                "UPDATE people SET status=%s, status_reason=%s, status_changed_at=now(), "
                "updated_by=%s, updated_at=now() WHERE id=%s",
                (status, _clean_text(reason, 200), actor.user_id, person_id))
    return person_detail(conn, actor, person_id)


def delete_person(conn, actor: Actor, person_id: int) -> dict:
    """物理删除（居民撤回同意等场景）。仅 admin。级联清掉互动记录与活动关联。"""
    if not actor.is_admin:
        raise PeopleError(403, "FORBIDDEN", "仅管理员可彻底删除")
    row = _load(conn, person_id)
    if not row:
        raise PeopleError(404, "NOT_FOUND", "没有这个人")
    with _tx(conn):
        with _cur(conn) as cur:
            cur.execute("UPDATE people SET merged_into=NULL WHERE merged_into=%s", (person_id,))
            cur.execute("DELETE FROM people WHERE id=%s", (person_id,))
    return {"id": person_id, "name": row["name"]}


def reveal_phone(conn, actor: Actor, person_id: int) -> dict:
    if not actor.sees_contact:
        raise PeopleError(403, "FORBIDDEN", "当前账号无权查看完整电话")
    row, _ = get_person_row(conn, actor, person_id)
    return {"id": person_id, "name": row["name"], "phone": row["phone"], "phone2": row["phone2"]}


# ---------------------------------------------------------------- 互动记录
def list_notes(conn, actor: Actor, person_id: int, limit: int = 100) -> list[dict]:
    if not actor.sees_contact:
        raise PeopleError(403, "FORBIDDEN", "当前账号无权查看互动记录")
    get_person_row(conn, actor, person_id)
    with _cur(conn) as cur:
        cur.execute(
            "SELECT n.*, COALESCE(NULLIF(u.real_name,''), u.username) AS author_name "
            "FROM person_notes n LEFT JOIN users u ON u.id = n.author_id "
            "WHERE n.person_id=%s ORDER BY n.noted_at DESC, n.id DESC LIMIT %s",
            (person_id, max(1, min(limit, 500))))
        return [{
            "id": r["id"], "person_id": r["person_id"], "content": r["content"],
            "noted_at": _iso(r["noted_at"]), "author_id": r["author_id"],
            "author_name": r["author_name"], "activity_project": r["activity_project"],
            "activity_dir": r["activity_dir"], "source": r["source"],
            "created_at": _iso(r["created_at"]),
            "can_edit": actor.is_admin or r["author_id"] == actor.user_id,
        } for r in cur.fetchall()]


def add_note(conn, actor: Actor, person_id: int, content: str, *, noted_at: Any = None,
             next_follow_at: Any = None, activity_project: str = "", activity_dir: str = "",
             source: str = "web") -> dict:
    row, projects = get_person_row(conn, actor, person_id)
    _require_write(actor, projects)
    content = str(content or "").strip()
    if not content:
        raise PeopleError(400, "VALIDATION", "记录内容不能为空")
    if len(content) > MAX_NOTE:
        raise PeopleError(400, "VALIDATION", f"记录太长（上限 {MAX_NOTE} 字）")
    when = _clean_date(noted_at, "noted_at") or date.today()
    nxt = _clean_date(next_follow_at, "next_follow_at")
    with _tx(conn):
        with _cur(conn) as cur:
            cur.execute(
                "INSERT INTO person_notes (person_id, author_id, content, noted_at, "
                "activity_project, activity_dir, source) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                (person_id, actor.user_id, content, when, _clean_text(activity_project, 200),
                 _clean_text(activity_dir, 200), _clean_text(source, 20) or "web"))
            note_id = cur.fetchone()["id"]
            cur.execute(
                "UPDATE people SET last_contact_at = GREATEST(COALESCE(last_contact_at, %s), %s), "
                "next_follow_at = CASE WHEN %s::date IS NOT NULL THEN %s::date ELSE next_follow_at END, "
                "updated_by=%s, updated_at=now() WHERE id=%s",
                (when, when, nxt, nxt, actor.user_id, person_id))
    return {"id": note_id, "person_id": person_id}


def update_note(conn, actor: Actor, person_id: int, note_id: int, content: str) -> dict:
    row, projects = get_person_row(conn, actor, person_id)
    _require_write(actor, projects)
    content = str(content or "").strip()
    if not content or len(content) > MAX_NOTE:
        raise PeopleError(400, "VALIDATION", "记录内容为空或过长")
    with _cur(conn) as cur:
        cur.execute("SELECT author_id FROM person_notes WHERE id=%s AND person_id=%s",
                    (note_id, person_id))
        n = cur.fetchone()
    if not n:
        raise PeopleError(404, "NOT_FOUND", "没有这条记录")
    if not actor.is_admin and n["author_id"] != actor.user_id:
        raise PeopleError(403, "FORBIDDEN", "只能修改自己写的记录")
    with _tx(conn):
        with _cur(conn) as cur:
            cur.execute("UPDATE person_notes SET content=%s, updated_at=now() WHERE id=%s",
                        (content, note_id))
    return {"id": note_id}


# ---------------------------------------------------------------- 活动关联
def link_activity(conn, actor: Actor, person_id: int, project: str, activity_dir: str,
                  role: str = "participant") -> dict:
    row, projects = get_person_row(conn, actor, person_id)
    _require_write(actor, projects)
    if role not in ACTIVITY_ROLES:
        raise PeopleError(400, "VALIDATION", "role 只能是 participant 或 organizer")
    project, activity_dir = _clean_text(project, 200), _clean_text(activity_dir, 200)
    if not project or not activity_dir:
        raise PeopleError(400, "VALIDATION", "project 与 activity_dir 必填")
    with _tx(conn):
        with _cur(conn) as cur:
            cur.execute(
                "INSERT INTO person_activities (person_id, project, activity_dir, role, created_by) "
                "VALUES (%s,%s,%s,%s,%s) ON CONFLICT (person_id, project, activity_dir) "
                "DO UPDATE SET role = EXCLUDED.role", (person_id, project, activity_dir, role,
                                                       actor.user_id))
    return {"person_id": person_id, "project": project, "activity_dir": activity_dir, "role": role}


def unlink_activity(conn, actor: Actor, person_id: int, project: str, activity_dir: str) -> None:
    row, projects = get_person_row(conn, actor, person_id)
    _require_write(actor, projects)
    with _tx(conn):
        with _cur(conn) as cur:
            cur.execute("DELETE FROM person_activities WHERE person_id=%s AND project=%s "
                        "AND activity_dir=%s", (person_id, project, activity_dir))


def list_person_activities(conn, actor: Actor, person_id: int) -> list[dict]:
    """只返回当前用户有权访问的项目下的活动。"""
    with _cur(conn) as cur:
        cur.execute("SELECT project, activity_dir, role FROM person_activities "
                    "WHERE person_id=%s ORDER BY project, activity_dir", (person_id,))
        rows = cur.fetchall()
    if not actor.is_admin:
        rows = [r for r in rows if r["project"] in actor.read_projects]
    return [dict(r) for r in rows]


def people_of_activity(conn, actor: Actor, project: str, activity_dir: str) -> list[dict]:
    if not actor.is_admin and project not in actor.read_projects:
        raise PeopleError(403, "FORBIDDEN", f"无项目 {project} 权限")
    scope, sp = _scope_sql(actor)
    with _cur(conn) as cur:
        cur.execute(
            f"{_SELECT} JOIN person_activities a ON a.person_id = p.id "
            f"WHERE a.project=%s AND a.activity_dir=%s AND {scope} ORDER BY p.name",
            [project, activity_dir] + sp)
        rows = cur.fetchall()
        out = []
        for r in rows:
            item = serialize(r, actor)
            cur.execute("SELECT role FROM person_activities WHERE person_id=%s AND project=%s "
                        "AND activity_dir=%s", (r["id"], project, activity_dir))
            item["activity_role"] = cur.fetchone()["role"]
            out.append(item)
    return out


# ---------------------------------------------------------------- 合并
def merge_people(conn, actor: Actor, target_id: int, source_ids: list[int]) -> dict:
    source_ids = [int(i) for i in source_ids if int(i) != int(target_id)]
    if not source_ids:
        raise PeopleError(400, "VALIDATION", "没有需要合并的记录")
    target, tprojects = get_person_row(conn, actor, target_id)
    _require_write(actor, tprojects)
    if target["status"] == "merged":
        raise PeopleError(409, "MERGED", "目标记录本身已被合并")
    sources = []
    for sid in source_ids:
        row, sp = get_person_row(conn, actor, sid)
        _require_write(actor, sp)
        if row["status"] == "merged":
            raise PeopleError(409, "MERGED", f"记录 {sid} 已被合并过")
        sources.append((row, sp))
    with _tx(conn):
        with _cur(conn) as cur:
            tags = list(target["tags"] or [])
            fill: dict[str, Any] = {}
            for row, sp in sources:
                for t in row["tags"] or []:
                    if t not in tags:
                        tags.append(t)
                for k in ("phone", "phone2", "address_building", "address_detail", "org",
                          "position", "traits"):
                    if not (fill.get(k) or target[k]) and row[k]:
                        fill[k] = row[k]
                if row["last_contact_at"] and (not target["last_contact_at"]
                                               or row["last_contact_at"] > target["last_contact_at"]):
                    fill["last_contact_at"] = row["last_contact_at"]
                    target = {**target, "last_contact_at": row["last_contact_at"]}
                for p in sp:
                    cur.execute("INSERT INTO person_projects (person_id, project) VALUES (%s,%s) "
                                "ON CONFLICT DO NOTHING", (target_id, p))
                cur.execute("UPDATE person_notes SET person_id=%s WHERE person_id=%s",
                            (target_id, row["id"]))
                cur.execute(
                    "INSERT INTO person_activities (person_id, project, activity_dir, role, created_by) "
                    "SELECT %s, project, activity_dir, role, created_by FROM person_activities "
                    "WHERE person_id=%s ON CONFLICT DO NOTHING", (target_id, row["id"]))
                cur.execute("DELETE FROM person_activities WHERE person_id=%s", (row["id"],))
                # 保留源记录的 person_projects：无项目归属会被视为公共库，删除会导致已合并记录的手机号/住址跨项目泄露。
                cur.execute(
                    "UPDATE people SET status='merged', merged_into=%s, status_reason=%s, "
                    "status_changed_at=now(), updated_by=%s, updated_at=now() WHERE id=%s",
                    (target_id, f"合并入 #{target_id}", actor.user_id, row["id"]))
            fill["tags"] = tags[:MAX_TAGS]
            if "phone" in fill:
                fill["phone_tail4"] = fill["phone"][-4:]
            sets = ", ".join(f"{k}=%s" for k in fill) + ", updated_by=%s, updated_at=now()"
            cur.execute(f"UPDATE people SET {sets} WHERE id=%s",
                        list(fill.values()) + [actor.user_id, target_id])
    return person_detail(conn, actor, target_id)


# ---------------------------------------------------------------- 导入 / 导出
_HEADER_MAP = {
    "姓名": "name", "名字": "name", "name": "name",
    "类别": "category", "类型": "category", "category": "category",
    "电话": "phone", "手机": "phone", "手机号": "phone", "联系电话": "phone", "phone": "phone",
    "备用电话": "phone2", "电话2": "phone2", "phone2": "phone2",
    "楼栋": "address_building", "楼栋门牌": "address_building", "住址": "address_building",
    "地址": "address_building", "address_building": "address_building",
    "详细住址": "address_detail", "address_detail": "address_detail",
    "单位": "org", "所属单位": "org", "org": "org",
    "岗位": "position", "职务": "position", "position": "position",
    "标签": "tags", "tags": "tags",
    "特征": "traits", "特征备注": "traits", "备注": "traits", "traits": "traits",
    "项目": "projects", "所属项目": "projects", "projects": "projects",
    "下次跟进": "next_follow_at", "next_follow_at": "next_follow_at",
    "最后联系": "last_contact_at", "last_contact_at": "last_contact_at",
}


def parse_table(filename: str, content: bytes) -> list[dict]:
    """把上传的 CSV / xlsx 解析成 [{字段: 值}]；表头支持中英文。"""
    name = (filename or "").lower()
    rows: list[list[Any]]
    if name.endswith((".xlsx", ".xlsm")):
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
    else:
        text = None
        for enc in ("utf-8-sig", "gb18030"):
            try:
                text = content.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        if text is None:
            raise PeopleError(400, "VALIDATION", "无法识别文件编码，请另存为 UTF-8 的 CSV 或 xlsx")
        rows = list(csv.reader(io.StringIO(text)))
    rows = [r for r in rows if any(str(c or "").strip() for c in r)]
    if len(rows) < 2:
        raise PeopleError(400, "VALIDATION", "文件里没有数据行（第一行应为表头）")
    if len(rows) - 1 > MAX_IMPORT_ROWS:
        raise PeopleError(400, "VALIDATION", f"一次最多导入 {MAX_IMPORT_ROWS} 行")
    header = [_HEADER_MAP.get(str(h or "").strip().lower(), _HEADER_MAP.get(str(h or "").strip()))
              for h in rows[0]]
    if "name" not in header:
        raise PeopleError(400, "VALIDATION", "表头里必须有「姓名」列")
    out = []
    for r in rows[1:]:
        item = {}
        for key, val in zip(header, r):
            if key and val not in (None, ""):
                item[key] = val.strip() if isinstance(val, str) else val
        out.append(item)
    return out


def import_people(conn, actor: Actor, rows: list[dict], *, default_projects: list[str] | None = None,
                  dry_run: bool = True, on_duplicate: str = "skip") -> dict:
    """批量导入：先 dry_run 预览，再确认写入。整批同一事务。"""
    if not actor.can_edit_role:
        raise PeopleError(403, "FORBIDDEN", "当前账号只有查看权限，不能导入")
    if on_duplicate not in ("skip", "create"):
        raise PeopleError(400, "VALIDATION", "on_duplicate 只能是 skip 或 create")
    if len(rows) > MAX_IMPORT_ROWS:
        raise PeopleError(400, "VALIDATION", f"一次最多导入 {MAX_IMPORT_ROWS} 行")
    default_projects = _normalize_projects(default_projects)
    report: dict[str, Any] = {"total": len(rows), "created": 0, "skipped": 0, "errors": [],
                              "duplicates": [], "dry_run": dry_run}
    prepared: list[tuple[int, dict, list[str]]] = []
    seen: set[tuple] = set()
    for idx, raw in enumerate(rows, start=2):  # 行号按表格（表头是第 1 行）
        try:
            projects = _normalize_projects(raw.get("projects")
                                           if isinstance(raw.get("projects"), list)
                                           else re.split(r"[,，、;；]", str(raw.get("projects") or ""))
                                           ) or default_projects
            _require_write(actor, projects)
            if not actor.is_admin:
                for p in projects:
                    if p not in actor.write_projects:
                        raise PeopleError(403, "READONLY", f"项目 {p} 你没有写权限")
            fields = _build_fields({k: v for k, v in raw.items() if k != "projects"}, partial=False)
            key = (fields["name"], fields.get("phone", ""), fields.get("address_building", ""))
            dups = find_duplicates(conn, actor, name=fields["name"],
                                   phone=fields.get("phone", ""),
                                   building=fields.get("address_building", ""))
            if key in seen:
                dups = dups or [{"name": fields["name"], "note": "文件内重复"}]
            seen.add(key)
            if dups and on_duplicate == "skip":
                report["skipped"] += 1
                report["duplicates"].append({"row": idx, "name": fields["name"]})
                continue
            prepared.append((idx, fields, projects))
        except PeopleError as e:
            report["errors"].append({"row": idx, "name": str(raw.get("name") or ""),
                                     "message": e.message})
    report["created"] = len(prepared)
    if dry_run or not prepared:
        report["preview"] = [{"row": i, "name": f["name"], "category": f.get("category", "resident"),
                              "phone_masked": mask_phone(f.get("phone", "")),
                              "building": f.get("address_building", ""), "projects": p}
                             for i, f, p in prepared[:50]]
        return report
    with _tx(conn):
        with _cur(conn) as cur:
            for _i, fields, projects in prepared:
                _insert(cur, actor, fields, projects)
    return report


EXPORT_COLUMNS = [
    ("姓名", "name"), ("类别", "category_label"), ("电话", "phone"), ("备用电话", "phone2"),
    ("楼栋", "address_building"), ("详细住址", "address_detail"), ("单位", "org"),
    ("岗位", "position"), ("标签", "tags"), ("特征备注", "traits"), ("状态", "status_label"),
    ("最后联系", "last_contact_at"), ("下次跟进", "next_follow_at"), ("项目", "projects"),
]


def export_csv(conn, actor: Actor, *, status: str = "active") -> str:
    """导出完整数据。仅 admin；sensitive 预留字段永不导出。"""
    if not actor.is_admin:
        raise PeopleError(403, "FORBIDDEN", "仅管理员可导出")
    where, params = "p.status <> 'merged'", []
    if status != "all":
        where, params = "p.status = %s", [status]
    with _cur(conn) as cur:
        cur.execute(f"{_SELECT} WHERE {where} ORDER BY p.name, p.id", params)
        rows = cur.fetchall()
        cur.execute("SELECT person_id, project FROM person_projects")
        pmap: dict[int, list[str]] = {}
        for r in cur.fetchall():
            pmap.setdefault(r["person_id"], []).append(r["project"])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([c[0] for c in EXPORT_COLUMNS])
    for r in rows:
        rec = dict(r)
        rec["category_label"] = CATEGORY_LABELS.get(r["category"], r["category"])
        rec["status_label"] = STATUS_LABELS.get(r["status"], r["status"])
        rec["tags"] = "、".join(r["tags"] or [])
        rec["projects"] = "、".join(pmap.get(r["id"], []))
        w.writerow([_csv_safe(_iso(rec.get(k)) if rec.get(k) is not None else "")
                    for _, k in EXPORT_COLUMNS])
    return buf.getvalue()


def _csv_safe(v: Any) -> str:
    """防 CSV 公式注入：以 = + - @ 开头的文本前面补单引号。"""
    s = str(v)
    return "'" + s if s[:1] in ("=", "+", "-", "@") else s


# ---------------------------------------------------------------- 预警（跨用户，给定时任务用）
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
