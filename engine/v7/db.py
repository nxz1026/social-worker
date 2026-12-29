"""v7 数据库轻量适配层：兼容 PostgreSQL（psycopg）与单元测试内存 SQLite。

统一使用带前缀 TEXT ID（如 prj_/bgt_/ind_/unt_/ast_/dlv_），并封装 JSON 编解码、
占位符转换（%s <-> ?）以及从 `migrations/011` + `012` 自动转换建 SQLite 表的能力。
"""
from __future__ import annotations

import json
import re
import sqlite3
import uuid
from pathlib import Path
from typing import Any, Iterable

_REPO_ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_MIGRATIONS_DIR = _REPO_ROOT / "migrations"
V7_MIGRATION_FILES = (
    "011_v7_domain_core.sql",
    "012_v7_assets_inbox_and_audit.sql",
)


def new_id(prefix: str) -> str:
    """生成可读的带前缀唯一标识，如 `prj_a1b2c3d4e5f6`。"""
    p = str(prefix or "id").strip("_")
    return f"{p}_{uuid.uuid4().hex[:12]}"


def is_sqlite(conn: Any) -> bool:
    """判断连接对象是否为 sqlite3.Connection。"""
    return isinstance(conn, sqlite3.Connection)


def json_dumps(val: Any) -> str:
    """稳定序列化 JSON（保留中文，不转义 ASCII）。"""
    return json.dumps(val, ensure_ascii=False)


def json_loads(val: Any, default: Any = None) -> Any:
    """安全反序列化 JSON；已为 dict/list 时直接返回。"""
    if val is None:
        return default
    if isinstance(val, (dict, list)):
        return val
    if isinstance(val, (bytes, bytearray)):
        val = val.decode("utf-8", "ignore")
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return default
        try:
            return json.loads(s)
        except json.JSONDecodeError:
            return default
    return default


