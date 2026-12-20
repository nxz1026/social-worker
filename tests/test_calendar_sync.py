from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from api.shared import calendar_sync as cs  # noqa: E402


def test_is_plan_template():
    assert cs.is_plan_template("活动计划书") is True
    assert cs.is_plan_template("周报") is False


@pytest.mark.parametrize("raw,merged,expect", [
    ("2026-12-20 14:00-15:30", {"活动时间": "2026年12月20日"}, ("2026-12-20T14:00:00", "2026-12-20T15:30:00", False)),
    (None, {"活动时间": "2026年12月25日"}, ("2026-12-25", "2026-12-26", True)),
    (None, {}, None),
])
def test_parse_activity_datetime(raw, merged, expect):
    assert cs.parse_activity_datetime(raw, merged) == expect


def test_sync_create_then_update_and_404_recreate(tmp_path, monkeypatch):
    """Google 同步：POST 创建、PATCH 更新、404 自动回退 POST。"""
    calls: list[tuple[str, str, dict]] = []

    def fake_http(method: str, url: str, payload: dict, timeout: float = 5.0):
        calls.append((method, url, payload))
        if method == "POST":
            return 200, {"event": {"id": f"ev_{len(calls)}", "htmlLink": "https://cal.test/e1"}}
        if method == "PATCH" and len(calls) == 2:
            return 200, {"event": {"id": "ev_1", "htmlLink": "https://cal.test/e1"}}
        raise RuntimeError("HTTP 404: Not Found")

    def fake_feishu(event, existing):
        return {"backend": "feishu", "event_id": "fe_test", "html_link": ""}

    monkeypatch.setenv("SW_GCAL_SYNC", "1")
    monkeypatch.setenv("SW_GCAL_BACKEND", "mirror")
    monkeypatch.setattr(cs, "_http_json", fake_http)
    monkeypatch.setattr(cs, "_sync_via_feishu", fake_feishu)

    act_dir = tmp_path / "01-健康讲座"
    act_dir.mkdir()
    merged = {
        "项目名称": "惠民项目",
        "活动名称": "01-长者健康讲座",  # 模拟目录序号前缀，验证标题精简
        "活动时间": "2026年12月20日",
        "活动地点": "社区活动室",
        "服务对象": "社区长者",
        "预计人数": "30",
        "活动目的内容": "提升长者冬季防寒意识。",
    }

    r1 = cs.sync_activity_calendar("惠民项目", act_dir, merged, raw_time="2026-12-20 14:00-15:30")
    assert r1["synced"] is True
    assert r1["action"] == "created"
    assert r1["event_id"] == "ev_1"
    assert calls[0][0] == "POST"
    # 标题从简：去掉活动名的目录序号前缀「01-」，只留「时间 · 地点 · 活动名」
    assert calls[0][2]["summary"] == "12/20 14:00-15:30 · 社区活动室 · 长者健康讲座"
    assert calls[0][2]["description"] == "时间：2026-12-20 14:00-15:30\n地点：社区活动室\n事情：长者健康讲座"
    assert (act_dir / cs.SYNC_STATE_FILE).is_file()

    # 第二次生成走 PATCH 更新，不重复建日程
    r2 = cs.sync_activity_calendar("惠民项目", act_dir, merged, raw_time="2026-12-20 14:30-16:00")
    assert r2["synced"] is True
    assert r2["action"] == "updated"
    assert calls[1][0] == "PATCH"
    assert "/ev_1" in calls[1][1]

    # 第三次假设日历上被删了（PATCH 404），自动回退 POST 重建
    r3 = cs.sync_activity_calendar("惠民项目", act_dir, merged, raw_time="2026-12-20 14:30-16:00")
    assert r3["synced"] is True
    assert r3["action"] == "created"
    assert calls[2][0] == "PATCH"
    assert calls[3][0] == "POST"


def test_sync_failure_does_not_raise(tmp_path, monkeypatch):
    """Google 同步失败时捕获异常，不抛到上层。"""
    def boom(*args, **kwargs):
        raise RuntimeError("connection refused")

    def fake_feishu(event, existing):
        return {"backend": "feishu", "event_id": "", "html_link": "", "error": "feishu disabled"}

    monkeypatch.setenv("SW_GCAL_SYNC", "1")
    monkeypatch.setenv("SW_GCAL_BACKEND", "mirror")
    monkeypatch.setattr(cs, "_http_json", boom)
    monkeypatch.setattr(cs, "_sync_via_feishu", fake_feishu)

    act_dir = tmp_path / "02-邻里节"
    act_dir.mkdir()
    r = cs.sync_activity_calendar("惠民项目", act_dir, {"活动名称": "邻里节", "活动时间": "2026-12-25"})
    assert r["synced"] is False
    assert "connection refused" in r["error"]


