"""后台子进程任务管理：pid 文件、进程探测、日志尾部与运行记录切块。

backup 与 wx 两套任务原来各复制了一份完全同构的实现（查 pid → 写 pid →
守护线程回收 → 日志切块）。收口到这里，避免两份逻辑继续漂移。
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from typing import Callable

from fastapi import HTTPException

from api.state import TZ

_SEP = re.compile(r"(?m)^(?:==== .*|\[\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\].*)$")


class BackgroundJobManager:
    """管理一个后台任务：pid 文件、运行探测、日志尾与启动互斥。"""

    def __init__(
        self,
        *,
        pid_path: Callable[[], Path],
        log_path: Callable[[], Path],
        job_marker: str,
        busy_message: Callable[[int], str] | None = None,
        tail_size: int = 8000,
    ) -> None:
        self._pid_path_fn = pid_path
        self._log_path_fn = log_path
        self._job_marker = job_marker
        self._busy_message = busy_message or (lambda pid: f"已有任务在跑（pid {pid}）")
        self._tail_size = tail_size
        self._LOCK = threading.Lock()

    def _pid_file(self) -> Path:
        return Path(self._pid_path_fn())

    def _log_file(self) -> Path:
        return Path(self._log_path_fn())

    def _job_processes(self) -> list[int]:
        """本机正在跑的任务进程（含定时/手工起的，不只看 pid 文件）。"""
        pids = []
        try:
            entries = Path("/proc").iterdir()
        except OSError:
            return pids
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                cmd = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            except OSError:
                continue
            if self._job_marker in cmd:
                pids.append(int(entry.name))
        return pids

    def _running_pid(self) -> int | None:
        path = self._pid_file()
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
        if self._job_marker in cmd:
            return pid
        path.unlink(missing_ok=True)
        return None

    def _reap(self, proc: subprocess.Popen, path: Path) -> None:
        proc.wait()
        try:
            if path.read_text(encoding="utf-8").strip() == str(proc.pid):
                path.unlink()
        except OSError:
            pass

    def _tail(self, path: Path, size: int | None = None) -> str:
        limit = self._tail_size if size is None else size
        try:
            with path.open("rb") as fh:
                fh.seek(0, os.SEEK_END)
                total = fh.tell()
                fh.seek(max(0, total - limit))
                text = fh.read().decode("utf-8", "replace")
        except OSError:
            return ""
        return text.split("\n", 1)[1] if total > limit and "\n" in text else text

    def _blocks(self, text: str) -> list[str]:
        """按一次运行的开头切块，丢掉不含 EXIT= 的残块（日志尾巴）。"""
        if not text:
            return []
        starts = [m.start() for m in _SEP.finditer(text)]
        parts = [text[a:b] for a, b in zip(starts, starts[1:] + [len(text)])]
        return [p.strip() for p in parts if p.strip() and "EXIT=" in p]

    def _start_job(
        self,
        build_cmd: Callable[[], list[str]],
        *,
        cwd: str | Path,
        extra_check: Callable[[], None] | None = None,
    ) -> datetime:
        """在锁内完成「查 pid → 写日志头 → 起子进程 → 写 pid」。"""
        with self._LOCK:
            pid = self._running_pid()
            if pid is None:
                others = self._job_processes()
                pid = others[0] if others else None
            if pid is not None:
                raise HTTPException(409, self._busy_message(pid))
            if extra_check is not None:
                extra_check()
            log = self._log_file()
            log.parent.mkdir(parents=True, exist_ok=True)
            started = datetime.now(TZ)
            with log.open("a", encoding="utf-8") as fh:
                fh.write(f"==== {started:%Y-%m-%d %H:%M:%S}\n")
                fh.flush()
                env = os.environ.copy()
                env.setdefault("PYTHONUNBUFFERED", "1")
                env.setdefault("HOME", os.environ.get("HOME") or str(Path.home()))
                env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
                proc = subprocess.Popen(
                    build_cmd(),
                    stdout=fh,
                    stderr=subprocess.STDOUT,
                    cwd=str(cwd),
                    env=env,
                    start_new_session=True,
                )
            pid_path = self._pid_file()
            pid_path.write_text(str(proc.pid), encoding="utf-8")
            threading.Thread(target=self._reap, args=(proc, pid_path), daemon=True).start()
            return started
