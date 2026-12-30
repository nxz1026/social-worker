"""人员通讯录互动记录、活动关联、详情聚合与重复合并。"""
from __future__ import annotations

from datetime import date
from typing import Any

from .common import (
    ACTIVITY_ROLES,
    MAX_NOTE,
    MAX_TAGS,
    Actor,
    PeopleError,
    _clean_date,
    _clean_text,
    _cur,
    _iso,
    _require_write,
    _scope_sql,
    _tx,
    can_write_projects,
    get_person_row,
    serialize,
)

def person_detail(conn, actor: Actor, person_id: int) -> dict:
    row, projects = get_person_row(conn, actor, person_id)
    out = serialize(row, actor, projects)
    out["activities"] = list_person_activities(conn, actor, person_id)
    out["notes"] = list_notes(conn, actor, person_id) if actor.sees_contact else []
    out["can_write"] = can_write_projects(actor, projects)
    return out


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
    if row["status"] == "merged":
        raise PeopleError(409, "MERGED", "已合并记录不可修改")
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
    if row["status"] == "merged":
        raise PeopleError(409, "MERGED", "已合并记录不可修改")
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


def delete_note(conn, actor: Actor, person_id: int, note_id: int) -> dict:
    row, projects = get_person_row(conn, actor, person_id)
    if row["status"] == "merged":
        raise PeopleError(409, "MERGED", "已合并记录不可修改")
    _require_write(actor, projects)
    with _cur(conn) as cur:
        cur.execute("SELECT author_id FROM person_notes WHERE id=%s AND person_id=%s",
                    (note_id, person_id))
        n = cur.fetchone()
    if not n:
        raise PeopleError(404, "NOT_FOUND", "没有这条记录")
    if not actor.is_admin and n["author_id"] != actor.user_id:
        raise PeopleError(403, "FORBIDDEN", "只能删除自己写的记录")
    with _tx(conn):
        with _cur(conn) as cur:
            cur.execute("DELETE FROM person_notes WHERE id=%s AND person_id=%s",
                        (note_id, person_id))
    return {"ok": True, "deleted": note_id, "person_id": person_id}


# ---------------------------------------------------------------- 活动关联
def link_activity(conn, actor: Actor, person_id: int, project: str, activity_dir: str,
                  role: str = "participant") -> dict:
    row, projects = get_person_row(conn, actor, person_id)
    if row["status"] == "merged":
        raise PeopleError(409, "MERGED", "已合并记录不可修改")
    _require_write(actor, projects)
    if role not in ACTIVITY_ROLES:
        raise PeopleError(400, "VALIDATION", "role 只能是 participant 或 organizer")
    project, activity_dir = _clean_text(project, 200), _clean_text(activity_dir, 200)
    if not project or not activity_dir:
        raise PeopleError(400, "VALIDATION", "project 与 activity_dir 必填")
    if not actor.is_admin and project not in actor.write_projects:
        raise PeopleError(403, "READONLY", f"项目 {project} 你没有写权限")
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
    if row["status"] == "merged":
        raise PeopleError(409, "MERGED", "已合并记录不可修改")
    _require_write(actor, projects)
    if not actor.is_admin and project not in actor.write_projects:
        raise PeopleError(403, "READONLY", f"项目 {project} 你没有写权限")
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
            f"SELECT p.*, COALESCE(NULLIF(u.real_name, ''), u.username) AS follow_owner_name, "
            f"a.role AS activity_role FROM people p "
            f"LEFT JOIN users u ON u.id = p.follow_owner_id "
            f"JOIN person_activities a ON a.person_id = p.id "
            f"WHERE a.project=%s AND a.activity_dir=%s AND {scope} ORDER BY p.name",
            [project, activity_dir] + sp)
        return [dict(serialize(r, actor), activity_role=r["activity_role"])
                for r in cur.fetchall()]


# ---------------------------------------------------------------- 合并
def merge_people(conn, actor: Actor, target_id: int, source_ids: list[int]) -> dict:
    target_id = int(target_id)
    source_ids = list(dict.fromkeys(int(i) for i in source_ids if int(i) != target_id))
    if not source_ids:
        raise PeopleError(400, "VALIDATION", "没有需要合并的记录")
    with _tx(conn):
        with _cur(conn) as cur:
            lock_ids = sorted(set([target_id] + source_ids))
            cur.execute("SELECT id, status FROM people WHERE id = ANY(%s) ORDER BY id FOR UPDATE",
                        (lock_ids,))
            cur.fetchall()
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
            if not actor.is_admin:
                for p in sp:
                    if p not in actor.write_projects:
                        raise PeopleError(403, "READONLY", f"项目 {p} 你没有写权限")
            sources.append((row, sp))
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
