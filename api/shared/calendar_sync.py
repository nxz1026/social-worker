"""计划书生成时同步活动信息到 Google 日历（gcal_mirror / gcalendar CLI）。"""
from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import quote

log = logging.getLogger(__name__)

SYNC_STATE_FILE = ".calendar_sync.json"
DEFAULT_MIRROR_URL = "http://127.0.0.1:8088"
DEFAULT_TIMEZONE = "Asia/Shanghai"

_DATE_RE = re.compile(r"(\d{4})\s*[-/年]\s*(\d{1,2})\s*[-/月]\s*(\d{1,2})\s*日?")
_TIME_RANGE_RE = re.compile(
    r"(\d{1,2})\s*[:：]\s*(\d{2})\s*(?:[-~～至到—]+)\s*(\d{1,2})\s*[:：]\s*(\d{2})"
)
_SINGLE_TIME_RE = re.compile(r"(?<!\d)(\d{1,2})\s*[:：]\s*(\d{2})(?!\d)")


def is_plan_template(tpl_stem: str) -> bool:
    """判断模板是否为「计划书」类模板。"""
    stem = str(tpl_stem or "").strip()
    if not stem:
        return False
    norm = re.sub(r"^\d+[-_.\s]*", "", stem)
    if norm in {"计划书", "活动计划书"}:
        return True
    try:
        from .domain import canonical_template_name
        return canonical_template_name(stem) == "计划书"
    except Exception:
        return False


def _valid_hhmm(hour: int, minute: int) -> bool:
    return 0 <= hour <= 23 and 0 <= minute <= 59


def _extract_date(text: str) -> datetime | None:
    m = _DATE_RE.search(text)
    if not m:
        return None
    y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return datetime(y, mo, d)
    except ValueError:
        return None


def _extract_time_range(text: str) -> tuple[tuple[int, int], tuple[int, int] | None] | None:
    m = _TIME_RANGE_RE.search(text)
    if m:
        sh, sm, eh, em = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
        if _valid_hhmm(sh, sm) and _valid_hhmm(eh, em):
            return (sh, sm), (eh, em)
    m1 = _SINGLE_TIME_RE.search(text)
    if m1:
        sh, sm = int(m1.group(1)), int(m1.group(2))
        if _valid_hhmm(sh, sm):
            return (sh, sm), None
    return None


def _time_range_from_rows(merged: dict[str, Any]) -> tuple[tuple[int, int], tuple[int, int] | None] | None:
    """从计划书环节表（环节 / 环节时间_N / 安排时间_N）推导最早开始和最晚结束时间。"""
    points: list[tuple[int, int]] = []
    candidates: list[str] = []

    for prefix in ("环节时间", "安排时间"):
        for idx in range(1, 10):
            val = merged.get(f"{prefix}_{idx}")
            if val:
                candidates.append(str(val))

    steps = merged.get("环节")
    if isinstance(steps, list):
        for item in steps:
            if isinstance(item, dict) and item.get("时间"):
                candidates.append(str(item["时间"]))

    for text in candidates:
        rng = _extract_time_range(text)
        if not rng:
            continue
        points.append(rng[0])
        if rng[1] is not None:
            points.append(rng[1])

    if not points:
        return None
    points.sort()
    start_hm = points[0]
    end_hm = points[-1] if points[-1] > start_hm else None
    return start_hm, end_hm


def _normalize_all_day_end(start: str, end: str) -> str:
    """日历全天约定：end 为不含当日的排他日界（当天事件 end = 次日）。"""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", end):
        return end
    if end > start:
        return end
    try:
        d = datetime.strptime(start, "%Y-%m-%d")
    except ValueError:
        return end
    return (d + timedelta(days=1)).strftime("%Y-%m-%d")


