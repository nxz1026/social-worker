"""通用磁盘持久化异步任务存储（供 PPT 生成、项目验收包导出等后台任务复用）。"""
from __future__ import annotations

import json
import logging
import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

from engine.common import atomic_write_bytes

log = logging.getLogger("social-work.v7.async_jobs")

_JOB_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")


def safe_job_id(job_id: str) -> str:
    raw = str(job_id or "")
    if not _JOB_ID_RE.fullmatch(raw):
        raise ValueError("非法的任务 ID")
    return raw


class DiskJobStore:
    """线程安全、原子落盘 JSON 元数据与产物的后台任务队列。"""

    def __init__(
        self,
        *,
        dir_resolver: Callable[[], Path],
        artifact_ext: str,
        ttl_sec: float,
        max_workers: int = 2,
        thread_prefix: str = "sw-job",
        running_timeout_sec: float = 900.0,
        timeout_status: str = "error",
        timeout_patch: dict[str, Any] | None = None,
    ) -> None:
        self._dir_resolver = dir_resolver
        self._ext = artifact_ext if artifact_ext.startswith(".") else f".{artifact_ext}"
        self._ttl_sec = max(60.0, float(ttl_sec))
        self._running_timeout_sec = max(60.0, float(running_timeout_sec))
        self._timeout_status = timeout_status
        self._timeout_patch = dict(timeout_patch or {})
        self._suffixes = {".json", self._ext, ".tmp", ".part"}
        self._lock = threading.Lock()
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix=thread_prefix)

    def jobs_dir(self) -> Path:
        p = Path(self._dir_resolver())
        p.mkdir(parents=True, exist_ok=True)
        return p

    def meta_path(self, job_id: str) -> Path:
        return self.jobs_dir() / f"{safe_job_id(job_id)}.json"

    def artifact_path(self, job_id: str) -> Path:
        return self.jobs_dir() / f"{safe_job_id(job_id)}{self._ext}"

    def write_meta(self, job_id: str, meta: dict[str, Any]) -> None:
        with self._lock:
            atomic_write_bytes(self.meta_path(job_id), json.dumps(meta, ensure_ascii=False).encode("utf-8"))

    def read_meta(self, job_id: str) -> dict[str, Any] | None:
        try:
            p = self.meta_path(job_id)
        except ValueError:
            return None
        with self._lock:
            if not p.is_file():
                return None
            try:
                meta = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(meta, dict):
                    return None
                if meta.get("status") == "running" and (time.time() - p.stat().st_mtime) > self._running_timeout_sec:
                    meta["status"] = self._timeout_status
                    meta.update(self._timeout_patch)
                    atomic_write_bytes(p, json.dumps(meta, ensure_ascii=False).encode("utf-8"))
                return meta
            except Exception:
                return None

    def get_artifact(self, job_id: str) -> Path | None:
        try:
            p = self.artifact_path(job_id)
        except ValueError:
            return None
        return p if p.is_file() else None

    def cleanup_expired(self, ttl_sec: float | None = None) -> int:
        removed = 0
        eff_ttl = self._ttl_sec if ttl_sec is None else max(0.0, float(ttl_sec))
        try:
            cutoff = time.time() - eff_ttl
            for p in self.jobs_dir().iterdir():
                try:
                    if not p.is_file() or p.suffix not in self._suffixes:
                        continue
                    if p.stat().st_mtime < cutoff:
                        p.unlink(missing_ok=True)
                        removed += 1
                except Exception as exc:  # noqa: BLE001
                    log.debug("过期任务文件清理跳过 (%s): %s", p, exc)
        except Exception as exc:  # noqa: BLE001
            log.debug("过期任务清理失败：%s", exc)
        return removed

    def submit(self, job_id: str, initial_meta: dict[str, Any], worker: Callable[[], None]) -> dict[str, Any]:
        self.cleanup_expired()
        self.write_meta(job_id, initial_meta)
        snapshot = dict(initial_meta)
        self._executor.submit(worker)
        return snapshot

    def replace_artifact(self, tmp_path: Path, job_id: str) -> int:
        target = self.artifact_path(job_id)
        os.replace(tmp_path, target)
        return target.stat().st_size if target.is_file() else 0

    def purge_by_project(self, project_id: str) -> int:
        """删除指定 project_id 名下的全部任务元数据与产物文件。"""
        pid = str(project_id or "").strip()
        if not pid:
            return 0
        removed = 0
        with self._lock:
            try:
                jdir = Path(self._dir_resolver())
                if not jdir.is_dir():
                    return 0
                meta_files = list(jdir.glob("*.json"))
            except Exception as exc:  # noqa: BLE001
                log.debug("遍历异步任务目录失败：%s", exc)
                return 0
            for meta_file in meta_files:
                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if not isinstance(meta, dict) or str(meta.get("project_id") or "") != pid:
                    continue
                job_id = meta_file.stem
                for cand in (
                    meta_file,
                    jdir / f"{job_id}{self._ext}",
                    jdir / f"{job_id}{self._ext}.part",
                    jdir / f"{job_id}.tmp",
                ):
                    try:
                        if cand.is_file():
                            cand.unlink(missing_ok=True)
                            removed += 1
                    except OSError as exc:
                        log.debug("删除项目任务文件跳过 (%s): %s", cand, exc)
        return removed
