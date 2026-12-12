"""轻量级异步任务队列，供 /api/sw/run 与 captions 等长耗时接口使用。"""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="sw-task")
_LOCK = threading.Lock()
_TASKS: dict[str, dict[str, Any]] = {}
_MAX_TASKS = 500


def _prune_locked() -> None:
    if len(_TASKS) <= _MAX_TASKS:
        return
    oldest = sorted(_TASKS.items(), key=lambda kv: kv[1]["created_at"])
    for k, _ in oldest[: len(_TASKS) - _MAX_TASKS]:
        _TASKS.pop(k, None)


def submit_task(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> str:
    """提交后台任务，立即返回 task_id。"""
    task_id = uuid.uuid4().hex[:12]
    now = time.time()
    with _LOCK:
        _TASKS[task_id] = {
            "task_id": task_id,
            "status": "pending",
            "result": None,
            "error": None,
            "created_at": now,
            "updated_at": now,
        }
        _prune_locked()

    def _runner() -> None:
        with _LOCK:
            if task_id in _TASKS:
                _TASKS[task_id]["status"] = "running"
                _TASKS[task_id]["updated_at"] = time.time()
        try:
            res = fn(*args, **kwargs)
            with _LOCK:
                if task_id in _TASKS:
                    _TASKS[task_id]["status"] = "done"
                    _TASKS[task_id]["result"] = res
                    _TASKS[task_id]["updated_at"] = time.time()
        except Exception as exc:
            err_msg = getattr(exc, "detail", None) or getattr(exc, "message", None) or str(exc)
            with _LOCK:
                if task_id in _TASKS:
                    _TASKS[task_id]["status"] = "failed"
                    _TASKS[task_id]["error"] = str(err_msg)
                    _TASKS[task_id]["updated_at"] = time.time()

    _EXECUTOR.submit(_runner)
    return task_id


def get_task(task_id: str) -> dict[str, Any] | None:
    """查询任务状态，不存在返回 None。"""
    with _LOCK:
        item = _TASKS.get(task_id)
        return dict(item) if item is not None else None