def adapt_sql(sql: str, sqlite: bool) -> str:
    """将标准 PG 风格 SQL（%s / ::jsonb / now()）适配到 SQLite 执行。"""
    if not sqlite:
        return sql
    out = sql
    out = re.sub(r"::jsonb\b", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bnow\(\)", "CURRENT_TIMESTAMP", out, flags=re.IGNORECASE)
    out = out.replace("%s", "?")
    return out


def execute(conn: Any, sql: str, params: Iterable[Any] = ()) -> Any:
    """在 PG 或 SQLite 连接上执行单条 SQL 并返回 cursor。"""
    sqlite = is_sqlite(conn)
    adapted = adapt_sql(sql, sqlite)
    p = tuple(params) if not isinstance(params, tuple) else params
    cur = conn.cursor()
    cur.execute(adapted, p)
    return cur


def execute_write(conn: Any, sql: str, params: Iterable[Any] = ()) -> int:
    """执行写 SQL 并自动关闭游标，返回受影响行数（避免 psycopg 游标泄漏）。"""
    sqlite = is_sqlite(conn)
    adapted = adapt_sql(sql, sqlite)
    p = tuple(params) if not isinstance(params, tuple) else params
    cur = conn.cursor()
    try:
        cur.execute(adapted, p)
        return int(getattr(cur, "rowcount", 0) or 0)
    finally:
        try:
            cur.close()
        except Exception:
            pass


def fetchone_dict(conn: Any, sql: str, params: Iterable[Any] = ()) -> dict[str, Any] | None:
    """执行查询并以 dict 返回首行，无结果返回 None。"""
    cur = execute(conn, sql, params)
    try:
        row = cur.fetchone()
        if row is None:
            return None
        cols = [d[0] for d in (cur.description or ())]
        return dict(zip(cols, row))
    finally:
        if not is_sqlite(conn):
            try:
                cur.close()
            except Exception:
                pass


def fetchall_dict(conn: Any, sql: str, params: Iterable[Any] = ()) -> list[dict[str, Any]]:
    """执行查询并以 dict 列表返回全部行。"""
    cur = execute(conn, sql, params)
    try:
        rows = cur.fetchall()
        cols = [d[0] for d in (cur.description or ())]
        return [dict(zip(cols, r)) for r in rows]
    finally:
        if not is_sqlite(conn):
            try:
                cur.close()
            except Exception:
                pass


def convert_pg_ddl_to_sqlite(sql: str) -> str:
    """将 011/012 PostgreSQL DDL 转换为 SQLite 兼容 DDL。"""
    # 先移除单行 SQL 注释，避免注释里的关键字干扰正则
    lines = []
    for line in sql.splitlines():
        stripped = line.lstrip()
        if stripped.startswith("--"):
            continue
        lines.append(line)
    out = "\n".join(lines)
    out = re.sub(r"'\{\}'::jsonb", "'{}'", out, flags=re.IGNORECASE)
    out = re.sub(r"'\[\]'::jsonb", "'[]'", out, flags=re.IGNORECASE)
    out = re.sub(r"::jsonb\b", "", out, flags=re.IGNORECASE)
    out = re.sub(r"\bJSONB\b", "TEXT", out, flags=re.IGNORECASE)
    out = re.sub(r"\bTIMESTAMPTZ\b", "TEXT", out, flags=re.IGNORECASE)
    out = re.sub(r"\bBIGINT\b", "INTEGER", out, flags=re.IGNORECASE)
    out = re.sub(r"\bnow\(\)", "CURRENT_TIMESTAMP", out, flags=re.IGNORECASE)
    out = re.sub(r"\bDEFAULT\s+FALSE\b", "DEFAULT 0", out, flags=re.IGNORECASE)
    out = re.sub(r"\bDEFAULT\s+TRUE\b", "DEFAULT 1", out, flags=re.IGNORECASE)
    out = re.sub(r"\bBOOLEAN\b", "INTEGER", out, flags=re.IGNORECASE)
    return out


def init_sqlite_v7(
    conn: sqlite3.Connection,
    migrations_dir: Path | str | None = None,
) -> None:
    """在 SQLite 连接上从正式 migrations/011+012 建出全部 v7 表（并补建依赖桩表）。"""
    mdir = Path(migrations_dir) if migrations_dir is not None else DEFAULT_MIGRATIONS_DIR
    conn.execute("PRAGMA foreign_keys = ON")
    # 依赖桩表：与 migrations/006_people.sql 和既有 user_projects 保持最小兼容
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS people (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL DEFAULT ''
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS user_projects (
            user_id INTEGER NOT NULL,
            project TEXT NOT NULL,
            access TEXT NOT NULL DEFAULT 'read',
            PRIMARY KEY (user_id, project)
        )
        """
    )
    for fname in V7_MIGRATION_FILES:
        path = mdir / fname
        if not path.is_file():
            raise FileNotFoundError(f"缺少 v7 迁移文件：{path}")
        ddl = convert_pg_ddl_to_sqlite(path.read_text(encoding="utf-8"))
        conn.executescript(ddl)
    # Wave 2 schema extensions (SQLite-compatible idempotent DDL)
    for stmt in (
        "ALTER TABLE v7_projects ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
        "ALTER TABLE v7_service_units ADD COLUMN deleted_at TEXT",
        "ALTER TABLE v7_service_units ADD COLUMN audit_summary_json TEXT NOT NULL DEFAULT '{}'",
        "ALTER TABLE v7_service_units ADD COLUMN case_stage TEXT NOT NULL DEFAULT ''",
        "ALTER TABLE v7_service_units ADD COLUMN case_owner_id INTEGER",
        "ALTER TABLE v7_unit_expenses ADD COLUMN reimbursement_status TEXT NOT NULL DEFAULT 'unclaimed'",
    ):
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS v7_review_comments (
            id              TEXT PRIMARY KEY,
            unit_id         TEXT NOT NULL REFERENCES v7_service_units(id) ON DELETE CASCADE,
            deliverable_key TEXT NOT NULL DEFAULT '',
            author_id       INTEGER,
            author_name     TEXT NOT NULL DEFAULT '',
            action          TEXT NOT NULL DEFAULT 'comment',
            content         TEXT NOT NULL,
            created_at      TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_v7_review_comments_unit ON v7_review_comments(unit_id, created_at);
        CREATE TABLE IF NOT EXISTS v7_project_expenses (
            id                   TEXT PRIMARY KEY,
            project_id           TEXT NOT NULL REFERENCES v7_projects(id) ON DELETE CASCADE,
            item_name            TEXT NOT NULL,
            budget_category      TEXT NOT NULL DEFAULT '',
            amount               REAL NOT NULL DEFAULT 0,
            incurred_date        TEXT NOT NULL DEFAULT '',
            reimbursement_status TEXT NOT NULL DEFAULT 'unclaimed',
            note                 TEXT NOT NULL DEFAULT '',
            invoice_asset_id     TEXT,
            created_at           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at           TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_v7_project_expenses_proj ON v7_project_expenses(project_id, incurred_date);
        CREATE TABLE IF NOT EXISTS kb_documents (
            id           TEXT PRIMARY KEY,
            title        TEXT NOT NULL,
            category     TEXT NOT NULL DEFAULT '政策法规',
            source_kind  TEXT NOT NULL DEFAULT 'shared',
            project_id   TEXT,
            unit_id      TEXT,
            asset_id     TEXT,
            filename     TEXT NOT NULL DEFAULT '',
            content_text TEXT NOT NULL DEFAULT '',
            summary      TEXT NOT NULL DEFAULT '',
            uploaded_by  TEXT NOT NULL DEFAULT '',
            created_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at   TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        );
        CREATE INDEX IF NOT EXISTS idx_kb_documents_kind_cat ON kb_documents(source_kind, category);
        """
    )
    conn.commit()
