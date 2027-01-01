"""v7 数据访问仓库层（PG 单一真相源，兼容 SQLite 单测）。

覆盖：
- 项目（projects / aliases / budget_lines / indicators）
- 多态服务单元（service_units：activity / group / group_session / case）
- 唯一结构化事实（unit_facts，仅实质变更递增 facts_rev）
- 子实体（unit_notes / unit_expenses / unit_photo_slots / deliverables / participants）
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
import re
from typing import Any, Iterable

from . import db as _db

VALID_UNIT_KINDS = ("activity", "group", "group_session", "case")
HISTORY_LIMIT = 5

FACT_SCALAR_FIELDS = (
    "occurred_date",
    "time_range",
    "location",
    "target_audience",
    "leader_name",
    "worker_names",
    "expected_count",
    "actual_count",
    "volunteer_count",
    "questionnaire_count",
    "satisfaction_score",
    "planned_budget",
    "settled_amount",
)
FACT_INT_FIELDS = {
    "expected_count",
    "actual_count",
    "volunteer_count",
    "questionnaire_count",
}
FACT_FLOAT_FIELDS = {
    "satisfaction_score",
    "planned_budget",
    "settled_amount",
}
FACT_JSON_FIELDS = {
    "plan_payload": dict,
    "highlights": list,
    "extra_facts": dict,
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


_IDENT_RE = re.compile(r"^[a-z_][a-z0-9_]*$")
_ALLOWED_UPDATE_TABLES = frozenset({
    "v7_projects",
    "v7_service_units",
    "v7_unit_facts",
    "v7_project_expenses",
    "v7_unit_expenses",
})


def _dynamic_update(
    conn: Any,
    table: str,
    where: dict[str, Any],
    allowed: tuple[str, ...],
    patch: dict[str, Any],
    *,
    transform: Any = None,
    skip_none: bool = False,
    touch_updated_at: bool = True,
    commit: bool = True,
) -> bool:
    """通用白名单动态 UPDATE 辅助，消除各表重复拼 SQL 样板。"""
    if table not in _ALLOWED_UPDATE_TABLES:
        raise ValueError(f"不允许动态更新表：{table}")
    if not where:
        raise ValueError(f"动态更新 {table} 必须提供 where 条件")
    sets: list[str] = []
    params: list[Any] = []
    for k in allowed:
        if not _IDENT_RE.fullmatch(k):
            raise ValueError(f"非法列名：{k}")
        if k not in patch:
            continue
        v = patch[k]
        if skip_none and v is None:
            continue
        if transform is not None:
            keep, tv = transform(k, v)
            if not keep:
                continue
            v = tv
        sets.append(f"{k} = %s")
        params.append(v)
    if not sets:
        return False
    if touch_updated_at:
        sets.append("updated_at = %s")
        params.append(_now_iso())
    where_cols: list[str] = []
    for col, val in where.items():
        if not _IDENT_RE.fullmatch(col):
            raise ValueError(f"非法 where 列名：{col}")
        where_cols.append(f"{col} = %s")
        params.append(val)
    where_sql = " AND ".join(where_cols)
    _db.execute_write(conn, f"UPDATE {table} SET {', '.join(sets)} WHERE {where_sql}", tuple(params))
    if commit:
        conn.commit()
    return True


def _to_float(val: Any, default: float | None = None) -> float | None:
    if val is None or val == "":
        return default
    if isinstance(val, Decimal):
        return float(val)
    try:
        return float(val)
    except (TypeError, ValueError):
        return default


def _to_int(val: Any, default: int | None = None) -> int | None:
    if val is None or val == "":
        return default
    if isinstance(val, bool):
        return default
    try:
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _to_bool(val: Any, default: bool = False) -> bool:
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return bool(val)
    return str(val).strip().lower() in ("1", "true", "yes", "on")


def _insert_ignore_alias(conn: Any, alias_name: str, project_id: str) -> None:
    alias = str(alias_name or "").strip()
    if not alias:
        return
    if _db.is_sqlite(conn):
        _db.execute_write(
            conn,
            "INSERT OR IGNORE INTO v7_project_aliases (alias_name, project_id) VALUES (%s, %s)",
            (alias, project_id),
        )
    else:
        _db.execute_write(
            conn,
            "INSERT INTO v7_project_aliases (alias_name, project_id) VALUES (%s, %s) "
            "ON CONFLICT (alias_name) DO NOTHING",
            (alias, project_id),
        )


def _hydrate_project(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["total_budget"] = _to_float(out.get("total_budget"), 0.0) or 0.0
    out["extra_meta"] = _db.json_loads(out.get("extra_meta"), {})
    return out


def _hydrate_unit(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["na_deliverables"] = _db.json_loads(out.get("na_deliverables"), [])
    return out


def _hydrate_facts(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    for k in FACT_INT_FIELDS:
        out[k] = _to_int(out.get(k), None)
    for k in FACT_FLOAT_FIELDS:
        out[k] = _to_float(out.get(k), None)
    for k, factory in FACT_JSON_FIELDS.items():
        out[k] = _db.json_loads(out.get(k), factory())
    out["facts_rev"] = _to_int(out.get("facts_rev"), 1) or 1
    return out


def _hydrate_deliverable(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["facts_snapshot"] = _db.json_loads(out.get("facts_snapshot"), {})
    out["history_asset_ids"] = _db.json_loads(out.get("history_asset_ids"), [])
    return out


def _hydrate_expense(row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    out = dict(row)
    out["quantity"] = _to_float(out.get("quantity"), 1.0) or 0.0
    out["unit_price"] = _to_float(out.get("unit_price"), 0.0) or 0.0
    out["amount"] = _to_float(out.get("amount"), 0.0) or 0.0
    out["is_consumable"] = _to_bool(out.get("is_consumable"), False)
    return out


# --------------------------------------------------------------------------
# Projects / Aliases / Budget Lines / Indicators
# --------------------------------------------------------------------------

def create_project(
    conn: Any,
    *,
    slug: str,
    name: str,
    project_id: str | None = None,
    short_name: str = "",
    suite_id: str = "default",
    community: str = "",
    funder: str = "",
    leader_name: str = "",
    worker_names: str = "",
    code_prefix: str = "",
    period_start: str = "",
    period_end: str = "",
    total_budget: float = 0.0,
    status: str = "active",
    extra_meta: dict[str, Any] | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    pid = project_id or _db.new_id("prj")
    slug_s = str(slug or "").strip() or str(name or "").strip()
    name_s = str(name or "").strip() or slug_s
    if not slug_s:
        raise ValueError("项目 slug/name 不能为空")

    _db.execute_write(
        conn,
        """
        INSERT INTO v7_projects (
            id, slug, name, short_name, suite_id, community, funder,
            leader_name, worker_names, code_prefix, period_start, period_end,
            total_budget, status, extra_meta
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            pid,
            slug_s,
            name_s,
            str(short_name or "").strip(),
            str(suite_id or "default").strip(),
            str(community or "").strip(),
            str(funder or "").strip(),
            str(leader_name or "").strip(),
            str(worker_names or "").strip(),
            str(code_prefix or "").strip(),
            str(period_start or "").strip(),
            str(period_end or "").strip(),
            float(total_budget or 0.0),
            str(status or "active").strip(),
            _db.json_dumps(dict(extra_meta or {})),
        ),
    )
    if commit:
        conn.commit()
    return get_project(conn, pid)


