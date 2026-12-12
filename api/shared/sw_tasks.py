"""轻量级异步任务队列（SQLite 持久化），供 /api/sw/run 与 captions 等长耗时接口使用。"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sw-task")
_LOCK = threading.Lock()
_CONN: sqlite3.Connection | None = None
_MAX_TASKS = 500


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


def _conn_locked() -> sqlite3.Connection:
    global _CONN
    if _CONN is None:
        path = _db_path()
        try:
            _CONN = sqlite3.connect(path, check_same_thread=False)
        except sqlite3.Error:
            _CONN = sqlite3.connect(":memory:", check_same_thread=False)
        _CONN.execute(
            """
            CREATE TABLE IF NOT EXISTS sw_tasks (
                task_id TEXT PRIMARY KEY,
                owner_user_id INTEGER,
                status TEXT NOT NULL,
                result_json TEXT,
                error TEXT,
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            )
            """
        )
        _CONN.commit()
    return _CONN


def _prune_locked(conn: sqlite3.Connection) -> None:
    cur = conn.execute("SELECT COUNT(*) FROM sw_tasks")
    total = cur.fetchone()[0]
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


def submit_task(
    fn: Callable[..., Any],
    *args: Any,
    owner_user_id: int | None = None,
    **kwargs: Any,
) -> str:
    """提交后台任务，立即返回 task_id。"""
    task_id = uuid.uuid4().hex[:12]
    now = time.time()
    with _LOCK:
        conn = _conn_locked()
        conn.execute(
            """
            INSERT INTO sw_tasks (task_id, owner_user_id, status, result_json, error, created_at, updated_at)
            VALUES (?, ?, 'pending', NULL, NULL, ?, ?)
            """,
            (task_id, owner_user_id, now, now),
        )
        _prune_locked(conn)
        conn.commit()

    def _runner() -> None:
        with _LOCK:
            conn = _conn_locked()
            conn.execute(
                "UPDATE sw_tasks SET status='running', updated_at=? WHERE task_id=?",
                (time.time(), task_id),
            )
            conn.commit()
        try:
            res = fn(*args, **kwargs)
            payload = json.dumps(res, ensure_ascii=False, default=str)
            with _LOCK:
                conn = _conn_locked()
                conn.execute(
                    "UPDATE sw_tasks SET status='done', result_json=?, error=NULL, updated_at=? WHERE task_id=?",
                    (payload, time.time(), task_id),
                )
                conn.commit()
        except Exception as exc:
            err_msg = getattr(exc, "detail", None) or getattr(exc, "message", None) or str(exc)
            with _LOCK:
                conn = _conn_locked()
                conn.execute(
                    "UPDATE sw_tasks SET status='failed', error=?, updated_at=? WHERE task_id=?",
                    (str(err_msg), time.time(), task_id),
                )
                conn.commit()
            from engine.alert import emit_alert
            emit_alert("sw_task_failed", f"异步后台任务失败（task_id={task_id}）", str(err_msg), level="error")

    _EXECUTOR.submit(_runner)
    return task_id


def get_task(task_id: str) -> dict[str, Any] | None:
    """查询任务状态，不存在返回 None。"""
    with _LOCK:
        conn = _conn_locked()
        row = conn.execute(
            """
            SELECT task_id, owner_user_id, status, result_json, error, created_at, updated_at
            FROM sw_tasks WHERE task_id=?
            """,
            (task_id,),
        ).fetchone()
    if row is None:
        return None
    res = json.loads(row[3]) if row[3] else None
    return {
        "task_id": row[0],
        "owner_user_id": row[1],
        "status": row[2],
        "result": res,
        "error": row[4],
        "created_at": row[5],
        "updated_at": row[6],
    }
