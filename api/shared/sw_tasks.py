"""异步后台任务队列（支持 PostgreSQL 主库与 SQLite 本地/测试双后端）。

供 /api/sw/run 与 captions 等长耗时接口使用：
- 生产环境（PG DSN 且未显式指定 SOCIALWORK_TASKS_DB）：持久化至 PostgreSQL `sw_tasks` 表；
- 测试/单机回退：持久化至 SQLite（`SOCIALWORK_TASKS_DB` 或 `state/sw_tasks.sqlite3`）；
- 支持启动孤儿任务回收（recover_orphaned_tasks）、进度上报（update_task_progress）与超时判定。
"""
from __future__ import annotations

import json
import logging
import os
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("socialwork.tasks")

_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sw-task")
_LOCK = threading.Lock()
_CONN: sqlite3.Connection | None = None
_CONN_PATH: str | None = None
_PG_TABLE_READY_DSNS: set[str] = set()
_MAX_TASKS = 500
_DEFAULT_TIMEOUT_SECONDS = float(os.environ.get("SOCIALWORK_TASK_TIMEOUT_SECONDS") or "300")


def _pg_dsn() -> str | None:
    """当未显式指定 SQLite 路径且配置了有效 PG DSN 时返回 PG DSN。"""
    if (os.environ.get("SOCIALWORK_TASKS_DB") or "").strip():
        return None
    try:
        from api.db import is_postgres_dsn
        from api.settings import SETTINGS

        dsn = SETTINGS.db_dsn
        return dsn if is_postgres_dsn(dsn) else None
    except Exception:
        return None


def _db_path() -> str:
    env = (os.environ.get("SOCIALWORK_TASKS_DB") or "").strip()
    if env:
        return env
    try:
        from api.settings import SETTINGS

        p = Path(SETTINGS.root) / "state" / "sw_tasks.sqlite3"
        p.parent.mkdir(parents=True, exist_ok=True)
        return str(p)
    except Exception:
        return ":memory:"


def _ensure_sqlite_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sw_tasks (
            task_id TEXT PRIMARY KEY,
            owner_user_id INTEGER,
            status TEXT NOT NULL,
            stage TEXT NOT NULL DEFAULT '',
            percent INTEGER NOT NULL DEFAULT 0,
            result_json TEXT,
            error TEXT,
            timeout_seconds REAL NOT NULL DEFAULT 300,
            created_at REAL NOT NULL,
            updated_at REAL NOT NULL
        )
        """
    )
    cols = {row[1] for row in conn.execute("PRAGMA table_info(sw_tasks)").fetchall()}
    if "stage" not in cols:
        conn.execute("ALTER TABLE sw_tasks ADD COLUMN stage TEXT NOT NULL DEFAULT ''")
    if "percent" not in cols:
        conn.execute("ALTER TABLE sw_tasks ADD COLUMN percent INTEGER NOT NULL DEFAULT 0")
    if "timeout_seconds" not in cols:
        conn.execute("ALTER TABLE sw_tasks ADD COLUMN timeout_seconds REAL NOT NULL DEFAULT 300")
    conn.commit()


def _conn_locked() -> sqlite3.Connection:
    global _CONN, _CONN_PATH
    path = _db_path()
    if _CONN is None or _CONN_PATH != path:
        if _CONN is not None:
            try:
                _CONN.close()
            except Exception:
                pass
        try:
            _CONN = sqlite3.connect(path, check_same_thread=False)
        except sqlite3.Error:
            _CONN = sqlite3.connect(":memory:", check_same_thread=False)
        _CONN_PATH = path
        _ensure_sqlite_schema(_CONN)
    return _CONN


def _ensure_pg_table(dsn: str, conn) -> None:
    if dsn in _PG_TABLE_READY_DSNS:
        return
    with conn.cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS sw_tasks (
                task_id TEXT PRIMARY KEY,
                owner_user_id INTEGER,
                status TEXT NOT NULL,
                stage TEXT NOT NULL DEFAULT '',
                percent INTEGER NOT NULL DEFAULT 0,
                result_json TEXT,
                error TEXT,
                timeout_seconds DOUBLE PRECISION NOT NULL DEFAULT 300,
                created_at DOUBLE PRECISION NOT NULL,
                updated_at DOUBLE PRECISION NOT NULL
            )
            """
        )
    conn.commit()
    _PG_TABLE_READY_DSNS.add(dsn)


