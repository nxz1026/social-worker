"""v7 异步 PPT 生成任务队列（基于磁盘状态 JSON + 后台线程，刷新页面不丢任务）。"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

log = logging.getLogger("social-work.v7.ppt_jobs")

_PPT_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="ppt-job")
_CLEANUP_SUFFIXES = {".json", ".pptx", ".tmp"}


def _jobs_dir() -> Path:
    custom = os.environ.get("SW_PPT_JOBS_DIR")
    if custom:
        p = Path(custom)
    else:
        srv = Path("/srv/social-work/var/ppt_jobs")
        p = srv if srv.parent.parent.exists() else Path("var/ppt_jobs")
    p.mkdir(parents=True, exist_ok=True)
    return p


def _meta_path(job_id: str) -> Path:
    safe = "".join(ch for ch in job_id if ch.isalnum() or ch in ("_", "-"))
    return _jobs_dir() / f"{safe}.json"


def _file_path(job_id: str) -> Path:
    safe = "".join(ch for ch in job_id if ch.isalnum() or ch in ("_", "-"))
    return _jobs_dir() / f"{safe}.pptx"


def _write_meta(job_id: str, meta: dict[str, Any]) -> None:
    p = _meta_path(job_id)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    tmp.replace(p)


def get_ppt_job(job_id: str) -> dict[str, Any] | None:
    p = _meta_path(job_id)
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def get_ppt_job_file(job_id: str) -> Path | None:
    p = _file_path(job_id)
    return p if p.is_file() else None


def _cleanup_expired_jobs(max_age_days: int = 7) -> int:
    """清理修改时间超过 max_age_days 天的任务 .json / .pptx / .tmp 文件，异常不阻塞提交。"""
    removed = 0
    try:
        cutoff = time.time() - max(0, int(max_age_days)) * 86400
        for p in _jobs_dir().iterdir():
            try:
                if not p.is_file() or p.suffix not in _CLEANUP_SUFFIXES:
                    continue
                if p.stat().st_mtime < cutoff:
                    p.unlink()
                    removed += 1
            except Exception as exc:  # noqa: BLE001
                log.debug("PPT 过期任务文件清理跳过 (%s): %s", p, exc)
    except Exception as exc:  # noqa: BLE001
        log.debug("PPT 过期任务清理失败：%s", exc)
    return removed


def submit_ppt_job(
    *,
    dsn: str,
    project_id: str,
    blobs_root: Path | str | None,
    params: dict[str, Any],
) -> dict[str, Any]:
    _cleanup_expired_jobs()
    job_id = f"ppt_{int(time.time())}_{uuid.uuid4().hex[:8]}"
    now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    meta: dict[str, Any] = {
        "job_id": job_id,
        "project_id": project_id,
        "status": "running",
        "message": "后台正在生成汇报 PPT，刷新页面不会中断…",
        "filename": "",
        "slide_count": 0,
        "included_count": 0,
        "skipped_count": 0,
        "started_at": now_iso,
        "finished_at": None,
    }
    _write_meta(job_id, meta)

    def _worker() -> None:
        from api.db import get_conn
        from engine.v7 import ppt_builder

        try:
            with get_conn(dsn) as conn:
                data, filename, info = ppt_builder.generate_project_ppt_bytes(
                    conn,
                    project_id,
                    unit_ids=params.get("unit_ids"),
                    date_start=params.get("date_start"),
                    date_end=params.get("date_end"),
                    purpose=str(params.get("purpose") or "evaluation"),
                    style=str(params.get("style") or "务实"),
                    template_id=str(params.get("template_id") or "huadu_classic"),
                    compact_max_10=bool(params.get("compact_max_10")),
                    hide_expense_detail=bool(params.get("hide_expense_detail")),
                    highlight_stories=bool(params.get("highlight_stories")),
                    include_pending_slide=bool(params.get("include_pending_slide")),
                    custom_prompt=str(params.get("custom_prompt") or ""),
                    title=str(params.get("title") or ""),
                    blobs_root=blobs_root,
                )
            _file_path(job_id).write_bytes(data)
            meta.update({
                "status": "done",
                "message": f"已完成（共 {info['slide_count']} 页，纳入 {info['included_count']} 场已开展活动）",
                "filename": filename,
                "slide_count": info["slide_count"],
                "included_count": info["included_count"],
                "skipped_count": info["skipped_count"],
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            _write_meta(job_id, meta)
        except Exception as exc:
            log.warning("异步 PPT 任务失败 (%s): %s", job_id, exc)
            meta.update({
                "status": "error",
                "message": str(exc) or "PPT 生成失败",
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            _write_meta(job_id, meta)

    _PPT_EXECUTOR.submit(_worker)
    return meta
