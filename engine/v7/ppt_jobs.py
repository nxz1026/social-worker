"""v7 异步 PPT 生成任务队列（基于通用 DiskJobStore 原子落盘，刷新页面不丢任务）。"""
from __future__ import annotations

import copy
import logging
import os
import time
import uuid
from pathlib import Path
from typing import Any

from engine.common import atomic_write_bytes
from engine.v7.async_jobs import DiskJobStore

log = logging.getLogger("social-work.v7.ppt_jobs")


def _jobs_dir() -> Path:
    custom = os.environ.get("SW_PPT_JOBS_DIR")
    if custom:
        return Path(custom)
    srv = Path("/srv/social-work/var/ppt_jobs")
    return srv if srv.parent.parent.exists() else Path("var/ppt_jobs")


_STORE = DiskJobStore(
    dir_resolver=_jobs_dir,
    artifact_ext=".pptx",
    ttl_sec=7 * 86400,
    max_workers=2,
    thread_prefix="ppt-job",
    running_timeout_sec=900,
    timeout_status="error",
    timeout_patch={"message": "任务执行超时或服务已重启，请重新生成"},
)


def _file_path(job_id: str) -> Path:
    return _STORE.artifact_path(job_id)


def _write_meta(job_id: str, meta: dict[str, Any]) -> None:
    _STORE.write_meta(job_id, meta)


def get_ppt_job(job_id: str) -> dict[str, Any] | None:
    return _STORE.read_meta(job_id)


def get_ppt_job_file(job_id: str) -> Path | None:
    return _STORE.get_artifact(job_id)


def _cleanup_expired_jobs(max_age_days: int = 7) -> int:
    ttl_sec = max(0, int(max_age_days)) * 86400
    return _STORE.cleanup_expired(ttl_sec=ttl_sec)


def purge_project_ppt_jobs(project_id: str) -> int:
    """删除指定项目名下的异步 PPT 任务元数据与产物文件。"""
    return _STORE.purge_by_project(project_id)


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
    job_params = copy.deepcopy(params)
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

    def _worker() -> None:
        from api.db import get_conn
        from engine.v7 import ppt_builder
        from engine.v7.ppt import render_from_deck_spec, verify_pptx_bytes
        from engine.v7.ppt.skill import get_readability_rules

        try:
            cover_image_bytes: bytes | None = None
            if job_params.get("ai_cover_image"):
                try:
                    from engine.feature_flags import is_image_gen_enabled
                    from engine import image_gen as _image_gen

                    if is_image_gen_enabled():
                        deck_title = str(
                            (job_params.get("deck_spec") or {}).get("title")
                            or job_params.get("title")
                            or "社区服务项目汇报"
                        ).strip()
                        prompt = _image_gen.build_activity_image_prompt(
                            {"title": deck_title},
                            {"target_audience": "社区居民与项目评审方"},
                            {},
                            scene="cover",
                            style="warm_community",
                        )
                        cover_image_bytes = _image_gen.generate_image(prompt, size="1536x1024")["bytes"]
                except Exception as exc:  # noqa: BLE001 - 封面配图失败静默降级
                    log.warning("PPT 封面 AI 配图生成失败，已降级为默认封面 (%s): %s", job_id, exc)
                    cover_image_bytes = None

            deck_spec = job_params.get("deck_spec")
            if isinstance(deck_spec, dict) and deck_spec.get("slides"):
                data, verify = render_from_deck_spec(
                    deck_spec,
                    blobs_root=blobs_root,
                    cover_image_bytes=cover_image_bytes,
                )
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
                        unit_ids=job_params.get("unit_ids"),
                        date_start=job_params.get("date_start"),
                        date_end=job_params.get("date_end"),
                        purpose=str(job_params.get("purpose") or "evaluation"),
                        style=str(job_params.get("style") or "务实"),
                        template_id=str(job_params.get("template_id") or "huadu_classic"),
                        compact_max_10=bool(job_params.get("compact_max_10")),
                        hide_expense_detail=bool(job_params.get("hide_expense_detail")),
                        highlight_stories=bool(job_params.get("highlight_stories")),
                        include_pending_slide=bool(job_params.get("include_pending_slide")),
                        custom_prompt=str(job_params.get("custom_prompt") or ""),
                        title=str(job_params.get("title") or ""),
                        blobs_root=blobs_root,
                        use_llm=bool(job_params.get("use_llm")),
                        cover_image_bytes=cover_image_bytes,
                    )
                included_count = int(info.get("included_count") or 0)
                skipped_count = int(info.get("skipped_count") or 0)
                max_chars = int(get_readability_rules().get("max_chars_per_slide") or 600)
                verify = verify_pptx_bytes(
                    data,
                    expected_pages=int(info.get("slide_count") or 0) or None,
                    max_chars_per_slide=max_chars,
                )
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
            _STORE.write_meta(job_id, done_meta)
        except Exception as exc:
            log.warning("异步 PPT 任务失败 (%s): %s", job_id, exc, exc_info=True)
            err_msg = str(exc) if isinstance(exc, (ValueError, FileNotFoundError)) else "PPT 生成失败，请稍后重试或联系管理员"
            err_meta = dict(meta)
            err_meta.update({
                "status": "error",
                "message": err_msg,
                "finished_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            })
            _STORE.write_meta(job_id, err_meta)

    return _STORE.submit(job_id, meta, _worker)
