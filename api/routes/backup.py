"""Google Drive 备份端点（rclone 后台任务）。

结构与 wx 任务同构：起子进程 → 写 pid → 日志落 state/backup.log →
守护线程回收 → runs/status 读日志。备份逻辑在 scripts/sw_backup.py。
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from api.deps import db, require_admin
from api.shared import audit as _audit_mod
from api.state import REPO_ROOT, ROOT, TZ
from scripts import sw_backup

router = APIRouter()

_STATE = Path(ROOT) / "state"
_PID_FILE = "backup-run.pid"
_LOG_FILE = "backup.log"
_JOB = "sw_backup_job.py"


def _pid_file() -> Path:
    return _STATE / _PID_FILE


def _log_file() -> Path:
    return _STATE / _LOG_FILE


def _job_processes() -> list[int]:
    """本机正在跑的备份进程（含定时/手工起的，不只看 pid 文件）。"""
    pids = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmd = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
        except OSError:
            continue
        if _JOB in cmd:
            pids.append(int(entry.name))
    return pids


def _running_pid() -> int | None:
    path = _pid_file()
    try:
        pid = int(path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        path.unlink(missing_ok=True)
        return None
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        path.unlink(missing_ok=True)
        return None
    except PermissionError:
        return pid
    try:
        cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
    except OSError:
        return pid
    if _JOB in cmd:
        return pid
    path.unlink(missing_ok=True)
    return None


def _reap(proc: subprocess.Popen, path: Path) -> None:
    proc.wait()
    try:
        if path.read_text(encoding="utf-8").strip() == str(proc.pid):
            path.unlink()
    except OSError:
        pass


def _tail(path: Path, size: int = 8000) -> str:
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            total = fh.tell()
            fh.seek(max(0, total - size))
            text = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return text.split("\n", 1)[1] if total > size and "\n" in text else text


_SEP = re.compile(r"(?m)^(?:==== .*|\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\].*)$")


def _blocks(text: str) -> list[str]:
    """按一次运行的开头切块，丢掉不含 EXIT= 的残块（日志尾巴）。"""
    if not text:
        return []
    starts = [m.start() for m in _SEP.finditer(text)]
    parts = [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]
    return [p.strip() for p in parts if p.strip() and "EXIT=" in p]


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
               top: list[str] | None, dry_run: bool) -> datetime:
    with _LOCK:
        pid = _running_pid()
        if pid is None:
            others = _job_processes()
            pid = others[0] if others else None
        if pid is not None:
            raise HTTPException(409, f"已有备份任务在跑（pid {pid}）")
        script = REPO_ROOT / "scripts" / _JOB
        if not script.is_file():
            raise HTTPException(500, f"备份脚本不存在：{script}")
        _STATE.mkdir(parents=True, exist_ok=True)
        started = datetime.now(TZ)
        with _log_file().open("a", encoding="utf-8") as fh:
            fh.write(f"==== {started:%Y-%m-%d %H:%M:%S}\n")
            fh.flush()
            env = os.environ.copy()
            env.setdefault("PYTHONUNBUFFERED", "1")
            env.setdefault("HOME", os.environ.get("HOME") or str(Path.home()))
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
            cmd = [sys.executable, str(script), "--mode", mode]
            if projects:
                cmd += ["--projects", ",".join(projects)]
            if not include_top:
                cmd += ["--skip-top"]
            if top:
                cmd += ["--top", ",".join(top)]
            if dry_run:
                cmd += ["--dry-run"]
            proc = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT,
                                    cwd=str(ROOT), env=env, start_new_session=True)
        pid_path = _pid_file()
        pid_path.write_text(str(proc.pid), encoding="utf-8")
        threading.Thread(target=_reap, args=(proc, pid_path), daemon=True).start()
        return started


_LOCK = threading.Lock()


@router.get("/api/backup/plan")
def api_backup_plan(projects: str = "", skip_top: bool = False,
                    user=Depends(require_admin)):
    """备份预览：项目/顶层各多少文件、多大、传到哪。只读，不碰云端。"""
    require_admin(user)
    only = _split_projects(projects) if projects else None
    return sw_backup.plan_dict(only_projects=only, include_top=not skip_top)


@router.get("/api/backup/remote")
def api_backup_remote(user=Depends(require_admin)):
    """云端现状：配额 + 已备份文件清单。"""
    require_admin(user)
    return {"about": sw_backup.remote_about(), "tree": sw_backup.remote_tree()}


@router.post("/api/backup/run")
def api_backup_run(body: dict, request: Request, user=Depends(require_admin),
                   conn=Depends(db)):
    """起后台备份任务。body: {mode?: "upload"|"check", projects?: [...],
    include_top?: bool, top?: [...], dry_run?: bool}。已在跑 → 409。"""
    require_admin(user)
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
                     ip=request.client.host)
    return {"ok": True, "started_at": started.isoformat(), "mode": mode}


@router.get("/api/backup/runs")
def api_backup_runs(limit: int = Query(20, ge=1, le=100),
                    user=Depends(require_admin)):
    """最近若干次备份运行（从日志切块，含 EXIT 码与摘要行）。"""
    require_admin(user)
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
    require_admin(user)
    pid = _running_pid()
    return {"running": pid is not None, "pid": pid, "tail": _tail(_log_file())}
