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


def _safe_job_id(job_id: str) -> str:
    safe = "".join(ch for ch in str(job_id or "") if ch.isalnum() or ch in ("_", "-"))
    if not safe:
        raise ValueError("非法的 PPT 任务 ID")
    return safe


def _meta_path(job_id: str) -> Path:
    return _jobs_dir() / f"{_safe_job_id(job_id)}.json"


def _file_path(job_id: str) -> Path:
    return _jobs_dir() / f"{_safe_job_id(job_id)}.pptx"


def _write_meta(job_id: str, meta: dict[str, Any]) -> None:
    from engine.common import atomic_write_bytes
    atomic_write_bytes(_meta_path(job_id), json.dumps(meta, ensure_ascii=False).encode("utf-8"))


def get_ppt_job(job_id: str) -> dict[str, Any] | None:
    try:
        p = _meta_path(job_id)
    except ValueError:
        return None
    if not p.is_file():
        return None
    try:
        meta = json.loads(p.read_text(encoding="utf-8"))
        # 若进程重启前遗留 running 超过 15 分钟，标记为超时失败
        if meta.get("status") == "running" and (time.time() - p.stat().st_mtime) > 900:
            meta["status"] = "error"
            meta["message"] = "任务执行超时或服务已重启，请重新生成"
            _write_meta(job_id, meta)
        return meta
    except Exception:
        return None


def get_ppt_job_file(job_id: str) -> Path | None:
    try:
        p = _file_path(job_id)
    except ValueError:
        return None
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


def _verify_summary_message(report: dict[str, Any]) -> str:
    pages = int(report.get("slide_count") or 0)
    pics = int(report.get("pic_count") or 0)
    notes = int(report.get("notes_complete_count") or 0)
    return f"已完成（共 {pages} 页，配图 {pics} 张，备注 {notes}/{pages} 页完整）"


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
        from engine.v7.ppt import render_from_deck_spec, verify_pptx_bytes
        from engine.v7.ppt.skill import get_readability_rules

        try:
            deck_spec = params.get("deck_spec")
            if isinstance(deck_spec, dict) and deck_spec.get("slides"):
                data, verify = render_from_deck_spec(deck_spec, blobs_root=blobs_root)
                title = str(deck_spec.get("title") or "项目汇报").strip() or "项目汇报"
                purpose = str(deck_spec.get("purpose") or "evaluation")
                filename = f"{title}-{purpose}.pptx"
                cover = next(
                    (s for s in (deck_spec.get("slides") or []) if s.get("layout") == "cover"),
                    {},
                )
                included_count = int((cover.get("payload") or {}).get("activity_count") or 0)
                skipped_count = 0
            else:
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
                        use_llm=bool(params.get("use_llm")),
                    )
                included_count = int(info.get("included_count") or 0)
                skipped_count = int(info.get("skipped_count") or 0)
                max_chars = int(get_readability_rules().get("max_chars_per_slide") or 600)
                verify = verify_pptx_bytes(
                    data,
                    expected_pages=int(info.get("slide_count") or 0) or None,
                    max_chars_per_slide=max_chars,
                )
            from engine.common import atomic_write_bytes
            atomic_write_bytes(_file_path(job_id), data)
            done_meta = dict(meta)
            done_meta.update({
                "status": "done",
                "message": _verify_summary_message(verify),
                "filename": filename,
                "slide_count": int(verify.get("slide_count") or 0),
                "included_count": included_count,
                "skipped_count": skipped_count,
                "verify": verify,
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            _write_meta(job_id, done_meta)
        except Exception as exc:
            log.warning("异步 PPT 任务失败 (%s): %s", job_id, exc)
            err_meta = dict(meta)
            err_meta.update({
                "status": "error",
                "message": str(exc) or "PPT 生成失败",
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            _write_meta(job_id, err_meta)

    initial_snapshot = dict(meta)
    _PPT_EXECUTOR.submit(_worker)
    return initial_snapshot