def _feishu_ts(ts: str) -> str:
    """lark-cli 时间参数：定时事件统一补 +08:00 偏移。

    全天事件不走这里：lark-cli 会把裸日期当成「当天08:00→次日07:59」的
    定时事件，飞书按含首尾渲染导致跨多天；必须传显式午夜 ISO（见
    _sync_via_feishu 的 all_day 分支）。
    """
    if re.search(r"(Z|[+-]\d{2}:\d{2})$", ts):
        return ts
    return ts + "+08:00"


def _feishu_all_day_ts(date_str: str, is_start: bool = True) -> str:
    """全天事件的飞书时间参数：默认 8:30-20:30 定时事件显示。

    飞书 date 型全天事件显示为 0:00-0:00 不美观，改为 8:30-20:30
    更符合工作日历习惯。is_start=True 返回 8:30，False 返回 20:30。
    """
    if is_start:
        return f"{date_str}T08:30:00+08:00"
    return f"{date_str}T20:30:00+08:00"


def parse_activity_datetime(
    raw_time: str | None,
    merged: dict[str, Any] | None = None,
) -> tuple[str, str, bool] | None:
    """解析活动日期与起止时间，返回 (start, end, all_day)。"""
    merged = merged or {}
    candidates = [
        str(raw_time or "").strip(),
        str(merged.get("活动时间") or "").strip(),
        str(merged.get("活动时间_cn") or "").strip(),
    ]
    base_date: datetime | None = None
    time_range: tuple[tuple[int, int], tuple[int, int] | None] | None = None

    for text in candidates:
        if not text:
            continue
        if base_date is None:
            base_date = _extract_date(text)
        if time_range is None:
            time_range = _extract_time_range(text)

    if base_date is None:
        return None

    if time_range is None:
        time_range = _time_range_from_rows(merged)

    if time_range is None:
        start_str = base_date.strftime("%Y-%m-%d")
        end_str = (base_date + timedelta(days=1)).strftime("%Y-%m-%d")
        return start_str, end_str, True

    (sh, sm), end_hm = time_range
    start_dt = base_date.replace(hour=sh, minute=sm, second=0)
    if end_hm is not None:
        eh, em = end_hm
        end_dt = base_date.replace(hour=eh, minute=em, second=0)
        if end_dt <= start_dt:
            end_dt = start_dt + timedelta(hours=1)
    else:
        end_dt = start_dt + timedelta(hours=1)

    return start_dt.strftime("%Y-%m-%dT%H:%M:%S"), end_dt.strftime("%Y-%m-%dT%H:%M:%S"), False


def _format_time_labels(start: str, end: str, all_day: bool) -> tuple[str, str]:
    """返回 (标题用短时间, 正文用完整时间)。"""
    month = int(start[5:7])
    day = int(start[8:10])
    if all_day:
        return f"{month}/{day}", f"{start[:10]}"
    span = f"{start[11:16]}-{end[11:16]}"
    return f"{month}/{day} {span}", f"{start[:10]} {span}"


def build_calendar_event(
    project_name: str,
    act_dir: Path,
    merged: dict[str, Any],
    raw_time: str | None = None,
) -> dict[str, Any] | None:
    """从计划书数据构造日历事件载荷：标题与正文均只保留时间、地点、事情。"""
    parsed = parse_activity_datetime(raw_time, merged)
    if parsed is None:
        return None
    start, end, all_day = parsed

    act_name = str(merged.get("活动名称") or act_dir.name).strip()
    location = str(merged.get("活动地点") or "").strip()
    time_short, time_full = _format_time_labels(start, end, all_day)

    # 标题从简：去掉目录序号前缀与冗长项目名前缀，只留「时间 · 地点 · 活动名」
    act_name = re.sub(r"^\d+[-_.\s]*", "", act_name).strip() or act_name
    act_name = re.sub(r"^【[^】]*】\s*", "", act_name).strip() or act_name
    summary = f"{time_short} · {location or '待定地点'} · {act_name}"
    # 备注同样从简：时间 / 地点 / 事情各一行，事情只用短活动名
    description = "\n".join([
        f"时间：{time_full}",
        f"地点：{location or '待定'}",
        f"事情：{act_name}",
    ])

    return {
        "calendarId": "primary",
        "summary": summary,
        "start": start,
        "end": end,
        "allDay": all_day,
        "timeZone": DEFAULT_TIMEZONE,
        "location": location,
        "description": description,
    }




