"""仪表盘聚合服务：项目进度、预警、轻量进程内缓存与统一待办 `todos`。

从 `api/routes/misc.py` 抽离，便于：
  1. 对同一用户项目视图做短时进程内缓存（TTL 15s，写操作即时失效），减少反复扫盘；
  2. 输出统一的行动导向 `todos`（督导退回 / 临期履约 / 超期未齐 / 待审阅 / 通讯录待跟进）。
"""
from __future__ import annotations

import copy
import re
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from api.deps import project_access, project_short
from api.shared.domain import activity_yaml_data, project_allowed
from api.state import PG_DSN, TZ
from engine import activities as _activities
from engine import checks as _checks
from engine import projects as _projects

_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple[Any, ...], tuple[float, dict[str, Any]]] = {}
_CACHE_TTL_SECONDS = 15.0

_PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
_LEVEL_RANK = {"high": 0, "warn": 1, "info": 2}


def invalidate_dashboard_cache() -> None:
    """写操作完成后调用，立即清空仪表盘缓存。"""
    with _CACHE_LOCK:
        _CACHE.clear()


def _parse_iso_date(val) -> datetime | None:
    raw = str(val or "").strip()
    m = re.search(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})", raw)
    if not m:
        return None
    try:
        return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)), tzinfo=TZ)
    except ValueError:
        return None


def _activity_mtime(act_dir: Path) -> float:
    """活动目录的最近改动时间：取目录本身与所有文件 mtime 的最大值。"""
    latest = act_dir.stat().st_mtime
    for p in act_dir.rglob("*"):
        if p.is_file():
            try:
                latest = max(latest, p.stat().st_mtime)
            except OSError:
                continue
    return latest


def _people_todos(user: dict) -> list[dict[str, Any]]:
    """读取通讯录待跟进与超期未联系居民（仅 editor/admin，DB 异常时静默跳过）。"""
    role = str(user.get("role") or "viewer")
    if role not in ("admin", "editor"):
        return []
    dsn = str(PG_DSN or "").strip()
    if not dsn or dsn.startswith("sqlite:"):
        return []
    try:
        from api.db import get_conn
        from engine import people as _people
        from engine.people import Actor

        user_projects = user.get("projects") or {}
        read_set = {str(k) for k in user_projects}
        write_set = {str(k) for k, v in user_projects.items() if v == "write"}
        actor = Actor(
            user_id=int(user.get("id") or 0),
            role=role,
            read_projects=read_set,
            write_projects=write_set,
        )
        with get_conn(dsn) as conn:
            st = _people.stats(conn, actor, overdue_days=30)
    except Exception:
        return []

    out: list[dict[str, Any]] = []
    due = int(st.get("follow_due") or 0)
    overdue = int(st.get("overdue") or 0)
    overdue_days = int(st.get("overdue_days") or 30)
    if due > 0:
        out.append({
            "kind": "people_follow_due",
            "priority": "high",
            "title": f"{due} 位人员已到约定跟进日期",
            "project": "",
            "activity": "",
            "href": "#/people",
        })
    if overdue > 0:
        out.append({
            "kind": "people_overdue",
            "priority": "medium",
            "title": f"{overdue} 位居民超过 {overdue_days} 天未联系",
            "project": "",
            "activity": "",
            "href": "#/people",
        })
    return out


def _activity_href(project: str, activity: str) -> str:
    if activity:
        return f"#/project/{project}/activity/{activity}"
    if project:
        return f"#/project/{project}"
    return "#/dashboard"