def test_sync_via_cli_backend(tmp_path, monkeypatch):
    """gcalendar CLI 后端同步：构造命令正确、解析输出正确。"""
    ran: list[list[str]] = []

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"id": "cli_ev_9", "htmlLink": "https://cal.test/cli9"})
        stderr = ""

    def fake_run(cmd, capture_output=True, text=True, timeout=15):
        ran.append(cmd)
        return FakeProc()

    def fake_feishu(event, existing):
        return {"backend": "feishu", "event_id": "fe_cli", "html_link": ""}

    monkeypatch.setenv("SW_GCAL_SYNC", "1")
    monkeypatch.setenv("SW_GCAL_BACKEND", "cli")
    monkeypatch.setenv("SW_GCAL_CLI", "/usr/local/bin/gcalendar")
    monkeypatch.setattr(cs.subprocess, "run", fake_run)
    monkeypatch.setattr(cs, "_sync_via_feishu", fake_feishu)

    act_dir = tmp_path / "03-茶话会"
    act_dir.mkdir()
    r = cs.sync_activity_calendar("惠民项目", act_dir, {"活动名称": "茶话会", "活动时间": "2026-12-26"})
    assert r["synced"] is True
    assert r["backend"] == "gcalendar_cli"
    assert r["event_id"] == "cli_ev_9"
    assert ran[0][:3] == ["/usr/local/bin/gcalendar", "mutate", "create"]
    assert "--all-day" in ran[0]


def test_sync_via_feishu_backend(tmp_path, monkeypatch):
    """飞书日历同步：lark-cli +create 被正确调用并解析 event_id。"""
    ran: list[list[str]] = []

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"ok": True, "data": {"event_id": "fe_1", "htmlLink": "https://cal.test/e1"}})
        stderr = ""

    def fake_run(cmd, capture_output=True, text=True, timeout=30):
        ran.append(cmd)
        return FakeProc()

    monkeypatch.setenv("SW_GCAL_SYNC", "1")
    monkeypatch.setenv("SW_GCAL_BACKEND", "mirror")  # 走 mirror (被 mock)，不影响飞书
    monkeypatch.setattr(cs, "_http_json", lambda *a, **kw: (200, {"event": {"id": "ev_g", "htmlLink": "https://cal.test/g"}}))
    monkeypatch.setattr(cs.subprocess, "run", fake_run)

    act_dir = tmp_path / "05-飞书测试"
    act_dir.mkdir()
    r = cs.sync_activity_calendar("惠民项目", act_dir, {"活动名称": "飞书测试", "活动时间": "2026-12-27 10:00-11:00"})
    assert r["synced"] is True
    assert r["event_id"] == "ev_g"  # Google event
    assert r["feishu_event_id"] == "fe_1"
    # lark-cli 命令应包含 lark-cli calendar +create
    assert ran[0][:4] == ["lark-cli", "calendar", "+create", "--summary"]
    # 时间带 +08:00 偏移
    assert "--start" in ran[0] and ran[0][ran[0].index("--start") + 1] == "2026-12-27T10:00:00+08:00"
    # state 文件记录飞书 event_id
    state = json.loads((act_dir / cs.SYNC_STATE_FILE).read_text(encoding="utf-8"))
    assert state["feishu_event_id"] == "fe_1"


def test_sync_feishu_failure_does_not_break_google(tmp_path, monkeypatch):
    """飞书同步失败不影响 Google 同步结果，只记录 feishu_error。"""
    calls: list[tuple[str, str, dict]] = []

    def fake_http(method: str, url: str, payload: dict, timeout: float = 5.0):
        calls.append((method, url, payload))
        return 200, {"event": {"id": "ev_g2", "htmlLink": "https://cal.test/g2"}}

    class FakeProc:
        returncode = 1
        stdout = ""
        stderr = "lark-cli: not logged in"

    monkeypatch.setenv("SW_GCAL_SYNC", "1")
    monkeypatch.setenv("SW_GCAL_BACKEND", "mirror")
    monkeypatch.setattr(cs, "_http_json", fake_http)
    monkeypatch.setattr(cs.subprocess, "run", lambda *a, **kw: FakeProc())

    act_dir = tmp_path / "06-飞书失败"
    act_dir.mkdir()
    r = cs.sync_activity_calendar("惠民项目", act_dir, {"活动名称": "飞书失败", "活动时间": "2026-12-28"})
    assert r["synced"] is True  # Google 同步成功
    assert r["event_id"] == "ev_g2"
    assert r["feishu_event_id"] == ""  # 飞书失败，event_id 为空
    # state 文件记录 feishu_error
    state = json.loads((act_dir / cs.SYNC_STATE_FILE).read_text(encoding="utf-8"))
    assert state["feishu_event_id"] == ""
    assert "lark-cli 失败" in state["feishu_error"]