def _sync_via_feishu(event: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    """用 lark-cli +create 或 +update 将事件同步到飞书日历。

    best-effort：失败不抛异常，返回包含 event_id/html_link 的字典。
    支持幂等更新：若 existing 中有 feishu_event_id，优先调用 +update 而非 +create。
    全天事件用「显式午夜 ISO + --notify=false」，避免 lark-cli 把裸日期
    转成跨天定时事件、以及默认通知打扰参与者。
    """
    try:
        all_day = bool(event.get("allDay"))
        if all_day:
            # 全天事件：改为 8:30-20:30 定时事件显示（飞书 date 型显示 0:00-0:00 不美观）
            # 注意：这里不改变 event["start"]/event["end"] 的原始值，只改飞书侧显示
            start_ts = _feishu_all_day_ts(event["start"], is_start=True)   # 8:30
            end_ts = _feishu_all_day_ts(event["start"], is_start=False)    # 20:30（同一天）
        else:
            # 普通事件：lark-cli 需要 ISO 8601 含时区偏移
            start_ts = _feishu_ts(event["start"])
            end_ts = _feishu_ts(event["end"])

        # 幂等更新：若已有 feishu_event_id，优先 update
        feishu_event_id = str(existing.get("feishu_event_id") or "").strip()
        action = "created"

        if feishu_event_id:
            # lark-cli +update 的 event_id 是标志参数（--event-id <id>）
            cmd = [
                "lark-cli", "calendar", "+update",
                "--event-id", feishu_event_id,
                "--summary", event["summary"],
                "--start", start_ts,
                "--end", end_ts,
                "--json",
            ]
            action = "updated"
        else:
            cmd = [
                "lark-cli", "calendar", "+create",
                "--summary", event["summary"],
                "--start", start_ts,
                "--end", end_ts,
                "--json",
            ]

        # 注意：lark-cli calendar +create/+update 不支持 --location 标志
        if event.get("description"):
            cmd.extend(["--description", event["description"]])

        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise RuntimeError(f"lark-cli 失败: {(proc.stderr or proc.stdout).strip()[:240]}")

        # 解析输出：{lark-cli 输出是 {ok, data: {event_id, htmlLink, ...}}}
        parsed: dict[str, Any] = {}
        parse_error: str | None = None
        try:
            raw = json.loads(proc.stdout)
            data = raw.get("data", {})
            if isinstance(data, dict) and data:
                parsed = data
            else:
                parsed = raw
        except Exception as parse_exc:
            parse_error = str(parse_exc)
            parsed = {}

        result = {
            "backend": "feishu",
            "action": action,
            "event_id": str(parsed.get("event_id") or feishu_event_id),
            "html_link": str(parsed.get("htmlLink") or ""),
        }
        if parse_error:
            result["error"] = f"lark-cli 输出解析失败: {parse_error[:200]}"
        return result
    except Exception as exc:
        log.warning("飞书日历同步失败: %s", exc)
        return {
            "backend": "feishu",
            "action": "created",
            "event_id": "",
            "html_link": "",
            "error": str(exc),
        }


def _load_sync_state(act_dir: Path) -> dict[str, Any]:
    path = act_dir / SYNC_STATE_FILE
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_sync_state(act_dir: Path, state: dict[str, Any]) -> None:
    path = act_dir / SYNC_STATE_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _http_json(method: str, url: str, payload: dict[str, Any], timeout: float = 5.0) -> tuple[int, dict[str, Any]]:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib_request.Request(
        url,
        data=data,
        method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw) if raw else {}
    except urllib_error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body[:200]}") from exc


