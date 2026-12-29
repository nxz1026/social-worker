"""人员通讯录基础定义：常量、类型、校验、权限范围与序列化。"""
from __future__ import annotations

import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable

from psycopg.rows import dict_row

CATEGORIES = ("resident", "staff", "volunteer", "partner", "grid_member")
STATUSES = ("active", "moved", "left", "deceased", "archived", "merged")
# 手动可设的状态（merged 只能由合并产生）
SETTABLE_STATUSES = ("active", "moved", "left", "deceased", "archived")
ACTIVITY_ROLES = ("participant", "organizer")

CATEGORY_LABELS = {
    "resident": "居民", "staff": "工作人员",
    "volunteer": "志愿者", "partner": "合作单位",
    "grid_member": "网格员",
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
    "微网格员": "grid_member", "微网格": "grid_member",
    "网格": "grid_member", "网格长": "grid_member", "grid": "grid_member",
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
        raise PeopleError(400, "VALIDATION", f"未知类别：{raw}（可选：{'/'.join(CATEGORY_LABELS.values())}）")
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
        try:
            out["follow_owner_id"] = int(v) if v not in (None, "") else None
        except (ValueError, TypeError):
            raise PeopleError(400, "VALIDATION", "follow_owner_id 必须是整数") from None
    return out
