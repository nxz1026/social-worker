"""微信公众号抓取后台 API：任务触发、运行记录与 URL 队列。

不再登录公众号后台，也不维护账号列表；文章链接由外部提交到 URL 队列，
本机只按 URL 抓取入库。配置与状态都落在 ROOT（生产 /srv/social-work，
dev 回退仓库根）下。
"""
from __future__ import annotations

import json, os, re, shutil, subprocess, sys, threading
from datetime import datetime
from pathlib import Path

import yaml
from fastapi import APIRouter, Depends, HTTPException, Query

from api.deps import current_user, require_admin
from api.routes.queue import queue_stats
from api.state import REPO_ROOT, ROOT, TZ

router = APIRouter()
_RUN_LOCK = threading.Lock()   # /wx/run 的「查 pid → 写 pid」必须原子，否则并发会双启动
DEFAULT_CATEGORIES = ["政策文件", "时事资讯"]
DEFAULT_TIMES = ["09:10", "19:10"]
LOG_TAIL_BYTES = 256 * 1024

def _root() -> Path:
    """生产根优先；纯 dev 机器上没有 /srv/social-work 时回退仓库根。"""
    return ROOT if ROOT.is_dir() else REPO_ROOT

def _config_path() -> Path:
    """dev 仓不一定有实例配置，优先用生产路径。"""
    for base in (_root(), ROOT):
        path = base / "config" / "wechat-news.yaml"
        if path.is_file():
            return path
    return _root() / "config" / "wechat-news.yaml"

def _state_path(name: str) -> Path:
    return _root() / "state" / name

def _load_cfg() -> dict:
    path = _config_path()
    if not path.is_file(): return {}
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as exc:
        raise HTTPException(500, f"配置文件读取失败：{exc}") from exc
    if not isinstance(raw, dict):
        raise HTTPException(500, "配置文件顶层必须是键值映射")
    return raw

def _backup(path: Path) -> Path | None:
    if not path.is_file(): return None
    ts = datetime.now(TZ).strftime("%Y%m%d-%H%M%S")
    dst, n = path.with_name(f"{path.name}.bak-{ts}"), 2
    while dst.exists():
        dst, n = path.with_name(f"{path.name}.bak-{ts}-{n}"), n + 1
    shutil.copy2(path, dst)
    return dst

class _CfgDumper(yaml.SafeDumper):
    """序列缩进到父键下：scripts/wx_news_job.py 的手写 YAML 解析器只认这种布局。"""

    def increase_indent(self, flow=False, indentless=False):
        return super().increase_indent(flow, False)