def _sync_via_mirror(event: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    base_url = os.environ.get("SW_GCAL_MIRROR_URL", DEFAULT_MIRROR_URL).rstrip("/")
    cal_id = str(existing.get("calendar_id") or event.get("calendarId") or "primary")
    event_id = str(existing.get("event_id") or "").strip()

    action = "created"
    resp_data: dict[str, Any] = {}
    if event_id:
        patch_payload = {
            "summary": event["summary"],
            "start": event["start"],
            "end": event["end"],
            "allDay": event["allDay"],
            "timeZone": event["timeZone"],
            "location": event["location"],
            "description": event["description"],
        }
        try:
            _, resp_data = _http_json(
                "PATCH",
                f"{base_url}/api/events/{quote(cal_id, safe='')}/{quote(event_id, safe='')}",
                patch_payload,
            )
            action = "updated"
        except RuntimeError as exc:
            if "HTTP 404" not in str(exc):
                raise
            event_id = ""

    if not event_id:
        create_payload = dict(event)
        if event.get("allDay"):
            # Google 全天事件 end 为不含当日的排他日界
            create_payload["end"] = _normalize_all_day_end(event["start"], event["end"])
        _, resp_data = _http_json("POST", f"{base_url}/api/events", create_payload)
        action = "created"

    ev_obj = resp_data.get("event") if isinstance(resp_data, dict) else {}
    if not isinstance(ev_obj, dict):
        ev_obj = {}
    return {
        "backend": "gcal_mirror",
        "action": action,
        "calendar_id": cal_id,
        "event_id": str(ev_obj.get("id") or event_id),
        "html_link": str(ev_obj.get("htmlLink") or ""),
    }


def _find_gcalendar_bin() -> str | None:
    custom = os.environ.get("SW_GCAL_CLI", "").strip()
    if custom:
        return custom
    found = shutil.which("gcalendar")
    if found:
        return found
    fallback = Path.home() / ".gemini" / "antigravity" / "bin" / "gcalendar"
    if fallback.is_file():
        return str(fallback)
    return None


def _sync_via_cli(event: dict[str, Any], existing: dict[str, Any]) -> dict[str, Any]:
    cli = _find_gcalendar_bin()
    if not cli:
        raise RuntimeError("gcalendar CLI 未安装")

    cal_id = str(existing.get("calendar_id") or event.get("calendarId") or "primary")
    event_id = str(existing.get("event_id") or "").strip()
    cmd = [cli, "mutate"]
    if event_id:
        cmd.extend(["update", event_id])
        action = "updated"
    else:
        cmd.append("create")
        action = "created"

    cmd.extend([
        "--calendar", cal_id,
        "--summary", event["summary"],
        "--start", event["start"],
        "--end", event["end"],
        "--timezone", event["timeZone"],
        "--json",
    ])
    if event["allDay"]:
        cmd.append("--all-day")
    if event["location"]:
        cmd.extend(["--location", event["location"]])
    if event["description"]:
        cmd.extend(["--description", event["description"]])

    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"gcalendar CLI 失败: {msg[:240]}")

    parsed: dict[str, Any] = {}
    try:
        parsed = json.loads(proc.stdout)
    except Exception:
        parsed = {}
    return {
        "backend": "gcalendar_cli",
        "action": action,
        "calendar_id": cal_id,
        "event_id": str(parsed.get("id") or event_id),
        "html_link": str(parsed.get("htmlLink") or ""),
    }