def get_project(conn: Any, identifier: str) -> dict[str, Any] | None:
    """支持按 id、slug、name 或历史别名（v7_project_aliases）解析项目。"""
    key = str(identifier or "").strip()
    if not key:
        return None
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_projects WHERE id = %s", (key,))
    if row is None:
        row = _db.fetchone_dict(conn, "SELECT * FROM v7_projects WHERE slug = %s", (key,))
    if row is None:
        alias = _db.fetchone_dict(
            conn,
            "SELECT project_id FROM v7_project_aliases WHERE alias_name = %s",
            (key,),
        )
        if alias:
            row = _db.fetchone_dict(
                conn, "SELECT * FROM v7_projects WHERE id = %s", (alias["project_id"],)
            )
    if row is None:
        row = _db.fetchone_dict(conn, "SELECT * FROM v7_projects WHERE name = %s", (key,))
    return _hydrate_project(row)


def list_projects(
    conn: Any,
    *,
    allowed_projects: Iterable[str] | None = None,
    status: str | None = None,
) -> list[dict[str, Any]]:
    """列出项目。`allowed_projects=None` 表示不限制（管理员）；空集合返回空列表。"""
    if status:
        rows = _db.fetchall_dict(
            conn,
            "SELECT * FROM v7_projects WHERE status = %s ORDER BY created_at, id",
            (status,),
        )
    else:
        rows = _db.fetchall_dict(conn, "SELECT * FROM v7_projects ORDER BY created_at, id")
    projects = [_hydrate_project(r) for r in rows if r is not None]
    if allowed_projects is None:
        return projects

    allowed_set = {str(x).strip() for x in allowed_projects if str(x).strip()}
    if not allowed_set:
        return []

    alias_rows = _db.fetchall_dict(conn, "SELECT alias_name, project_id FROM v7_project_aliases")
    alias_to_pid = {str(a["alias_name"]): str(a["project_id"]) for a in alias_rows}
    allowed_pids = {alias_to_pid[a] for a in allowed_set if a in alias_to_pid}

    out: list[dict[str, Any]] = []
    for p in projects:
        if (
            p["id"] in allowed_set
            or p["slug"] in allowed_set
            or p["name"] in allowed_set
            or p["id"] in allowed_pids
        ):
            out.append(p)
    return out


def update_project(
    conn: Any,
    project_id: str,
    patch: dict[str, Any],
    *,
    commit: bool = True,
) -> dict[str, Any] | None:
    """更新项目字段；改 name / slug 时自动保留旧名到 v7_project_aliases 不断链。"""
    cur = get_project(conn, project_id)
    if cur is None:
        return None
    pid = cur["id"]
    allowed = (
        "slug",
        "name",
        "short_name",
        "suite_id",
        "community",
        "funder",
        "leader_name",
        "worker_names",
        "code_prefix",
        "period_start",
        "period_end",
        "total_budget",
        "status",
        "extra_meta",
    )
    def _tx(k: str, v: Any) -> tuple[bool, Any]:
        if k == "extra_meta":
            return True, _db.json_dumps(dict(v or {}))
        if k == "total_budget":
            return True, _to_float(v, 0.0)
        return True, str(v if v is not None else "").strip()

    if "slug" in patch and not str(patch.get("slug") or "").strip():
        raise ValueError("项目 slug 不能为空")
    if "name" in patch and not str(patch.get("name") or "").strip():
        raise ValueError("项目 name 不能为空")
    new_slug = str(patch.get("slug") or "").strip() if "slug" in patch else ""
    new_name = str(patch.get("name") or "").strip() if "name" in patch else ""
    if not _dynamic_update(conn, "v7_projects", {"id": pid}, allowed, patch, transform=_tx, commit=False):
        return cur
    if new_slug and new_slug != cur["slug"]:
        _insert_ignore_alias(conn, cur["slug"], pid)
    if new_name and new_name != cur["name"]:
        _insert_ignore_alias(conn, cur["name"], pid)
    if commit:
        conn.commit()
    return get_project(conn, pid)


def delete_project(
    conn: Any,
    project_id: str,
    *,
    commit: bool = True,
    blobs_root: Any = None,
) -> bool:
    """删除项目及其级联单元/事实/交付物/指标/预算行，并清理本项目归属的 `v7_assets` 元数据行与无引用物理文件。"""
    proj = get_project(conn, project_id)
    if proj is None:
        return False
    pid = proj["id"]
    blob_rows = _db.fetchall_dict(
        conn,
        "SELECT DISTINCT blob_rel_path, sha256 FROM v7_assets WHERE project_id = %s",
        (pid,),
    )
    _db.execute_write(conn, "DELETE FROM v7_inbox_items WHERE project_id = %s", (pid,))
    _db.execute_write(conn, "DELETE FROM v7_assets WHERE project_id = %s", (pid,))
    _db.execute_write(conn, "DELETE FROM v7_projects WHERE id = %s", (pid,))
    if commit:
        conn.commit()
    if blobs_root is not None and blob_rows:
        from . import blob_store as _blob_store

        candidates = [
            (str(r.get("blob_rel_path") or ""), str(r.get("sha256") or ""))
            for r in blob_rows
        ]
        _blob_store.gc_orphan_blobs(conn, candidates, blobs_root=blobs_root)
    return True


