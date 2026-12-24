"""Google Drive 备份端点（rclone 后台任务）。

结构与 wx 任务同构：起子进程 → 写 pid → 日志落 state/backup.log →
守护线程回收 → runs/status 读日志。备份逻辑在 scripts/sw_backup.py。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.deps import db, require_admin
from api.shared import audit as _audit_mod
from api.shared.bg_jobs import BackgroundJobManager
from api.state import REPO_ROOT, ROOT
from engine import backup as sw_backup

router = APIRouter()

_STATE = Path(ROOT) / "state"
_PID_FILE = "backup-run.pid"
_LOG_FILE = "backup.log"
_JOB = "sw_backup_job.py"


def _pid_file() -> Path:
    return _STATE / _PID_FILE


def _log_file() -> Path:
    return _STATE / _LOG_FILE


_MANAGER = BackgroundJobManager(
    pid_path=_pid_file,
    log_path=_log_file,
    job_marker=_JOB,
    busy_message=lambda pid: f"已有备份任务在跑（pid {pid}）",
    tail_size=8000,
)


def _job_processes() -> list[int]:
    """本机正在跑的备份进程（含定时/手工起的，不只看 pid 文件）。"""
    return _MANAGER._job_processes()


def _running_pid() -> int | None:
    return _MANAGER._running_pid()


def _reap(proc, path: Path) -> None:
    _MANAGER._reap(proc, path)


def _tail(path: Path, size: int = 8000) -> str:
    return _MANAGER._tail(path, size)


def _blocks(text: str) -> list[str]:
    """按一次运行的开头切块，丢掉不含 EXIT= 的残块（日志尾巴）。"""
    return _MANAGER._blocks(text)


def _split_projects(raw) -> list[str] | None:
    if raw is None or raw == "":
        return None
    if isinstance(raw, str):
        items = raw.split(",")
    elif isinstance(raw, list):
        items = raw
    else:
        raise HTTPException(400, "projects 必须是数组或逗号分隔字符串")
    out = [str(x).strip() for x in items if str(x).strip()]
    return out or None


def _start_job(mode: str, projects: list[str] | None, include_top: bool,
               top: list[str] | None, dry_run: bool):
    script = REPO_ROOT / "scripts" / _JOB

    def _check() -> None:
        if not script.is_file():
            raise HTTPException(500, f"备份脚本不存在：{script}")

    def _cmd() -> list[str]:
        cmd = [sys.executable, str(script), "--mode", mode]
        if projects:
            cmd += ["--projects", ",".join(projects)]
        if not include_top:
            cmd += ["--skip-top"]
        if top:
            cmd += ["--top", ",".join(top)]
        if dry_run:
            cmd += ["--dry-run"]
        return cmd

    return _MANAGER._start_job(_cmd, cwd=ROOT, extra_check=_check)


@router.get("/api/backup/plan")
def api_backup_plan(projects: str = "", skip_top: bool = False,
                    user=Depends(require_admin)):
    """备份预览：项目/顶层各多少文件、多大、传到哪。只读，不碰云端。"""
    only = _split_projects(projects) if projects else None
    return sw_backup.plan_dict(only_projects=only, include_top=not skip_top)


@router.get("/api/backup/remote")
def api_backup_remote(user=Depends(require_admin)):
    """云端现状：配额 + 已备份文件清单。"""
    return {"about": sw_backup.remote_about(), "tree": sw_backup.remote_tree()}


@router.post("/api/backup/run")
def api_backup_run(body: dict, request: Request, user=Depends(require_admin),
                   conn=Depends(db)):
    """起后台备份任务。body: {mode?: "upload"|"check", projects?: [...],
    include_top?: bool, top?: [...], dry_run?: bool}。已在跑 → 409。"""
    if not isinstance(body, dict):
        raise HTTPException(400, "请求体必须是 JSON 对象")
    mode = str(body.get("mode") or "upload")
    if mode not in ("upload", "check"):
        raise HTTPException(400, "mode 只能是 upload 或 check")
    projects = _split_projects(body.get("projects"))
    top = _split_projects(body.get("top"))
    include_top = body.get("include_top", True)
    if not isinstance(include_top, bool):
        raise HTTPException(400, "include_top 必须是布尔")
    dry_run = bool(body.get("dry_run", False))

    started = _start_job(mode, projects, include_top, top, dry_run)
    _audit_mod.audit(conn, user["id"], "backup_run",
                     target=f"{mode}:{','.join(projects) if projects else '全部'}",
                     detail={"mode": mode, "projects": projects,
                             "include_top": include_top, "top": top,
                             "dry_run": dry_run},
                     ip=request.client.host if request.client else "")
    return {"ok": True, "started_at": started.isoformat(), "mode": mode}


@router.get("/api/backup/runs")
def api_backup_runs(limit: int = Query(20, ge=1, le=100),
                    user=Depends(require_admin)):
    """最近若干次备份运行（从日志切块，含 EXIT 码与摘要行）。"""
    text = _log_file().read_text(encoding="utf-8", errors="replace") \
        if _log_file().is_file() else ""
    items = []
    for block in _blocks(text)[-limit:][::-1]:
        first = block.splitlines()[0] if block.splitlines() else ""
        m = re.search(r"EXIT=(-?\d+)", block)
        summary = next((ln for ln in block.splitlines()
                        if ln.startswith("[backup]")), "")
        items.append({"started": first.lstrip("= "), "exit": int(m.group(1)) if m else None,
                      "summary": summary, "log": block})
    return {"items": items}


@router.get("/api/backup/status")
def api_backup_status(user=Depends(require_admin)):
    """当前任务状态：是否在跑、pid、日志尾。"""
    pid = _running_pid()
    return {"running": pid is not None, "pid": pid, "tail": _tail(_log_file())}