def sync_activity_calendar(
    project_name: str,
    act_dir: Path,
    merged: dict[str, Any],
    *,
    raw_time: str | None = None,
) -> dict[str, Any]:
    """将活动计划同步到 Google 日历；失败不抛异常，返回同步状态字典。"""
    enabled = os.environ.get("SW_GCAL_SYNC", "1").strip().lower()
    if enabled in {"0", "false", "off", "no"}:
        return {"synced": False, "skipped": True, "reason": "disabled"}

    event = build_calendar_event(project_name, act_dir, merged, raw_time=raw_time)
    if event is None:
        return {"synced": False, "skipped": True, "reason": "缺少有效的活动日期"}

    existing = _load_sync_state(act_dir)
    backend = os.environ.get("SW_GCAL_BACKEND", "auto").strip().lower()

    # 飞书同步开关：SW_FEISHU_CAL_SYNC=0/false/off/no 时关闭
    feishu_enabled = os.environ.get("SW_FEISHU_CAL_SYNC", "1").strip().lower()
    do_feishu_sync = feishu_enabled not in {"0", "false", "off", "no"}

    # 飞书同步独立于 Google backend，先执行飞书同步（即使 Google 失败也尝试飞书）
    feishu_res = {"backend": "feishu", "action": "created", "event_id": "", "html_link": ""}
    if do_feishu_sync:
        feishu_res = _sync_via_feishu(event, existing)

    # Google 同步：失败不阻断飞书同步，但飞书失败不影响 Google 返回结果
    try:
        if backend == "cli":
            res = _sync_via_cli(event, existing)
        else:
            try:
                res = _sync_via_mirror(event, existing)
            except Exception as mirror_exc:
                if backend == "mirror":
                    raise
                try:
                    res = _sync_via_cli(event, existing)
                except Exception:
                    raise mirror_exc

        # Google 同步成功：保存完整状态（包含飞书结果）
        state = {
            "calendar_id": res["calendar_id"],
            "event_id": res["event_id"],
            "html_link": res["html_link"],
            "backend": res["backend"],
            "summary": event["summary"],
            "start": event["start"],
            "end": event["end"],
            "all_day": event["allDay"],
            "synced_at": datetime.now().isoformat(timespec="seconds"),
            "feishu_event_id": feishu_res.get("event_id", ""),
            "feishu_html_link": feishu_res.get("html_link", ""),
            "feishu_error": feishu_res.get("error", ""),
        }
        _save_sync_state(act_dir, state)
        return {
            "synced": True,
            "action": res["action"],
            "backend": res["backend"],
            "event_id": res["event_id"],
            "html_link": res["html_link"],
            "summary": event["summary"],
            "start": event["start"],
            "end": event["end"],
            "all_day": event["allDay"],
            "feishu_event_id": feishu_res.get("event_id", ""),
            "feishu_html_link": feishu_res.get("html_link", ""),
            "feishu_error": feishu_res.get("error", ""),  # P2: 补齐返回字段
        }
    except Exception as exc:
        # Google 同步失败：仍保存飞书同步结果（若已执行）
        log.warning("日历同步失败 (%s/%s): %s", project_name, act_dir.name, exc)
        
        # 若飞书已同步，更新现有状态文件中的飞书字段
        if do_feishu_sync and feishu_res.get("event_id"):
            state = _load_sync_state(act_dir)
            if not state:
                # 无现有状态，创建最小状态记录飞书同步
                state = {
                    "summary": event["summary"],
                    "start": event["start"],
                    "end": event["end"],
                    "all_day": event["allDay"],
                    "synced_at": datetime.now().isoformat(timespec="seconds"),
                }
            state["feishu_event_id"] = feishu_res.get("event_id", "")
            state["feishu_html_link"] = feishu_res.get("html_link", "")
            state["feishu_error"] = feishu_res.get("error", "")
            _save_sync_state(act_dir, state)
        
        return {
            "synced": False,
            "error": str(exc),
            "summary": event["summary"],
            "start": event["start"],
            "end": event["end"],
            "feishu_event_id": feishu_res.get("event_id", ""),
            "feishu_error": feishu_res.get("error", ""),  # P2: 失败时也要返回飞书错误
        }