def replace_budget_lines(
    conn: Any,
    project_id: str,
    lines: list[dict[str, Any]],
    *,
    commit: bool = True,
) -> list[dict[str, Any]]:
    _db.execute_write(conn, "DELETE FROM v7_project_budget_lines WHERE project_id = %s", (project_id,))
    for idx, line in enumerate(lines):
        bid = str(line.get("id") or "").strip() or _db.new_id("bgt")
        _db.execute_write(
            conn,
            """
            INSERT INTO v7_project_budget_lines (id, project_id, category, planned_amount, notes, sort_order)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                bid,
                project_id,
                str(line.get("category") or "").strip(),
                float(_to_float(line.get("planned_amount"), 0.0) or 0.0),
                str(line.get("notes") or "").strip(),
                _to_int(line.get("sort_order"), idx) if line.get("sort_order") is not None else idx,
            ),
        )
    if commit:
        conn.commit()
    return list_budget_lines(conn, project_id)


def list_budget_lines(conn: Any, project_id: str) -> list[dict[str, Any]]:
    rows = _db.fetchall_dict(
        conn,
        "SELECT * FROM v7_project_budget_lines WHERE project_id = %s ORDER BY sort_order, id",
        (project_id,),
    )
    for r in rows:
        r["planned_amount"] = _to_float(r.get("planned_amount"), 0.0) or 0.0
    return rows


def replace_indicators(
    conn: Any,
    project_id: str,
    indicators: list[dict[str, Any]],
    *,
    commit: bool = True,
) -> list[dict[str, Any]]:
    """按 id 增量更新/插入，仅删除真正被移除的指标，避免全删触发 ON DELETE SET NULL 清空单元关联。"""
    existing = _db.fetchall_dict(
        conn,
        "SELECT id FROM v7_project_indicators WHERE project_id = %s",
        (project_id,),
    )
    existing_ids = {str(r["id"]) for r in existing}
    kept_ids: set[str] = set()
    for idx, ind in enumerate(indicators):
        iid = str(ind.get("id") or "").strip() or _db.new_id("ind")
        kind = str(ind.get("unit_kind") or "activity").strip()
        if kind not in ("activity", "group", "case"):
            kind = "activity"
        params = (
            iid,
            project_id,
            str(ind.get("name") or "").strip(),
            kind,
            _to_int(ind.get("target_units"), 1) or 1,
            _to_int(ind.get("target_sessions"), 1) or 1,
            _to_int(ind.get("target_people"), 0) or 0,
            float(_to_float(ind.get("planned_budget"), 0.0) or 0.0),
            _to_int(ind.get("sort_order"), idx) if ind.get("sort_order") is not None else idx,
        )
        if iid in existing_ids:
            _db.execute_write(
                conn,
                """
                UPDATE v7_project_indicators SET
                    name = %s, unit_kind = %s, target_units = %s, target_sessions = %s,
                    target_people = %s, planned_budget = %s, sort_order = %s
                WHERE id = %s AND project_id = %s
                """,
                (params[2], params[3], params[4], params[5], params[6], params[7], params[8], iid, project_id),
            )
            kept_ids.add(iid)
        else:
            _db.execute_write(
                conn,
                """
                INSERT INTO v7_project_indicators (
                    id, project_id, name, unit_kind, target_units, target_sessions,
                    target_people, planned_budget, sort_order
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                params,
            )
            kept_ids.add(iid)
    for drop_id in existing_ids - kept_ids:
        _db.execute_write(
            conn,
            "DELETE FROM v7_project_indicators WHERE id = %s AND project_id = %s",
            (drop_id, project_id),
        )
    if commit:
        conn.commit()
    return list_indicators(conn, project_id)


def list_indicators(conn: Any, project_id: str) -> list[dict[str, Any]]:
    rows = _db.fetchall_dict(
        conn,
        "SELECT * FROM v7_project_indicators WHERE project_id = %s ORDER BY sort_order, id",
        (project_id,),
    )
    for r in rows:
        r["planned_budget"] = _to_float(r.get("planned_budget"), 0.0) or 0.0
    return rows


# --------------------------------------------------------------------------
# Service Units
# --------------------------------------------------------------------------

def create_unit(
    conn: Any,
    *,
    project_id: str,
    title: str,
    unit_id: str | None = None,
    unit_kind: str = "activity",
    indicator_id: str | None = None,
    parent_unit_id: str | None = None,
    seq_no: int = 1,
    session_no: int | None = None,
    code: str = "",
    legacy_dirname: str | None = None,
    case_person_id: int | None = None,
    case_pseudonym: str = "",
    case_stage: str = "",
    case_owner_id: int | None = None,
    workflow_stage: str = "draft",
    workflow_note: str = "",
    workflow_by: str = "",
    na_deliverables: list[str] | None = None,
    initial_facts: dict[str, Any] | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    kind = str(unit_kind or "activity").strip()
    if kind not in VALID_UNIT_KINDS:
        raise ValueError(f"非法服务单元类型：{kind!r}")
    uid = unit_id or _db.new_id("unt")
    _db.execute_write(
        conn,
        """
        INSERT INTO v7_service_units (
            id, project_id, indicator_id, parent_unit_id, unit_kind, seq_no,
            session_no, code, title, legacy_dirname, case_person_id, case_pseudonym,
            case_stage, case_owner_id,
            workflow_stage, workflow_note, workflow_by, na_deliverables
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            uid,
            project_id,
            indicator_id,
            parent_unit_id,
            kind,
            int(seq_no),
            session_no,
            str(code or "").strip(),
            str(title or "").strip(),
            legacy_dirname,
            case_person_id,
            str(case_pseudonym or "").strip(),
            str(case_stage or "").strip(),
            case_owner_id,
            str(workflow_stage or "draft").strip(),
            str(workflow_note or "").strip(),
            str(workflow_by or "").strip(),
            _db.json_dumps(list(na_deliverables or [])),
        ),
    )
    ensure_unit_facts(conn, uid, commit=False)
    if initial_facts:
        update_unit_facts(conn, uid, initial_facts, commit=False, bump_rev=False)
    if commit:
        conn.commit()
    return get_unit(conn, uid) or {}


def get_unit(conn: Any, unit_id: str) -> dict[str, Any] | None:
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_service_units WHERE id = %s", (unit_id,))
    return _hydrate_unit(row)


def list_units(
    conn: Any,
    project_id: str,
    *,
    unit_kind: str | None = None,
    parent_unit_id: str | None = None,
    include_deleted: bool = False,
) -> list[dict[str, Any]]:
    clauses = ["project_id = %s"]
    params: list[Any] = [project_id]
    if not include_deleted:
        clauses.append("deleted_at IS NULL")
    if unit_kind:
        clauses.append("unit_kind = %s")
        params.append(unit_kind)
    if parent_unit_id is not None:
        clauses.append("parent_unit_id = %s")
        params.append(parent_unit_id)
    sql = f"SELECT * FROM v7_service_units WHERE {' AND '.join(clauses)} ORDER BY seq_no, COALESCE(session_no, 0), id"
    rows = _db.fetchall_dict(conn, sql, tuple(params))
    return [_hydrate_unit(r) for r in rows if r is not None]


def soft_delete_unit(conn: Any, unit_id: str, *, commit: bool = True) -> dict[str, Any] | None:
    cur = get_unit(conn, unit_id)
    if cur is None:
        return None
    # 使用微秒精度，确保同秒内先后删除的父小组与独立子节次拥有不同的批次时间戳
    now = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    _db.execute_write(
        conn,
        "UPDATE v7_service_units SET deleted_at = %s, updated_at = %s WHERE id = %s",
        (now, now, unit_id),
    )
    if cur.get("unit_kind") == "group":
        _db.execute_write(
            conn,
            "UPDATE v7_service_units SET deleted_at = %s, updated_at = %s WHERE parent_unit_id = %s AND deleted_at IS NULL",
            (now, now, unit_id),
        )
    if commit:
        conn.commit()
    return get_unit(conn, unit_id)


def restore_unit(conn: Any, unit_id: str, *, commit: bool = True) -> dict[str, Any] | None:
    cur = get_unit(conn, unit_id)
    if cur is None:
        return None
    prev_deleted = cur.get("deleted_at")
    now = _now_iso()
    _db.execute_write(
        conn,
        "UPDATE v7_service_units SET deleted_at = NULL, updated_at = %s WHERE id = %s",
        (now, unit_id),
    )
    if cur.get("unit_kind") == "group" and prev_deleted:
        _db.execute_write(
            conn,
            "UPDATE v7_service_units SET deleted_at = NULL, updated_at = %s WHERE parent_unit_id = %s AND deleted_at = %s",
            (now, unit_id, prev_deleted),
        )
    if commit:
        conn.commit()
    return get_unit(conn, unit_id)


def save_unit_audit_summary(
    conn: Any, unit_id: str, summary: dict[str, Any], *, commit: bool = True
) -> None:
    _db.execute_write(
        conn,
        "UPDATE v7_service_units SET audit_summary_json = %s WHERE id = %s",
        (_db.json_dumps(summary or {}), unit_id),
    )
    if commit:
        conn.commit()


def parse_unit_audit_summary(unit: dict[str, Any] | None) -> dict[str, Any]:
    if not unit:
        return {}
    raw = unit.get("audit_summary_json")
    data = _db.json_loads(raw, {})
    return data if isinstance(data, dict) else {}


def update_unit(
    conn: Any,
    unit_id: str,
    patch: dict[str, Any],
    *,
    commit: bool = True,
) -> dict[str, Any] | None:
    cur = get_unit(conn, unit_id)
    if cur is None:
        return None
    allowed = (
        "indicator_id",
        "parent_unit_id",
        "seq_no",
        "session_no",
        "code",
        "title",
        "case_person_id",
        "case_pseudonym",
        "case_stage",
        "case_owner_id",
        "workflow_stage",
        "workflow_note",
        "workflow_by",
        "workflow_at",
        "na_deliverables",
    )
    def _tx(k: str, v: Any) -> tuple[bool, Any]:
        if k == "na_deliverables":
            return True, _db.json_dumps(list(v or []))
        if k == "seq_no":
            parsed_seq = _to_int(v, None)
            return (parsed_seq is not None), parsed_seq
        if k in ("session_no", "case_person_id", "case_owner_id"):
            return True, _to_int(v, None)
        if k in ("indicator_id", "parent_unit_id", "workflow_at"):
            return True, v
        return True, str(v if v is not None else "").strip()

    if not _dynamic_update(conn, "v7_service_units", {"id": unit_id}, allowed, patch, transform=_tx, commit=commit):
        return cur
    return get_unit(conn, unit_id)


# --------------------------------------------------------------------------
# Unit Facts（仅实质变更递增 facts_rev）
# --------------------------------------------------------------------------

def ensure_unit_facts(conn: Any, unit_id: str, *, commit: bool = True) -> dict[str, Any]:
    existing = _db.fetchone_dict(conn, "SELECT * FROM v7_unit_facts WHERE unit_id = %s", (unit_id,))
    if existing is None:
        if _db.is_sqlite(conn):
            _db.execute_write(
                conn,
                "INSERT OR IGNORE INTO v7_unit_facts (unit_id, facts_rev) VALUES (%s, 1)",
                (unit_id,),
            )
        else:
            _db.execute_write(
                conn,
                "INSERT INTO v7_unit_facts (unit_id, facts_rev) VALUES (%s, 1) "
                "ON CONFLICT (unit_id) DO NOTHING",
                (unit_id,),
            )
        if commit:
            conn.commit()
        existing = _db.fetchone_dict(conn, "SELECT * FROM v7_unit_facts WHERE unit_id = %s", (unit_id,))
    return _hydrate_facts(existing) or {"unit_id": unit_id, "facts_rev": 1}


def get_unit_facts(conn: Any, unit_id: str) -> dict[str, Any] | None:
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_unit_facts WHERE unit_id = %s", (unit_id,))
    return _hydrate_facts(row)


def _normalize_fact_value(key: str, val: Any) -> Any:
    if key in FACT_INT_FIELDS:
        return _to_int(val, None)
    if key in FACT_FLOAT_FIELDS:
        num = _to_float(val, None)
        return round(num, 2) if num is not None else None
    if key in FACT_JSON_FIELDS:
        factory = FACT_JSON_FIELDS[key]
        if isinstance(val, factory):
            return val
        parsed = _db.json_loads(val, None)
        return parsed if isinstance(parsed, factory) else factory()
    return str(val if val is not None else "").strip()


def update_unit_facts(
    conn: Any,
    unit_id: str,
    patch: dict[str, Any],
    *,
    updated_by: str = "",
    commit: bool = True,
    bump_rev: bool = True,
) -> dict[str, Any]:
    """局部更新 `v7_unit_facts`；仅当至少一个实质字段值发生变化时才递增 `facts_rev`。

    返回 `{"facts": <最新事实 dict>, "changed": bool, "changed_fields": [...]}`。
    """
    ensure_unit_facts(conn, unit_id, commit=False)
    if not _db.is_sqlite(conn):
        locked = _db.fetchone_dict(conn, "SELECT * FROM v7_unit_facts WHERE unit_id = %s FOR UPDATE", (unit_id,))
        cur = _hydrate_facts(locked) or {"unit_id": unit_id, "facts_rev": 1}
    else:
        cur = get_unit_facts(conn, unit_id) or {"unit_id": unit_id, "facts_rev": 1}
    changed_fields: list[str] = []
    sets: list[str] = []
    params: list[Any] = []

    all_keys = list(FACT_SCALAR_FIELDS) + list(FACT_JSON_FIELDS.keys())
    for k in all_keys:
        if k not in patch:
            continue
        new_val = _normalize_fact_value(k, patch[k])
        old_val = _normalize_fact_value(k, cur.get(k))
        if new_val != old_val:
            changed_fields.append(k)
            sets.append(f"{k} = %s")
            if k in FACT_JSON_FIELDS:
                params.append(_db.json_dumps(new_val))
            else:
                params.append(new_val)

    if not changed_fields:
        if commit:
            conn.commit()
        return {"facts": cur, "changed": False, "changed_fields": []}

    if bump_rev:
        sets.append("facts_rev = facts_rev + 1")
    if updated_by:
        sets.append("updated_by = %s")
        params.append(str(updated_by).strip())
    sets.append("updated_at = %s")
    params.append(_now_iso())
    params.append(unit_id)

    _db.execute_write(conn, f"UPDATE v7_unit_facts SET {', '.join(sets)} WHERE unit_id = %s", tuple(params))
    if commit:
        conn.commit()
    return {
        "facts": get_unit_facts(conn, unit_id) or cur,
        "changed": True,
        "changed_fields": changed_fields,
    }


# --------------------------------------------------------------------------
# Notes / Expenses / Photo Slots / Deliverables / Participants
# --------------------------------------------------------------------------

def add_unit_note(
    conn: Any,
    unit_id: str,
    content: str,
    *,
    note_id: str | None = None,
    source: str = "web",
    author: str = "",
    audio_asset_id: str | None = None,
    extracted_patch: dict[str, Any] | None = None,
    created_at: str | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    nid = note_id or _db.new_id("not")
    ts = str(created_at or "").strip() or _now_iso()
    _db.execute_write(
        conn,
        """
        INSERT INTO v7_unit_notes (id, unit_id, source, author, content, audio_asset_id, extracted_patch, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            nid,
            unit_id,
            str(source or "web").strip(),
            str(author or "").strip(),
            str(content or "").strip(),
            audio_asset_id,
            _db.json_dumps(dict(extracted_patch or {})),
            ts,
        ),
    )
    if commit:
        conn.commit()
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_unit_notes WHERE id = %s", (nid,))
    if row:
        row["extracted_patch"] = _db.json_loads(row.get("extracted_patch"), {})
    return row or {"id": nid, "unit_id": unit_id, "content": content}


def list_unit_notes(conn: Any, unit_id: str) -> list[dict[str, Any]]:
    rows = _db.fetchall_dict(
        conn,
        "SELECT * FROM v7_unit_notes WHERE unit_id = %s ORDER BY created_at, id",
        (unit_id,),
    )
    for r in rows:
        r["extracted_patch"] = _db.json_loads(r.get("extracted_patch"), {})
    return rows


def add_unit_expense(
    conn: Any,
    unit_id: str,
    item_name: str,
    *,
    expense_id: str | None = None,
    budget_category: str = "活动物资费",
    spec: str = "",
    quantity: float = 1.0,
    unit_price: float = 0.0,
    amount: float = 0.0,
    merchant: str = "",
    invoice_no: str = "",
    invoice_date: str = "",
    invoice_asset_id: str | None = None,
    is_consumable: bool = False,
    sort_order: int = 0,
    commit: bool = True,
) -> dict[str, Any]:
    eid = expense_id or _db.new_id("exp")
    qty = _to_float(quantity, 1.0)
    up = _to_float(unit_price, 0.0)
    amt = _to_float(amount, 0.0)
    _db.execute_write(
        conn,
        """
        INSERT INTO v7_unit_expenses (
            id, unit_id, budget_category, item_name, spec, quantity, unit_price,
            amount, merchant, invoice_no, invoice_date, invoice_asset_id,
            is_consumable, sort_order
        ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            eid,
            unit_id,
            str(budget_category or "活动物资费").strip(),
            str(item_name or "").strip(),
            str(spec or "").strip(),
            float(qty if qty is not None else 1.0),
            float(up if up is not None else 0.0),
            float(amt if amt is not None else 0.0),
            str(merchant or "").strip(),
            str(invoice_no or "").strip(),
            str(invoice_date or "").strip(),
            invoice_asset_id,
            bool(is_consumable) if not _db.is_sqlite(conn) else (1 if is_consumable else 0),
            int(sort_order),
        ),
    )
    if commit:
        conn.commit()
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_unit_expenses WHERE id = %s", (eid,))
    return _hydrate_expense(row) or {"id": eid, "unit_id": unit_id, "item_name": item_name}


def replace_unit_expenses(
    conn: Any,
    unit_id: str,
    items: list[dict[str, Any]],
    *,
    commit: bool = True,
) -> list[dict[str, Any]]:
    _db.execute_write(conn, "DELETE FROM v7_unit_expenses WHERE unit_id = %s", (unit_id,))
    for idx, it in enumerate(items):
        add_unit_expense(
            conn,
            unit_id,
            str(it.get("item_name") or "").strip(),
            expense_id=str(it.get("id") or "").strip() or None,
            budget_category=str(it.get("budget_category") or "活动物资费"),
            spec=str(it.get("spec") or ""),
            quantity=1.0 if it.get("quantity") is None else _to_float(it.get("quantity"), 1.0),
            unit_price=0.0 if it.get("unit_price") is None else _to_float(it.get("unit_price"), 0.0),
            amount=0.0 if it.get("amount") is None else _to_float(it.get("amount"), 0.0),
            merchant=str(it.get("merchant") or ""),
            invoice_no=str(it.get("invoice_no") or ""),
            invoice_date=str(it.get("invoice_date") or ""),
            invoice_asset_id=it.get("invoice_asset_id"),
            is_consumable=_to_bool(it.get("is_consumable"), False),
            sort_order=_to_int(it.get("sort_order"), idx) if it.get("sort_order") is not None else idx,
            commit=False,
        )
    if commit:
        conn.commit()
    return list_unit_expenses(conn, unit_id)


def list_unit_expenses(conn: Any, unit_id: str) -> list[dict[str, Any]]:
    rows = _db.fetchall_dict(
        conn,
        "SELECT * FROM v7_unit_expenses WHERE unit_id = %s ORDER BY sort_order, id",
        (unit_id,),
    )
    return [_hydrate_expense(r) for r in rows if r is not None]


def set_photo_slot(
    conn: Any,
    *,
    unit_id: str,
    asset_id: str,
    slot_seq: int,
    doc_key: str = "brief",
    slot_role: str = "activity",
    caption: str = "",
    matched_items: list[str] | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    existing = _db.fetchone_dict(
        conn,
        """
        SELECT * FROM v7_unit_photo_slots
        WHERE unit_id = %s AND doc_key = %s AND slot_role = %s AND slot_seq = %s
        """,
        (unit_id, doc_key, slot_role, int(slot_seq)),
    )
    items_json = _db.json_dumps(list(matched_items or []))
    if existing:
        _db.execute_write(
            conn,
            """
            UPDATE v7_unit_photo_slots
            SET asset_id = %s, caption = %s, matched_items = %s
            WHERE id = %s
            """,
            (asset_id, str(caption or "").strip(), items_json, existing["id"]),
        )
        sid = existing["id"]
    else:
        sid = _db.new_id("slt")
        _db.execute_write(
            conn,
            """
            INSERT INTO v7_unit_photo_slots (id, unit_id, doc_key, slot_role, slot_seq, asset_id, caption, matched_items)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (sid, unit_id, doc_key, slot_role, int(slot_seq), asset_id, str(caption or "").strip(), items_json),
        )
    if commit:
        conn.commit()
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_unit_photo_slots WHERE id = %s", (sid,))
    if row:
        row["matched_items"] = _db.json_loads(row.get("matched_items"), [])
    return row or {"id": sid}


def list_photo_slots(
    conn: Any,
    unit_id: str,
    *,
    doc_key: str | None = None,
) -> list[dict[str, Any]]:
    if doc_key:
        rows = _db.fetchall_dict(
            conn,
            "SELECT * FROM v7_unit_photo_slots WHERE unit_id = %s AND doc_key = %s ORDER BY slot_role, slot_seq",
            (unit_id, doc_key),
        )
    else:
        rows = _db.fetchall_dict(
            conn,
            "SELECT * FROM v7_unit_photo_slots WHERE unit_id = %s ORDER BY doc_key, slot_role, slot_seq",
            (unit_id,),
        )
    for r in rows:
        r["matched_items"] = _db.json_loads(r.get("matched_items"), [])
    return rows


def get_deliverable(
    conn: Any,
    project_id: str,
    deliverable_key: str,
    *,
    unit_id: str | None = None,
) -> dict[str, Any] | None:
    if unit_id is None:
        row = _db.fetchone_dict(
            conn,
            """
            SELECT * FROM v7_deliverables
            WHERE project_id = %s AND unit_id IS NULL AND deliverable_key = %s
            """,
            (project_id, deliverable_key),
        )
    else:
        row = _db.fetchone_dict(
            conn,
            """
            SELECT * FROM v7_deliverables
            WHERE project_id = %s AND unit_id = %s AND deliverable_key = %s
            """,
            (project_id, unit_id, deliverable_key),
        )
    return _hydrate_deliverable(row)


def upsert_deliverable(
    conn: Any,
    *,
    project_id: str,
    deliverable_key: str,
    unit_id: str | None = None,
    current_asset_id: str | None = None,
    signed_asset_id: str | None = None,
    source: str | None = None,
    based_on_facts_rev: int | None = None,
    facts_snapshot: dict[str, Any] | None = None,
    review_status: str | None = None,
    reviewed_by: str | None = None,
    reviewed_at: str | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """跨 PG/SQLite 幂等创建或更新交付物；换新资产时旧 `current_asset_id` 压入历史链（保留最近 5 条）。"""
    existing = get_deliverable(conn, project_id, deliverable_key, unit_id=unit_id)
    now = _now_iso()

    if existing is None:
        did = _db.new_id("dlv")
        if _db.is_sqlite(conn):
            _db.execute_write(
                conn,
                """
                INSERT INTO v7_deliverables (
                    id, project_id, unit_id, deliverable_key, current_asset_id,
                    signed_asset_id, source, based_on_facts_rev, facts_snapshot,
                    history_asset_ids, review_status, reviewed_by, reviewed_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    did,
                    project_id,
                    unit_id,
                    deliverable_key,
                    current_asset_id,
                    signed_asset_id,
                    source or "generated",
                    based_on_facts_rev,
                    _db.json_dumps(dict(facts_snapshot or {})),
                    _db.json_dumps([]),
                    review_status or "pending",
                    str(reviewed_by or ""),
                    reviewed_at,
                    now,
                ),
            )
        else:
            _db.execute_write(
                conn,
                """
                INSERT INTO v7_deliverables (
                    id, project_id, unit_id, deliverable_key, current_asset_id,
                    signed_asset_id, source, based_on_facts_rev, facts_snapshot,
                    history_asset_ids, review_status, reviewed_by, reviewed_at, updated_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (project_id, COALESCE(unit_id, ''), deliverable_key) DO UPDATE SET
                    current_asset_id = COALESCE(EXCLUDED.current_asset_id, v7_deliverables.current_asset_id),
                    signed_asset_id = COALESCE(EXCLUDED.signed_asset_id, v7_deliverables.signed_asset_id),
                    source = CASE
                        WHEN CAST(%s AS TEXT) IS NOT NULL THEN EXCLUDED.source
                        ELSE v7_deliverables.source
                    END,
                    based_on_facts_rev = COALESCE(EXCLUDED.based_on_facts_rev, v7_deliverables.based_on_facts_rev),
                    facts_snapshot = CASE WHEN EXCLUDED.facts_snapshot = '{}'::jsonb THEN v7_deliverables.facts_snapshot ELSE EXCLUDED.facts_snapshot END,
                    history_asset_ids = CASE
                        WHEN EXCLUDED.current_asset_id IS NOT NULL
                             AND v7_deliverables.current_asset_id IS NOT NULL
                             AND v7_deliverables.current_asset_id <> EXCLUDED.current_asset_id
                        THEN jsonb_build_array(v7_deliverables.current_asset_id) || COALESCE(v7_deliverables.history_asset_ids, '[]'::jsonb)
                        ELSE v7_deliverables.history_asset_ids
                    END,
                    review_status = CASE
                        WHEN CAST(%s AS TEXT) IS NOT NULL THEN EXCLUDED.review_status
                        ELSE v7_deliverables.review_status
                    END,
                    reviewed_by = CASE WHEN EXCLUDED.reviewed_by = '' THEN v7_deliverables.reviewed_by ELSE EXCLUDED.reviewed_by END,
                    reviewed_at = COALESCE(EXCLUDED.reviewed_at, v7_deliverables.reviewed_at),
                    updated_at = EXCLUDED.updated_at
                """,
                (
                    did,
                    project_id,
                    unit_id,
                    deliverable_key,
                    current_asset_id,
                    signed_asset_id,
                    source or "generated",
                    based_on_facts_rev,
                    _db.json_dumps(dict(facts_snapshot or {})),
                    _db.json_dumps([]),
                    review_status or "pending",
                    str(reviewed_by or ""),
                    reviewed_at,
                    now,
                    source,
                    review_status,
                ),
            )
    else:
        did = existing["id"]
        history = list(existing.get("history_asset_ids") or [])
        old_asset = existing.get("current_asset_id")
        new_asset = old_asset if current_asset_id is None else current_asset_id
        if current_asset_id is not None and old_asset and old_asset != current_asset_id:
            if not history or history[0] != old_asset:
                history.insert(0, old_asset)
            history = history[:HISTORY_LIMIT]

        _db.execute_write(
            conn,
            """
            UPDATE v7_deliverables
            SET current_asset_id = %s,
                signed_asset_id = %s,
                source = %s,
                based_on_facts_rev = %s,
                facts_snapshot = %s,
                history_asset_ids = %s,
                review_status = %s,
                reviewed_by = %s,
                reviewed_at = %s,
                updated_at = %s
            WHERE id = %s
            """,
            (
                new_asset,
                existing.get("signed_asset_id") if signed_asset_id is None else signed_asset_id,
                existing.get("source") if source is None else source,
                existing.get("based_on_facts_rev") if based_on_facts_rev is None else based_on_facts_rev,
                _db.json_dumps(
                    existing.get("facts_snapshot") if facts_snapshot is None else dict(facts_snapshot)
                ),
                _db.json_dumps(history),
                existing.get("review_status") if review_status is None else review_status,
                existing.get("reviewed_by") if reviewed_by is None else str(reviewed_by),
                existing.get("reviewed_at") if reviewed_at is None else reviewed_at,
                now,
                did,
            ),
        )
    if commit:
        conn.commit()
    return get_deliverable(conn, project_id, deliverable_key, unit_id=unit_id) or {"id": did}


def list_deliverables(
    conn: Any,
    project_id: str,
    *,
    unit_id: str | None = None,
    project_level_only: bool = False,
) -> list[dict[str, Any]]:
    if project_level_only:
        rows = _db.fetchall_dict(
            conn,
            "SELECT * FROM v7_deliverables WHERE project_id = %s AND unit_id IS NULL ORDER BY deliverable_key",
            (project_id,),
        )
    elif unit_id is not None:
        rows = _db.fetchall_dict(
            conn,
            "SELECT * FROM v7_deliverables WHERE project_id = %s AND unit_id = %s ORDER BY deliverable_key",
            (project_id, unit_id),
        )
    else:
        rows = _db.fetchall_dict(
            conn,
            "SELECT * FROM v7_deliverables WHERE project_id = %s ORDER BY unit_id, deliverable_key",
            (project_id,),
        )
    return [_hydrate_deliverable(r) for r in rows if r is not None]


def upsert_participant(
    conn: Any,
    unit_id: str,
    person_id: int,
    *,
    role: str = "participant",
    attended: bool = True,
    note: str = "",
    commit: bool = True,
) -> dict[str, Any]:
    att_val = bool(attended) if not _db.is_sqlite(conn) else (1 if attended else 0)
    existing = _db.fetchone_dict(
        conn,
        "SELECT * FROM v7_unit_participants WHERE unit_id = %s AND person_id = %s",
        (unit_id, int(person_id)),
    )
    if existing:
        _db.execute_write(
            conn,
            "UPDATE v7_unit_participants SET role = %s, attended = %s, note = %s WHERE unit_id = %s AND person_id = %s",
            (str(role or "participant").strip(), att_val, str(note or "").strip(), unit_id, int(person_id)),
        )
    else:
        _db.execute_write(
            conn,
            """
            INSERT INTO v7_unit_participants (unit_id, person_id, role, attended, note)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (unit_id, int(person_id), str(role or "participant").strip(), att_val, str(note or "").strip()),
        )
    if commit:
        conn.commit()
    row = _db.fetchone_dict(
        conn,
        "SELECT * FROM v7_unit_participants WHERE unit_id = %s AND person_id = %s",
        (unit_id, int(person_id)),
    )
    if row:
        row["attended"] = _to_bool(row.get("attended"), True)
    return row or {"unit_id": unit_id, "person_id": int(person_id)}


def list_participants(conn: Any, unit_id: str) -> list[dict[str, Any]]:
    rows = _db.fetchall_dict(
        conn,
        "SELECT * FROM v7_unit_participants WHERE unit_id = %s ORDER BY created_at, person_id",
        (unit_id,),
    )
    for r in rows:
        r["attended"] = _to_bool(r.get("attended"), True)
    return rows


def delete_unit_note(conn: Any, unit_id: str, note_id: str, *, commit: bool = True) -> bool:
    rc = _db.execute_write(
        conn,
        "DELETE FROM v7_unit_notes WHERE id = %s AND unit_id = %s",
        (note_id, unit_id),
    )
    deleted = int(rc or 0) > 0
    if commit:
        conn.commit()
    return deleted


def delete_unit_participant(conn: Any, unit_id: str, person_id: int, *, commit: bool = True) -> bool:
    rc = _db.execute_write(
        conn,
        "DELETE FROM v7_unit_participants WHERE unit_id = %s AND person_id = %s",
        (unit_id, int(person_id)),
    )
    deleted = int(rc or 0) > 0
    if commit:
        conn.commit()
    return deleted


# --------------------------------------------------------------------------
# Review Comments（督导审阅轨迹，不再被 workflow_note 覆盖）
# --------------------------------------------------------------------------

def add_review_comment(
    conn: Any,
    unit_id: str,
    content: str,
    *,
    author_id: int | None = None,
    author_name: str = "",
    action: str = "comment",
    deliverable_key: str = "",
    commit: bool = True,
) -> dict[str, Any]:
    cid = _db.new_id("rvc")
    now = _now_iso()
    _db.execute_write(
        conn,
        """
        INSERT INTO v7_review_comments (id, unit_id, deliverable_key, author_id, author_name, action, content, created_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (cid, unit_id, str(deliverable_key or "").strip(), author_id, str(author_name or "").strip(), str(action or "comment").strip(), str(content or "").strip(), now),
    )
    if commit:
        conn.commit()
    return _db.fetchone_dict(conn, "SELECT * FROM v7_review_comments WHERE id = %s", (cid,)) or {"id": cid}


def list_review_comments(conn: Any, unit_id: str) -> list[dict[str, Any]]:
    return _db.fetchall_dict(
        conn,
        "SELECT * FROM v7_review_comments WHERE unit_id = %s ORDER BY created_at DESC, id DESC",
        (unit_id,),
    )


# --------------------------------------------------------------------------
# Project-level non-activity expenses & reimbursement status（薪酬/管理费/税费/办公费等）
# --------------------------------------------------------------------------

_REIMBURSEMENT_STATUSES = {"unclaimed", "submitted", "paid"}


def _norm_reimb_status(val: Any) -> str:
    s = str(val or "unclaimed").strip().lower()
    return s if s in _REIMBURSEMENT_STATUSES else "unclaimed"


def list_project_expenses(conn: Any, project_id: str) -> list[dict[str, Any]]:
    rows = _db.fetchall_dict(
        conn,
        "SELECT * FROM v7_project_expenses WHERE project_id = %s ORDER BY incurred_date DESC, created_at DESC",
        (project_id,),
    )
    for r in rows:
        r["amount"] = round(float(r.get("amount") or 0.0), 2)
        r["reimbursement_status"] = _norm_reimb_status(r.get("reimbursement_status"))
    return rows


def create_project_expense(
    conn: Any,
    project_id: str,
    item_name: str,
    *,
    budget_category: str = "",
    amount: float = 0.0,
    incurred_date: str = "",
    reimbursement_status: str = "unclaimed",
    note: str = "",
    invoice_asset_id: str | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    eid = _db.new_id("pexp")
    now = _now_iso()
    _db.execute_write(
        conn,
        """
        INSERT INTO v7_project_expenses
            (id, project_id, item_name, budget_category, amount, incurred_date, reimbursement_status, note, invoice_asset_id, created_at, updated_at)
        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
        """,
        (
            eid,
            project_id,
            str(item_name or "").strip(),
            str(budget_category or "").strip(),
            round(float(amount or 0.0), 2),
            str(incurred_date or "").strip(),
            _norm_reimb_status(reimbursement_status),
            str(note or "").strip(),
            invoice_asset_id,
            now,
            now,
        ),
    )
    if commit:
        conn.commit()
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_project_expenses WHERE id = %s", (eid,))
    if row:
        row["amount"] = round(float(row.get("amount") or 0.0), 2)
    return row or {"id": eid}


def update_project_expense(
    conn: Any,
    project_id: str,
    expense_id: str,
    patch: dict[str, Any],
    *,
    commit: bool = True,
) -> dict[str, Any] | None:
    cur = _db.fetchone_dict(
        conn,
        "SELECT * FROM v7_project_expenses WHERE id = %s AND project_id = %s",
        (expense_id, project_id),
    )
    if cur is None:
        return None
    def _tx(k: str, v: Any) -> tuple[bool, Any]:
        if k == "amount":
            num = _to_float(v, None)
            if num is None:
                raise ValueError(f"非法的支出金额：{v!r}")
            return True, round(num, 2)
        if k == "reimbursement_status":
            return True, _norm_reimb_status(v)
        return True, (str(v).strip() if k != "invoice_asset_id" else v)

    allowed = ("item_name", "budget_category", "incurred_date", "note", "invoice_asset_id", "amount", "reimbursement_status")
    if not _dynamic_update(conn, "v7_project_expenses", {"id": expense_id, "project_id": project_id}, allowed, patch, transform=_tx, skip_none=True, commit=commit):
        return cur
    row = _db.fetchone_dict(conn, "SELECT * FROM v7_project_expenses WHERE id = %s", (expense_id,))
    if row:
        row["amount"] = round(float(row.get("amount") or 0.0), 2)
    return row


def delete_project_expense(
    conn: Any, project_id: str, expense_id: str, *, commit: bool = True
) -> bool:
    rc = _db.execute_write(
        conn,
        "DELETE FROM v7_project_expenses WHERE id = %s AND project_id = %s",
        (expense_id, project_id),
    )
    deleted = int(rc or 0) > 0
    if commit:
        conn.commit()
    return deleted


def update_unit_expense_status(
    conn: Any,
    project_id: str,
    expense_id: str,
    reimbursement_status: str,
    *,
    commit: bool = True,
) -> dict[str, Any] | None:
    row = _db.fetchone_dict(
        conn,
        """
        SELECT e.id FROM v7_unit_expenses e
        JOIN v7_service_units u ON u.id = e.unit_id
        WHERE e.id = %s AND u.project_id = %s
        """,
        (expense_id, project_id),
    )
    if row is None:
        return None
    st = _norm_reimb_status(reimbursement_status)
    _db.execute_write(
        conn,
        "UPDATE v7_unit_expenses SET reimbursement_status = %s WHERE id = %s",
        (st, expense_id),
    )
    if commit:
        conn.commit()
    updated = _db.fetchone_dict(conn, "SELECT * FROM v7_unit_expenses WHERE id = %s", (expense_id,))
    return _hydrate_expense(updated)
