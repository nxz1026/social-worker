"""LLM 质量与成本账本（PostgreSQL 持久化 + 内存测试回退）。

记录每次模型调用的 task、耗时、自检分、重试与降级情况，绝不阻断主生成链路。
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any

log = logging.getLogger("socialwork.llm_metrics")

_MEM_LOCK = threading.Lock()
_MEM_ROWS: list[dict[str, Any]] = []
_MAX_MEM_ROWS = 500


def _pg_dsn() -> str | None:
    try:
        from api.db import is_postgres_dsn
        from api.settings import SETTINGS

        return SETTINGS.db_dsn if is_postgres_dsn(SETTINGS.db_dsn) else None
    except Exception:
        return None


def record_llm_metric(
    *,
    task: str,
    model_id: str = "",
    project: str = "",
    activity: str = "",
    duration_ms: int = 0,
    retries: int = 0,
    self_check_score: int | None = None,
    fallback_used: bool = False,
    status: str = "ok",
    error: str = "",
) -> None:
    """记录一条 LLM 生成指标；任何异常仅打 warning，不影响主流程。"""
    rec = {
        "task": str(task or ""),
        "model_id": str(model_id or ""),
        "project": str(project or ""),
        "activity": str(activity or ""),
        "duration_ms": max(0, int(duration_ms or 0)),
        "retries": max(0, int(retries or 0)),
        "self_check_score": int(self_check_score) if self_check_score is not None else None,
        "fallback_used": bool(fallback_used),
        "status": str(status or "ok"),
        "error": str(error or "")[:400],
        "ts": time.time(),
    }
    dsn = _pg_dsn()
    if not dsn:
        with _MEM_LOCK:
            _MEM_ROWS.append(rec)
            if len(_MEM_ROWS) > _MAX_MEM_ROWS:
                del _MEM_ROWS[: len(_MEM_ROWS) - _MAX_MEM_ROWS]
        return
    try:
        from api.db import get_conn

        with get_conn(dsn) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO llm_metrics
                        (task, model_id, project, activity, duration_ms, retries,
                         self_check_score, fallback_used, status, error)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        rec["task"], rec["model_id"], rec["project"], rec["activity"],
                        rec["duration_ms"], rec["retries"], rec["self_check_score"],
                        rec["fallback_used"], rec["status"], rec["error"],
                    ),
                )
            conn.commit()
    except Exception as exc:
        log.warning("写入 llm_metrics 失败：%s", exc)


def summarize_llm_metrics(days: int = 30) -> dict[str, Any]:
    """汇总近 N 天 LLM 调用质量与耗时统计。"""
    days = max(1, min(365, int(days or 30)))
    dsn = _pg_dsn()
    rows: list[dict[str, Any]] = []
    if not dsn:
        cutoff = time.time() - days * 86400
        with _MEM_LOCK:
            rows = [dict(r) for r in _MEM_ROWS if r.get("ts", 0) >= cutoff]
    else:
        try:
            from api.db import get_conn

            with get_conn(dsn) as conn:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT task, duration_ms, retries, self_check_score, fallback_used, status
                        FROM llm_metrics
                        WHERE created_at >= now() - (%s || ' days')::interval
                        """,
                        (str(days),),
                    )
                    for r in cur.fetchall():
                        rows.append({
                            "task": r[0],
                            "duration_ms": int(r[1] or 0),
                            "retries": int(r[2] or 0),
                            "self_check_score": r[3],
                            "fallback_used": bool(r[4]),
                            "status": r[5],
                        })
        except Exception as exc:
            log.warning("查询 llm_metrics 失败：%s", exc)

    total = len(rows)
    ok_cnt = sum(1 for r in rows if r.get("status") == "ok")
    fb_cnt = sum(1 for r in rows if r.get("fallback_used"))
    durations = [int(r.get("duration_ms") or 0) for r in rows]
    scores = [int(r["self_check_score"]) for r in rows if r.get("self_check_score") is not None]

    by_task: dict[str, dict[str, Any]] = {}
    for r in rows:
        t = str(r.get("task") or "unknown")
        b = by_task.setdefault(t, {"count": 0, "ok": 0, "total_ms": 0, "scores": []})
        b["count"] += 1
        if r.get("status") == "ok":
            b["ok"] += 1
        b["total_ms"] += int(r.get("duration_ms") or 0)
        if r.get("self_check_score") is not None:
            b["scores"].append(int(r["self_check_score"]))

    task_summary = {
        t: {
            "count": b["count"],
            "success_rate": round(b["ok"] / b["count"], 4) if b["count"] else 0.0,
            "avg_duration_ms": round(b["total_ms"] / b["count"]) if b["count"] else 0,
            "avg_score": round(sum(b["scores"]) / len(b["scores"]), 1) if b["scores"] else None,
        }
        for t, b in sorted(by_task.items())
    }

    return {
        "days": days,
        "total_calls": total,
        "success_calls": ok_cnt,
        "success_rate": round(ok_cnt / total, 4) if total else 0.0,
        "avg_duration_ms": round(sum(durations) / total) if total else 0,
        "avg_self_check_score": round(sum(scores) / len(scores), 1) if scores else None,
        "fallback_calls": fb_cnt,
        "by_task": task_summary,
    }
