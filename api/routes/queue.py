"""公众号 URL 队列：state/ingest_queue.json，flock 保护读写，最多 500 条。"""
from __future__ import annotations

import contextlib, fcntl, json, os, sys, time
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException

from api.deps import check_project, current_user, db, require_write
from api.shared.audit import audit
from api.state import REPO_ROOT, ROOT, TZ

_SCRIPTS = REPO_ROOT / "scripts"
if str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
import wx_ingest as _wx_ingest  # noqa: E402

router = APIRouter()
_PROJECT = "共享参考资料"
QUEUE_FILE = "ingest_queue.json"
LOCK_FILE = ".queue.lock"
MAX_ITEMS, MAX_ADD, MAX_GET, RUN_LIMIT = 500, 50, 100, 600
DEFAULT_CATEGORY = "时事资讯"

def _state_dir() -> Path:
    return Path(ROOT) / "state"

@contextlib.contextmanager
def _locked():
    state = _state_dir()
    state.mkdir(parents=True, exist_ok=True)
    fd = os.open(state / LOCK_FILE, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

def _load() -> list[dict]:
    try:
        data = json.loads((_state_dir() / QUEUE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    items = data.get("items") if isinstance(data, dict) else None
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []

def _save(items: list[dict]) -> None:
    path = _state_dir() / QUEUE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"items": items[-MAX_ITEMS:]}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)

def _mark(url: str, status: str, message: str = "") -> None:
    with _locked():
        items = _load()
        hit = False
        for item in items:
            if str(item.get("url") or "") == url:
                item["status"], item["message"] = status, message
                hit = True
        if hit:
            _save(items)
def queue_stats() -> tuple[int, int]:
    """(总条数, pending 条数)。"""
    with _locked():
        items = _load()
    return len(items), sum(1 for x in items if x.get("status") == "pending")

def _body_urls(body) -> list[str]:
    if not isinstance(body, dict):
        raise HTTPException(400, "请求体必须是 JSON 对象")
    raw = body["urls"] if "urls" in body else body.get("url")
    if raw is None:
        return []
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        raise HTTPException(400, "urls 必须是数组")
    return [str(x).strip() for x in raw if str(x).strip()]
@router.get("/api/wx/queue")
def wx_queue(user=Depends(current_user)):
    with _locked():
        items = _load()
    return {"items": items[-MAX_GET:][::-1]}

@router.post("/api/wx/queue")
def wx_queue_add(body: dict, user=Depends(require_write)):
    check_project(user, _PROJECT, write=True)
    urls = _body_urls(body)
    if len(urls) > MAX_ADD:
        raise HTTPException(400, f"单次最多提交 {MAX_ADD} 条链接")
    added, skipped, now = 0, [], datetime.now(TZ).isoformat()
    with _locked():
        items = _load()
        existing = {str(x.get("url") or "") for x in items}
        for url in urls:
            if not _wx_ingest.valid_url(url) or url in existing:
                skipped.append(url)
                continue
            items.append({"url": url, "category": DEFAULT_CATEGORY, "added_at": now,
                          "added_by": str(user.get("username") or ""),
                          "status": "pending", "message": ""})
            existing.add(url)
            added += 1
        if added:
            _save(items)
    return {"ok": True, "added": added, "skipped": skipped}

@router.delete("/api/wx/queue")
def wx_queue_delete(body: dict | None = None, user=Depends(require_write)):
    check_project(user, _PROJECT, write=True)
    with _locked():
        items = _load()
        if isinstance(body, dict) and "urls" in body:
            urls = set(_body_urls(body))
            kept = [x for x in items if str(x.get("url") or "") not in urls]
        else:                       # 不传 urls：清掉已完成/失败，保留 pending
            kept = [x for x in items if x.get("status") not in ("done", "failed")]
        removed = len(items) - len(kept)
        _save(kept)
    return {"ok": True, "removed": removed}

@router.post("/api/wx/queue/run")
def wx_queue_run(user=Depends(require_write), conn=Depends(db)):
    # 手动触发同样走定时任务脚本：它会在专门的 worker 进程里跑，不占 API 线程，
    # 也不会和 09:10/21:10 的定时运行打架（脚本内部有队列锁）。
    check_project(user, _PROJECT, write=True)
    from api.routes import wx as wx_routes
    return wx_routes._start_job()
    deadline = time.monotonic() + RUN_LIMIT
    done = failed = 0
    with _locked():
        pending = [x for x in _load() if x.get("status") == "pending"]
    for item in pending:
        url = str(item.get("url") or "")
        if time.monotonic() > deadline:
            _mark(url, "pending", "超时跳过")
            continue
        category = str(item.get("category") or DEFAULT_CATEGORY)
        try:
            _wx_ingest.ingest(url, category, root=ROOT, scripts=REPO_ROOT / "scripts")
            done += 1
            _mark(url, "done")
        except Exception as exc:  # noqa: BLE001 - 单条失败不中断整批
            failed += 1
            _mark(url, "failed", str(exc)[-300:])
    try:
        audit(conn, user.get("id"), "wx_queue_run", detail={"done": done, "failed": failed})
    except Exception:  # noqa: BLE001 - 审计失败不影响主流程
        pass
    with _locked():
        items = _load()
    return {"ok": True, "done": done, "failed": failed, "items": items}