def build_dashboard(user: dict, *, use_cache: bool = True) -> dict[str, Any]:
    """构建仪表盘视图数据：projects / recent / alerts / todos。"""
    visible_items = [
        item for item in _projects.list_projects()
        if project_allowed(user, item)
    ]
    visible_names = tuple(sorted(str(it.get("name") or "") for it in visible_items))
    role = str(user.get("role") or "viewer")
    cache_key = (
        str(_projects.PROJECTS_ROOT),
        visible_names,
        role,
        int(user.get("id") or 0),
    )

    now_mono = time.monotonic()
    if use_cache:
        with _CACHE_LOCK:
            hit = _CACHE.get(cache_key)
            if hit is not None and (now_mono - hit[0]) < _CACHE_TTL_SECONDS:
                return copy.deepcopy(hit[1])

    now = datetime.now(TZ)
    projects: list[dict[str, Any]] = []
    recent: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    todos: list[dict[str, Any]] = []

    for item in visible_items:
        name = str(item.get("name") or "")
        short = project_short(item)
        proj_data = _projects.load_project(name) or {}
        p_sec = proj_data.get("project") if isinstance(proj_data.get("project"), dict) else {}
        period = p_sec.get("period") if isinstance(p_sec.get("period"), dict) else {}
        budget = proj_data.get("budget") if isinstance(proj_data.get("budget"), dict) else {}
        budget_total = budget.get("total")
        period_end = str(period.get("end") or "").strip()
        end_dt = _parse_iso_date(period_end)
        days_left = (end_dt.date() - now.date()).days if end_dt else None

        act_root = Path(_projects.PROJECTS_ROOT) / name / "活动"
        dirs = (
            [p for p in sorted(act_root.iterdir(), key=lambda x: x.name)
             if p.is_dir() and not p.name.startswith(".")]
            if act_root.is_dir()
            else []
        )

        complete = 0
        empty_cnt = 0
        in_progress_cnt = 0
        approved_cnt = 0
        submitted_cnt = 0
        for act_dir in dirs:
            act_data = activity_yaml_data(act_dir)
            wf = act_data.get("workflow") if isinstance(act_data.get("workflow"), dict) else {}
            wf_stage = str(wf.get("stage") or "draft")
            if wf_stage == "approved":
                approved_cnt += 1
            elif wf_stage == "changes_requested":
                todos.append({
                    "kind": "changes_requested",
                    "priority": "high",
                    "title": f"「{short} / {act_dir.name}」督导已退回，待修改",
                    "project": name,
                    "activity": act_dir.name,
                    "href": _activity_href(name, act_dir.name),
                })
            elif wf_stage == "submitted":
                submitted_cnt += 1
                msg = f"「{short} / {act_dir.name}」已提交督导审阅，待管理员确认"
                alerts.append({
                    "level": "info",
                    "kind": "pending_review",
                    "project": name,
                    "short": short,
                    "activity": act_dir.name,
                    "message": msg,
                })
                todos.append({
                    "kind": "pending_review",
                    "priority": "medium",
                    "title": msg,
                    "project": name,
                    "activity": act_dir.name,
                    "href": _activity_href(name, act_dir.name),
                })
            try:
                merged = _checks.merge_review_status(
                    _checks.check(act_dir), _checks.read_reviews(act_dir)
                )
                ok = bool(merged.get("complete"))
                is_empty = (
                    not ok
                    and int(merged.get("ok_count") or 0) == 0
                    and int(merged.get("partial_count") or 0) == 0
                    and int(merged.get("signed_count") or 0) == 0
                )
            except Exception:
                is_empty = False
                ok = False
            if ok:
                complete += 1
            else:
                if is_empty:
                    empty_cnt += 1
                else:
                    in_progress_cnt += 1
                act_dt = _parse_iso_date(act_data.get("活动时间"))
                if act_dt and (now.date() - act_dt.date()).days >= 7:
                    lag = (now.date() - act_dt.date()).days
                    msg = f"「{short} / {act_dir.name}」开展已满 {lag} 天但材料仍未齐备"
                    alerts.append({
                        "level": "warn",
                        "kind": "activity_lag",
                        "project": name,
                        "short": short,
                        "activity": act_dir.name,
                        "message": msg,
                    })
                    todos.append({
                        "kind": "activity_lag",
                        "priority": "medium",
                        "title": msg,
                        "project": name,
                        "activity": act_dir.name,
                        "href": _activity_href(name, act_dir.name),
                    })
            recent.append({
                "project": name,
                "activity": act_dir.name,
                "status": str(act_data.get("status") or ""),
                "workflow_stage": wf_stage,
                "mtime": datetime.fromtimestamp(_activity_mtime(act_dir), TZ).isoformat(),
            })

        # 若项目配置了 indicators，分母必须包含尚未建目录的计划活动，避免只建 2 个完整目录就虚高 100%
        total_cnt = len(dirs)
        if proj_data.get("indicators"):
            try:
                planned_items = _activities.plan_activities(proj_data)
                planned_names = [a["dirname"] for a in planned_items]
                existing_names = [d.name for d in dirs]
                missing_dirs, _matched = _activities.match_existing(planned_names, existing_names)
                planned_keys = {_activities.activity_key(n) for n in planned_names}
                extra_dirs = [n for n in existing_names if _activities.activity_key(n) not in planned_keys]
                total_cnt = len(planned_items) + len(extra_dirs)
                empty_cnt += len(missing_dirs)
            except Exception:
                total_cnt = len(dirs)

        pct = round((complete / total_cnt) * 100) if total_cnt else 0
        if days_left is not None and days_left <= 30 and total_cnt > 0 and pct < 80:
            msg = (
                f"「{short}」已超结项期 {abs(days_left)} 天，材料完备率仅 {pct}%"
                if days_left < 0
                else f"「{short}」距结项仅剩 {days_left} 天，材料完备率 {pct}%（{complete}/{total_cnt}）"
            )
            lvl = "high" if days_left <= 7 else "warn"
            alerts.append({
                "level": lvl,
                "kind": "project_deadline",
                "project": name,
                "short": short,
                "activity": "",
                "message": msg,
            })
            todos.append({
                "kind": "project_deadline",
                "priority": "high" if lvl == "high" else "medium",
                "title": msg,
                "project": name,
                "activity": "",
                "href": _activity_href(name, ""),
            })

        projects.append({
            "name": name,
            "short": short,
            "activity_total": total_cnt,
            "activity_complete": complete,
            "activity_empty": empty_cnt,
            "activity_in_progress": in_progress_cnt,
            "approved_count": approved_cnt,
            "submitted_count": submitted_cnt,
            "budget_total": budget_total,
            "period_end": period_end,
            "days_left": days_left,
        })

    todos.extend(_people_todos(user))
    alerts.sort(key=lambda a: (_LEVEL_RANK.get(a["level"], 9), a["project"], a["activity"]))
    todos.sort(key=lambda t: (_PRIORITY_RANK.get(t["priority"], 9), t["project"], t["activity"]))
    recent.sort(key=lambda x: x["mtime"], reverse=True)

    payload = {
        "projects": projects,
        "recent": recent[:10],
        "alerts": alerts[:20],
        "todos": todos[:20],
    }
    if use_cache:
        with _CACHE_LOCK:
            _CACHE[cache_key] = (now_mono, copy.deepcopy(payload))
    return payload