def test_sync_via_feishu_direct(tmp_path, monkeypatch):
    """直接调用 _sync_via_feishu：构造的 lark-cli 命令正确、输出解析正确。"""
    ran: list[list[str]] = []

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"ok": True, "data": {"event_id": "fe_direct", "htmlLink": "https://fe.test/e1"}})
        stderr = ""

    monkeypatch.setattr(cs.subprocess, "run", lambda cmd, **kw: (ran.append(cmd) or FakeProc()))

    event = {
        "summary": "测试活动",
        "start": "2026-12-29T10:00:00",
        "end": "2026-12-29T11:00:00",
        "allDay": False,
        "timeZone": "Asia/Shanghai",
    }
    r = cs._sync_via_feishu(event, {})
    assert r["backend"] == "feishu"
    assert r["event_id"] == "fe_direct"
    assert r["html_link"] == "https://fe.test/e1"
    cmd = ran[0]
    assert cmd[0:3] == ["lark-cli", "calendar", "+create"]
    assert "--start" in cmd and cmd[cmd.index("--start") + 1] == "2026-12-29T10:00:00+08:00"
    assert "--end" in cmd and cmd[cmd.index("--end") + 1] == "2026-12-29T11:00:00+08:00"
    # lark-cli calendar +create 不支持 --location 标志，不应出现在命令里
    assert "--location" not in cmd


def test_sync_via_feishu_failure_returns_error(tmp_path, monkeypatch):
    """lark-cli 返回非零退出码时 _sync_via_feishu 返回 error 字段，不抛异常。"""
    class FakeProc:
        returncode = 1
        stdout = ""
        stderr = "boom: lark-cli not found"

    monkeypatch.setattr(cs.subprocess, "run", lambda cmd, **kw: FakeProc())

    event = {
        "summary": "测试",
        "start": "2026-12-30T10:00:00",
        "end": "2026-12-30T11:00:00",
        "allDay": False,
        "timeZone": "Asia/Shanghai",
    }
    r = cs._sync_via_feishu(event, {})
    assert r["backend"] == "feishu"
    assert r["event_id"] == ""
    assert "lark-cli 失败" in r["error"]


def test_sync_all_day_event_midnight_iso(tmp_path, monkeypatch):
    """全天事件传显式午夜 ISO（YYYY-MM-DDT00:00:00+08:00）。

    lark-cli 裸日期会被转成「当天08:00→次日07:59」定时事件，飞书按含首尾
    渲染导致跨多天；显式午夜传法时间戳精确，飞书按单日全天渲染。
    """
    ran: list[list[str]] = []

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"ok": True, "data": {"event_id": "fe_allday", "htmlLink": ""}})
        stderr = ""

    def fake_run(cmd, capture_output=True, text=True, timeout=30):
        ran.append(cmd)
        return FakeProc()

    monkeypatch.setenv("SW_GCAL_SYNC", "1")
    monkeypatch.setenv("SW_GCAL_BACKEND", "mirror")
    monkeypatch.setattr(cs, "_http_json", lambda *a, **kw: (200, {"event": {"id": "ev_g", "htmlLink": ""}}))
    monkeypatch.setattr(cs.subprocess, "run", fake_run)

    act_dir = tmp_path / "07-乒乓球比赛"
    act_dir.mkdir()
    r = cs.sync_activity_calendar("惠民项目", act_dir, {"活动名称": "07-乒乓球比赛", "活动时间": "2026-12-31"})
    assert r["synced"] is True
    # 全天事件：start/end 都是显式午夜 ISO；end 为排他日界（次日 0 点）
    assert ran[0][ran[0].index("--start") + 1] == "2026-12-31T00:00:00+08:00"
    assert ran[0][ran[0].index("--end") + 1] == "2027-01-01T00:00:00+08:00"
    # 标题不带「全天」字样、活动名去掉序号前缀（飞书原生按全天渲染）
    assert ran[0][ran[0].index("--summary") + 1] == "12/31 · 待定地点 · 乒乓球比赛"