def _prune_sqlite_locked(conn: sqlite3.Connection) -> None:
    total = conn.execute("SELECT COUNT(*) FROM sw_tasks").fetchone()[0]
    if total <= _MAX_TASKS:
        return
    conn.execute(
        """
        DELETE FROM sw_tasks
        WHERE task_id IN (
            SELECT task_id FROM sw_tasks
            ORDER BY created_at ASC
            LIMIT ?
        )
        """,
        (total - _MAX_TASKS,),
    )


def _prune_pg(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM sw_tasks")
        total = cur.fetchone()[0]
        if total <= _MAX_TASKS:
            return
        cur.execute(
            """
            DELETE FROM sw_tasks
            WHERE task_id IN (
                SELECT task_id FROM sw_tasks
                ORDER BY created_at ASC
                LIMIT %s
            )
            """,
            (total - _MAX_TASKS,),
        )


def _insert_task(
    task_id: str,
    owner_user_id: int | None,
    timeout_seconds: float,
    now: float,
) -> None:
    dsn = _pg_dsn()
    if dsn:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_table(dsn, conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO sw_tasks
                        (task_id, owner_user_id, status, stage, percent, result_json, error,
                         timeout_seconds, created_at, updated_at)
                    VALUES (%s, %s, 'pending', '排队中', 0, NULL, NULL, %s, %s, %s)
                    """,
                    (task_id, owner_user_id, timeout_seconds, now, now),
                )
            _prune_pg(conn)
            conn.commit()
        return

    with _LOCK:
        conn = _conn_locked()
        conn.execute(
            """
            INSERT INTO sw_tasks
                (task_id, owner_user_id, status, stage, percent, result_json, error,
                 timeout_seconds, created_at, updated_at)
            VALUES (?, ?, 'pending', '排队中', 0, NULL, NULL, ?, ?, ?)
            """,
            (task_id, owner_user_id, timeout_seconds, now, now),
        )
        _prune_sqlite_locked(conn)
        conn.commit()


def _mark_running(task_id: str, now: float) -> None:
    dsn = _pg_dsn()
    if dsn:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_table(dsn, conn)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sw_tasks SET status='running', stage='执行中', percent=10, updated_at=%s "
                    "WHERE task_id=%s AND status='pending'",
                    (now, task_id),
                )
            conn.commit()
        return

    with _LOCK:
        conn = _conn_locked()
        conn.execute(
            "UPDATE sw_tasks SET status='running', stage='执行中', percent=10, updated_at=? "
            "WHERE task_id=? AND status='pending'",
            (now, task_id),
        )
        conn.commit()


def _mark_done(task_id: str, payload: str, now: float) -> None:
    dsn = _pg_dsn()
    if dsn:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_table(dsn, conn)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sw_tasks SET status='done', stage='已完成', percent=100, "
                    "result_json=%s, error=NULL, updated_at=%s "
                    "WHERE task_id=%s AND status IN ('pending', 'running')",
                    (payload, now, task_id),
                )
            conn.commit()
        return

    with _LOCK:
        conn = _conn_locked()
        conn.execute(
            "UPDATE sw_tasks SET status='done', stage='已完成', percent=100, "
            "result_json=?, error=NULL, updated_at=? "
            "WHERE task_id=? AND status IN ('pending', 'running')",
            (payload, now, task_id),
        )
        conn.commit()


def _mark_failed(task_id: str, err_msg: str, now: float) -> None:
    dsn = _pg_dsn()
    if dsn:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_table(dsn, conn)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sw_tasks SET status='failed', stage='失败', error=%s, updated_at=%s "
                    "WHERE task_id=%s AND status IN ('pending', 'running')",
                    (err_msg, now, task_id),
                )
            conn.commit()
        return

    with _LOCK:
        conn = _conn_locked()
        conn.execute(
            "UPDATE sw_tasks SET status='failed', stage='失败', error=?, updated_at=? "
            "WHERE task_id=? AND status IN ('pending', 'running')",
            (err_msg, now, task_id),
        )
        conn.commit()


def update_task_progress(task_id: str, stage: str, percent: int) -> None:
    """更新运行中任务的阶段说明与进度百分比（0–100）。"""
    pct = max(0, min(100, int(percent)))
    now = time.time()
    dsn = _pg_dsn()
    if dsn:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_table(dsn, conn)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sw_tasks SET stage=%s, percent=%s, updated_at=%s "
                    "WHERE task_id=%s AND status IN ('pending', 'running')",
                    (str(stage), pct, now, task_id),
                )
            conn.commit()
        return

    with _LOCK:
        conn = _conn_locked()
        conn.execute(
            "UPDATE sw_tasks SET stage=?, percent=?, updated_at=? "
            "WHERE task_id=? AND status IN ('pending', 'running')",
            (str(stage), pct, now, task_id),
        )
        conn.commit()


def recover_orphaned_tasks(reason: str = "服务重启，任务已中断") -> int:
    """启动时回收上次进程重启前遗留的 pending/running 孤儿任务。"""
    now = time.time()
    dsn = _pg_dsn()
    if dsn:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_table(dsn, conn)
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE sw_tasks SET status='failed', stage='已中断', error=%s, updated_at=%s "
                    "WHERE status IN ('pending', 'running')",
                    (reason, now),
                )
                count = cur.rowcount or 0
            conn.commit()
        if count:
            log.warning("启动回收孤儿异步任务 %d 条：%s", count, reason)
        return count

    with _LOCK:
        conn = _conn_locked()
        cur = conn.execute(
            "UPDATE sw_tasks SET status='failed', stage='已中断', error=?, updated_at=? "
            "WHERE status IN ('pending', 'running')",
            (reason, now),
        )
        count = cur.rowcount or 0
        conn.commit()
    if count:
        log.warning("启动回收孤儿异步任务 %d 条：%s", count, reason)
    return count


def submit_task(
    fn: Callable[..., Any],
    *args: Any,
    owner_user_id: int | None = None,
    timeout_seconds: float | None = None,
    **kwargs: Any,
) -> str:
    """提交后台任务，立即返回 task_id。"""
    task_id = uuid.uuid4().hex[:12]
    now = time.time()
    timeout = float(timeout_seconds if timeout_seconds is not None else _DEFAULT_TIMEOUT_SECONDS)
    _insert_task(task_id, owner_user_id, timeout, now)

    def _runner() -> None:
        _mark_running(task_id, time.time())
        try:
            res = fn(*args, **kwargs)
            payload = json.dumps(res, ensure_ascii=False, default=str)
            _mark_done(task_id, payload, time.time())
        except Exception as exc:
            err_msg = getattr(exc, "detail", None) or getattr(exc, "message", None) or str(exc)
            _mark_failed(task_id, str(err_msg), time.time())
            from engine.alert import emit_alert

            emit_alert("sw_task_failed", f"异步后台任务失败（task_id={task_id}）", str(err_msg), level="error")

    _EXECUTOR.submit(_runner)
    return task_id


def get_task(task_id: str) -> dict[str, Any] | None:
    """查询任务状态，不存在返回 None；若运行超时则自动收敛为 failed。"""
    dsn = _pg_dsn()
    if dsn:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            _ensure_pg_table(dsn, conn)
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT task_id, owner_user_id, status, stage, percent,
                           result_json, error, timeout_seconds, created_at, updated_at
                    FROM sw_tasks WHERE task_id=%s
                    """,
                    (task_id,),
                )
                row = cur.fetchone()
    else:
        with _LOCK:
            conn = _conn_locked()
            row = conn.execute(
                """
                SELECT task_id, owner_user_id, status, stage, percent,
                       result_json, error, timeout_seconds, created_at, updated_at
                FROM sw_tasks WHERE task_id=?
                """,
                (task_id,),
            ).fetchone()

    if row is None:
        return None

    status = row[2]
    stage = row[3] or ""
    percent = int(row[4] or 0)
    result_raw = row[5]
    error = row[6]
    timeout_sec = float(row[7] or _DEFAULT_TIMEOUT_SECONDS)
    created_at = float(row[8])
    updated_at = float(row[9])

    now = time.time()
    if status in ("pending", "running") and timeout_sec > 0 and (now - updated_at) > timeout_sec:
        err_msg = f"任务执行超时（超过 {int(timeout_sec)} 秒）"
        _mark_failed(task_id, err_msg, now)
        status = "failed"
        stage = "失败"
        error = err_msg
        updated_at = now

    res = json.loads(result_raw) if result_raw else None
    return {
        "task_id": row[0],
        "owner_user_id": row[1],
        "status": status,
        "stage": stage,
        "percent": percent,
        "result": res,
        "error": error,
        "created_at": created_at,
        "updated_at": updated_at,
    }