def _save_cfg(raw: dict) -> None:
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    _backup(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(yaml.dump(raw, Dumper=_CfgDumper, allow_unicode=True, sort_keys=False),
                   encoding="utf-8")
    tmp.replace(path)

def _norm_categories(value) -> list[str]:
    if isinstance(value, str):
        value = value.replace("|", ",").split(",")
    return [str(c).strip() for c in value if str(c).strip()] if isinstance(value, list) else []

def _settings(raw: dict) -> dict:
    window, schedule = raw.get("window") or {}, raw.get("schedule") or {}
    return {"window": {"since_hours": float(window.get("since_hours", 12))},
            "summary_model": str(raw.get("summary_model") or ""),
            "categories": _norm_categories(raw.get("categories")) or list(DEFAULT_CATEGORIES),
            "push_feishu": bool(raw.get("push_feishu", False)),
            "cognee_now": bool(raw.get("cognee_now", True)),
            "schedule": {"enabled": bool(schedule.get("enabled", False)),
                         "times": [str(t) for t in (schedule.get("times") or DEFAULT_TIMES)]}}

def _section(raw: dict, name: str) -> dict:
    if not isinstance(raw.get(name), dict):
        raw[name] = {}
    return raw[name]

def _as_bool(value, field: str) -> bool:
    if not isinstance(value, bool):
        raise HTTPException(400, f"{field} 必须是布尔值")
    return value

def _as_number(value, field: str, lo: float, hi: float, *, integer: bool = False):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(400, f"{field} 必须是数字")
    if (integer and int(value) != value) or not lo <= value <= hi:
        raise HTTPException(400, f"{field} 必须是 {lo}~{hi} 之间的{'整数' if integer else '数字'}")
    return int(value) if integer else float(value)

def _as_times(value) -> list[str]:
    if not isinstance(value, list) or not value: raise HTTPException(400, "schedule.times 必须是非空列表")
    if len(value) > 4: raise HTTPException(400, "schedule.times 最多 4 个时间点")
    out = [str(item).strip() for item in value]
    for text in out:
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", text):
            raise HTTPException(400, f"时间格式应为 HH:MM：{text}")
    return out


# ---------- systemd 定时器 ----------
TIMER_UNIT = "wx-news.timer"


def _timer_path() -> Path:
    return Path(os.path.expanduser("~")) / ".config" / "systemd" / "user" / TIMER_UNIT


def _systemctl(*args: str, timeout: float = 5) -> subprocess.CompletedProcess:
    """所有 systemctl --user 调用的唯一入口；API 进程可能缺 XDG_RUNTIME_DIR。"""
    env = dict(os.environ)
    env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True,
                              text=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(args, 1, "", str(exc))


def _timer_text(times: list[str], old: str) -> str:
    """按 times 重写 [Timer] 与 [Unit].Description；其它行原样保留。"""
    desc = f"Description=公众号时事：每天 {' 与 '.join(times) if len(times) < 3 else '、'.join(times)}"
    unit, extra, install, section = [], [], [], None
    desc_done = False
    for line in old.splitlines():
        text = line.strip()
        if text.startswith("[") and text.endswith("]"):
            section = text
        elif not text:
            continue
        elif section == "[Unit]":
            if text.startswith("Description="):
                if not desc_done:
                    unit.append(desc)
                    desc_done = True
            else:
                unit.append(line.rstrip())
        elif section == "[Timer]" and not text.startswith(("OnCalendar=", "Persistent=")):
            extra.append(line.rstrip())
        elif section == "[Install]":
            install.append(line.rstrip())
    if not desc_done:
        unit.insert(0, desc)
    if not install:
        install = ["WantedBy=timers.target"]
    lines = ["[Unit]", *unit, "", "[Timer]"]
    lines += [f"OnCalendar=*-*-* {t}:00 Asia/Shanghai" for t in times]
    lines += ["Persistent=true", *extra, "", "[Install]", *install, ""]
    return "\n".join(lines)


def _timer_rollback(path: Path, backup: Path | None, existed: bool) -> None:
    """把 timer 文件恢复到改之前的状态：原来存在就还原备份，原来不存在就删掉新建的文件。"""
    try:
        if backup is not None:
            shutil.copy2(backup, path)
        elif not existed:
            path.unlink(missing_ok=True)
        _systemctl("daemon-reload", timeout=15)
    except OSError:
        pass


def _timer_sync(times: list[str], enabled: bool) -> None:
    """把 schedule 落到 systemd；文件内容一致时不写盘、不 daemon-reload。"""
    path = _timer_path()
    existed = path.is_file()
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    new = _timer_text(times, old)
    backup = None
    if new != old:
        backup = _backup(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(new, encoding="utf-8")
        tmp.replace(path)
        res = _systemctl("daemon-reload", timeout=15)
        if res.returncode:
            _timer_rollback(path, backup, existed)
            raise HTTPException(500, f"定时器更新失败：{(res.stderr or res.stdout).strip()[:200]}")
    if (_systemctl("is-enabled", TIMER_UNIT).stdout.strip() == "enabled") != enabled:
        res = _systemctl("enable" if enabled else "disable", "--now", TIMER_UNIT, timeout=15)
        if res.returncode:
            _timer_rollback(path, backup, existed)
            raise HTTPException(500, f"定时器更新失败：{(res.stderr or res.stdout).strip()[:200]}")


def _timer_status() -> dict:
    state = _systemctl("is-enabled", TIMER_UNIT).stdout.strip()
    nxt = None
    res = _systemctl("list-timers", TIMER_UNIT, "--output=json")
    if res.returncode == 0:
        try:
            items = json.loads(res.stdout or "[]")
        except ValueError:
            items = []
        if items and isinstance(items[0], dict):
            nxt = items[0].get("next")
    if nxt is not None:
        try:
            nxt = datetime.fromtimestamp(int(nxt) / 1e6, tz=TZ).isoformat()
        except (TypeError, ValueError, OSError, OverflowError):
            nxt = None
    return {"timer_enabled": (state == "enabled") if state else None, "timer_next": nxt}

def _pid_file() -> Path:
    return _state_path("wx-run.pid")

def _log_file() -> Path:
    """手动触发的运行另写一份：定时器单元也往 state/wx-news.log 追加，共用一个文件会交错。"""
    return _state_path("wx-news.manual.log")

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
    if "wx_news_job" in cmd:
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

def _tail(path: Path, size: int) -> str:
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        total = fh.tell()
        fh.seek(max(0, total - size))
        text = fh.read().decode("utf-8", "replace")
    return text.split("\n", 1)[1] if total > size and "\n" in text else text

def _blocks(text: str) -> list[str]:
    if "====" in text:
        parts = re.split(r"(?m)^====.*$", text)
    else:                                   # 旧日志没有 ==== 分隔，按 EXIT= 切
        parts = re.split(r"(?m)(?<=EXIT=\d)\n", text)
    return [p.strip() for p in parts if p.strip()]


_SUMMARY = re.compile(
    r"抓到 (\d+) \| 窗口内 (\d+) \| 新增 (\d+) \| 政策文件 (\d+) / 时事资讯 (\d+) \| 失败 (\d+)")
_QUEUE_SUMMARY = re.compile(r"抓取 (\d+) / 新增 (\d+) / 失败 (\d+)(?: / 超时跳过 (\d+))? / EXIT=(\d)")

def _parse_block(block: str) -> dict:
    started = re.search(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]", block)
    status = next((n for c, n in (("EXIT=0","ok"),("EXIT=3","failed"),("EXIT=2","error")) if c in block), "running")
    totals = {"accounts": 0, "grabbed": 0, "new": 0, "failed": 0, "policy": 0, "news": 0}
    for m in _SUMMARY.finditer(block):
        totals["accounts"] += 1
        for key, idx in (("new", 3), ("policy", 4), ("news", 5), ("failed", 6)):
            totals[key] += int(m.group(idx))
    for m in _QUEUE_SUMMARY.finditer(block):
        # 队列模式不打「账号 x 新增 y」行：拿 = 总数，不是账号数
        totals["grabbed"] += int(m.group(2))
        totals["new"] += int(m.group(3))
        totals["failed"] += int(m.group(4))
    if not totals["accounts"]:
        return {"started_at": started.group(1) if started else None, "status": status,
                "totals": totals, "raw": block.strip()[:200]}
    return {"started_at": started.group(1) if started else None, "status": status, "totals": totals}

def _last_run() -> tuple[str | None, bool | None]:
    """wx-news.log 最后一个 ==== 块的开始时间与 EXIT=0 判定。"""
    log = _log_file()
    if not log.is_file():
        return None, None
    try:
        text = _tail(log, LOG_TAIL_BYTES)
    except OSError:
        return None, None
    blocks = _blocks(text)
    if not blocks:
        return None, None
    block = blocks[-1]
    # 定时器起的运行没有 ==== 分隔行，退而取块内第一条日志的时间
    started = re.search(r"\[(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})\]", block)
    at = None
    if started:
        try:
            at = datetime.strptime(started.group(1), "%Y-%m-%d %H:%M:%S").replace(
                tzinfo=TZ).isoformat()
        except ValueError:
            at = None
    exit_code = re.search(r"\bEXIT=(\d+)\b", block)
    return at, (exit_code.group(1) == "0") if exit_code else None


@router.get("/api/wx/status")
def wx_status(user=Depends(current_user)):
    raw = _load_cfg()
    timer = _timer_status()
    last_run_at, last_run_ok = _last_run()
    queue_urls, queue_pending = queue_stats()
    return {"exporter_up": False, "running": _running_pid() is not None,
            "last_run_at": last_run_at, "last_run_ok": last_run_ok,
            "timer_enabled": bool(timer.get("timer_enabled")),
            "timer_next": timer.get("timer_next"),
            "timer_times": _settings(raw)["schedule"]["times"],
            "queue_urls": queue_urls, "queue_pending": queue_pending}


@router.get("/api/wx/settings")
def wx_settings(user=Depends(current_user)):
    return _settings(_load_cfg())


@router.put("/api/wx/settings")
def wx_settings_put(body: dict, user=Depends(require_admin)):
    raw = _load_cfg()
    old_schedule = _settings(raw)["schedule"]
    window, schedule = body.get("window"), body.get("schedule")
    for name, value in (("window", window), ("schedule", schedule)):
        if value is not None and not isinstance(value, dict):
            raise HTTPException(400, f"{name} 必须是对象")
    if window and "since_hours" in window:
        _section(raw, "window")["since_hours"] = _as_number(
            window["since_hours"], "window.since_hours", 0.1, 720)
    if "summary_model" in body:
        raw["summary_model"] = str(body["summary_model"] or "").strip()
    if "categories" in body:
        cats = _norm_categories(body["categories"])
        if not cats:
            raise HTTPException(400, "categories 必须是非空列表")
        raw["categories"] = cats
    for key in ("push_feishu", "cognee_now"):
        if key in body:
            raw[key] = _as_bool(body[key], key)
    if schedule:
        if "enabled" in schedule:
            _section(raw, "schedule")["enabled"] = _as_bool(schedule["enabled"], "schedule.enabled")
        if "times" in schedule:
            _section(raw, "schedule")["times"] = _as_times(schedule["times"])
    _save_cfg(raw)
    new_schedule = _settings(raw)["schedule"]
    if new_schedule != old_schedule:
        try:
            _timer_sync(new_schedule["times"], new_schedule["enabled"])
        except HTTPException:
            raw["schedule"] = {"enabled": old_schedule["enabled"], "times": old_schedule["times"]}
            _save_cfg(raw)
            raise
    return _settings(raw)


def _start_job():
    """起一个后台 wx_news_job 进程（查 pid → 写 pid 必须原子）。"""
    with _RUN_LOCK:
        pid = _running_pid()
        if pid is not None:
            raise HTTPException(409, f"已有任务在跑（pid {pid}）")
        config, script = _config_path(), _root() / "scripts" / "wx_news_job.py"
        if not config.is_file():
            raise HTTPException(400, f"配置文件不存在：{config}")
        if not script.is_file():
            raise HTTPException(500, f"抓取脚本不存在：{script}")
        log = _log_file()
        log.parent.mkdir(parents=True, exist_ok=True)
        started = datetime.now(TZ)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"==== {started:%Y-%m-%d %H:%M:%S}\n")
            fh.flush()
            env = os.environ.copy()
            env.setdefault("PYTHONUNBUFFERED", "1")
            env.setdefault("HOME", "/home/ubuntu")
            env.setdefault("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
            proc = subprocess.Popen([sys.executable, str(script), "--config", str(config)],
                                    stdout=fh, stderr=subprocess.STDOUT, cwd=str(ROOT),
                                    env=env, start_new_session=True)
        pid_path = _pid_file()
        pid_path.write_text(str(proc.pid), encoding="utf-8")
        threading.Thread(target=_reap, args=(proc, pid_path), daemon=True).start()
        return {"ok": True, "started_at": started.isoformat()}


@router.post("/api/wx/run")
def wx_run(user=Depends(require_admin)):
    return _start_job()


@router.get("/api/wx/runs")
def wx_runs(limit: int = Query(20, ge=1, le=100), user=Depends(current_user)):
    log = _log_file()
    if not log.is_file():
        return {"items": []}
    try:
        text = _tail(log, LOG_TAIL_BYTES)
    except OSError as exc:
        raise HTTPException(500, f"日志读取失败：{exc}") from exc
    items = [_parse_block(b) for b in _blocks(text)]
    return {"items": items[-limit:][::-1]}