def test_sync_via_feishu_update_when_event_id_exists(tmp_path, monkeypatch):
    """已有 feishu_event_id 时走 +update（幂等），而非重复 +create。"""
    ran: list[list[str]] = []

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"ok": True, "data": {"event_id": "fe_exist", "htmlLink": ""}})
        stderr = ""

    def fake_run(cmd, capture_output=True, text=True, timeout=30):
        ran.append(cmd)
        return FakeProc()

    monkeypatch.setattr(cs.subprocess, "run", fake_run)

    event = {
        "summary": "12/20 09:00-11:00 · 七彩花都B2 · 居民共治公益活动",
        "start": "2026-12-20T09:00:00",
        "end": "2026-12-20T11:00:00",
        "allDay": False,
        "timeZone": "Asia/Shanghai",
    }
    r = cs._sync_via_feishu(event, {"feishu_event_id": "fe_exist"})
    assert r["action"] == "updated"
    assert r["event_id"] == "fe_exist"
    cmd = ran[0]
    assert cmd[:3] == ["lark-cli", "calendar", "+update"]
    # lark-cli +update 的 event_id 是标志参数：--event-id <id>
    assert "--event-id" in cmd and cmd[cmd.index("--event-id") + 1] == "fe_exist"
    assert "--summary" in cmd and cmd[cmd.index("--summary") + 1] == event["summary"]
    assert cmd[cmd.index("--start") + 1] == "2026-12-20T09:00:00+08:00"


def test_sync_google_failure_still_syncs_feishu(tmp_path, monkeypatch):
    """Google 同步失败（mirror/cli 全挂）时飞书照常同步并记录状态。"""
    fe_ran: list[list[str]] = []

    class FakeProc:
        returncode = 0
        stdout = json.dumps({"ok": True, "data": {"event_id": "fe_only", "htmlLink": ""}})
        stderr = ""

    def fake_run(cmd, capture_output=True, text=True, timeout=30):
        # 只有飞书同步会调 lark-cli；Google 的 cli 回退调 gcalendar 直接失败
        fe_ran.append(cmd)
        return FakeProc()

    monkeypatch.setenv("SW_GCAL_SYNC", "1")
    monkeypatch.setenv("SW_GCAL_BACKEND", "auto")  # mirror 失败后回退 cli，cli 也失败
    monkeypatch.setattr(cs, "_http_json", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("HTTP 500: boom")))
    monkeypatch.setattr(cs, "_find_gcalendar_bin", lambda: None)  # cli 兜底也不可用
    monkeypatch.setattr(cs.subprocess, "run", fake_run)

    act_dir = tmp_path / "08-飞书独立"
    act_dir.mkdir()
    r = cs.sync_activity_calendar("惠民项目", act_dir, {"活动名称": "08-独立验证", "活动时间": "2027-01-05 10:00-11:00"})
    assert r["synced"] is False  # Google 失败
    assert "HTTP 500" in r["error"]
    assert r["feishu_event_id"] == "fe_only"  # 飞书成功
    assert r["feishu_error"] == ""
    # 状态文件记录了飞书结果（Google 失败路径）
    state = json.loads((act_dir / cs.SYNC_STATE_FILE).read_text(encoding="utf-8"))
    assert state["feishu_event_id"] == "fe_only"
    # 标题去掉目录序号前缀
    assert fe_ran[0][fe_ran[0].index("--summary") + 1] == "1/5 10:00-11:00 · 待定地点 · 独立验证"


def test_sync_feishu_disabled_switch(tmp_path, monkeypatch):
    """SW_FEISHU_CAL_SYNC=0 时完全不调 lark-cli。"""
    ran: list[list[str]] = []

    monkeypatch.setenv("SW_GCAL_SYNC", "1")
    monkeypatch.setenv("SW_GCAL_BACKEND", "mirror")
    monkeypatch.setenv("SW_FEISHU_CAL_SYNC", "0")
    monkeypatch.setattr(cs, "_http_json", lambda *a, **kw: (200, {"event": {"id": "ev_g", "htmlLink": ""}}))
    monkeypatch.setattr(cs.subprocess, "run", lambda *a, **kw: ran.append(a[0]) or type("P", (), {"returncode": 0, "stdout": "{}", "stderr": ""})())

    act_dir = tmp_path / "09-飞书关闭"
    act_dir.mkdir()
    r = cs.sync_activity_calendar("惠民项目", act_dir, {"活动名称": "关闭验证", "活动时间": "2027-01-06"})
    assert r["synced"] is True
    assert r["feishu_event_id"] == ""
    assert ran == []  # 没有任何 subprocess 调用


def test_normalize_all_day_end():
    """全天 end 归一：同日→次日；已是次日→原样。"""
    assert cs._normalize_all_day_end("2026-12-22", "2026-12-22") == "2026-12-23"
    assert cs._normalize_all_day_end("2026-12-22", "2026-12-23") == "2026-12-23"