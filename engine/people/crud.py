"""人员通讯录主表增改状态与删除。"""
from __future__ import annotations

from typing import Any

from .common import (
    EDIT_FIELDS,
    SETTABLE_STATUSES,
    Actor,
    PeopleError,
    _build_fields,
    _clean_text,
    _cur,
    _load,
    _normalize_projects,
    _require_write,
    _tx,
    get_person_row,
)
from .queries import find_duplicates
from .relations import person_detail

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
    if fields.get("follow_owner_id") is not None:
        with _cur(conn) as cur:
            cur.execute("SELECT 1 FROM users WHERE id=%s AND enabled",
                        (fields["follow_owner_id"],))
            if not cur.fetchone():
                raise PeopleError(400, "VALIDATION", "跟进责任人不存在或已停用")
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
