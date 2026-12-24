"""M2 Office/WPS + 飞书深度融合单元测试。"""
from __future__ import annotations

import asyncio
import io
from pathlib import Path

import openpyxl
import pytest
from fastapi import HTTPException, UploadFile

from api.routes import assets as assets_routes
from api.routes import client_ops
from api.routes import feishu_field as ff_routes
from engine import feishu_client as fc


class _FakeReq:
    def __init__(self, host: str = "127.0.0.1"):
        self.client = type("C", (), {"host": host})()
        self.headers = {}


async def _drain_stream(resp) -> bytes:
    buf = bytearray()
    async for chunk in resp.body_iterator:
        if isinstance(chunk, str):
            buf.extend(chunk.encode("utf-8"))
        else:
            buf.extend(chunk)
    return bytes(buf)


@pytest.fixture(autouse=True)
def _clean_mem(monkeypatch):
    from api import state as api_state
    monkeypatch.setattr(api_state, "PG_DSN", "sqlite:///:memory:")
    client_ops.reset_memory_store()
    yield
    client_ops.reset_memory_store()


def test_desktop_events_push_and_poll():
    u1 = {"id": 10, "username": "s1", "role": "editor"}
    u2 = {"id": 20, "username": "s2", "role": "editor"}

    client_ops.push_desktop_event(
        10,
        kind="feishu_field_sync",
        title="飞书收到新速记",
        body="实到 32 人",
        route="#/project/p/activity/a",
    )
    client_ops.push_desktop_event(
        20,
        kind="workflow_rejected",
        title="督导驳回",
        body="缺签字扫描件",
    )

    r1 = client_ops.api_client_events_poll(limit=10, user=u1)
    assert len(r1["events"]) == 1
    assert r1["events"][0]["kind"] == "feishu_field_sync"
    # 消费后再次轮询为空
    assert client_ops.api_client_events_poll(limit=10, user=u1)["events"] == []

    r2 = client_ops.api_client_events_poll(limit=10, user=u2)
    assert len(r2["events"]) == 1
    assert r2["events"][0]["kind"] == "workflow_rejected"


def test_satisfaction_excel_roundtrip(tmp_path: Path, monkeypatch):
    act_dir = tmp_path / "01-测试活动"
    act_dir.mkdir(parents=True)
    monkeypatch.setattr(assets_routes, "activity_meta_or_404", lambda n, d, u, write=False: (act_dir, {"name": n}))

    user = {"id": 1, "username": "admin", "role": "admin", "projects": {"p": "write"}}

    # 造一个带 2 行评分的 xlsx 上传导入
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["文件名", "分数(0-100)", "三题满意(是/否)", "意见建议(选填)"])
    ws.append(["q1.jpg", 95, "是", "很好"])
    ws.append(["q2.jpg", 70, "否", "时间略短"])
    raw = io.BytesIO()
    wb.save(raw)
    raw.seek(0)

    up = UploadFile(filename="scores.xlsx", file=raw)
    res = asyncio.run(assets_routes.api_sat_import_xlsx("p", "01-测试活动", file=up, user=user))
    assert res["ok"] is True
    assert res["count"] == 2
    assert res["stats"]["份数"] == 2
    assert res["stats"]["总得分"] == 165

    # 再导出应包含刚刚写入的两行
    resp = assets_routes.api_sat_export_xlsx("p", "01-测试活动", user=user)
    out_bytes = asyncio.run(_drain_stream(resp))
    wb2 = openpyxl.load_workbook(io.BytesIO(out_bytes), data_only=True)
    rows = list(wb2.active.iter_rows(values_only=True))
    assert len(rows) == 3
    assert rows[1][0] == "q1.jpg" and rows[1][1] == 95 and rows[1][2] == "是"
    assert rows[2][0] == "q2.jpg" and rows[2][1] == 70 and rows[2][2] == "否"


def test_send_feishu_and_import_minutes(tmp_path: Path, monkeypatch):
    act_dir = tmp_path / "01-议事会"
    act_dir.mkdir(parents=True)
    (act_dir / "01-计划书.docx").write_bytes(b"docx-content")

    monkeypatch.setattr(ff_routes, "activity_meta_or_404", lambda n, d, u, write=False: (act_dir, {"name": n}))
    sent = []
    monkeypatch.setattr(fc, "send_file", lambda oid, data, fn: (sent.append((oid, len(data), fn)), "om_123")[1])

    user = {"id": 1, "username": "u1", "real_name": "张社工", "role": "editor", "projects": {"p": "write"}}

    # 1. 未传 open_id 且未绑定 → 400
    with pytest.raises(HTTPException) as exc:
        ff_routes.api_send_activity_file_feishu(
            "p", "01-议事会", ff_routes.SendFeishuBody(path="01-计划书.docx"), _FakeReq(), user=user, conn=None
        )
    assert exc.value.status_code == 400

    # 2. 传 open_id → 发送成功
    r_send = ff_routes.api_send_activity_file_feishu(
        "p", "01-议事会",
        ff_routes.SendFeishuBody(path="01-计划书.docx", open_id="ou_test_user"),
        _FakeReq(),
        user=user,
        conn=None,
    )
    assert r_send["ok"] is True
    assert r_send["message_id"] == "om_123"
    assert sent == [("ou_test_user", len(b"docx-content"), "01-计划书.docx")]

    # 3. 妙记导入高敏 PII → 400
    fake_id = "110101" + "19900101" + "1234"
    with pytest.raises(HTTPException) as exc2:
        ff_routes.api_import_feishu_minutes(
            "p", "01-议事会",
            ff_routes.ImportMinutesBody(content=f"参会居民身份证 {fake_id}"),
            _FakeReq(),
            user=user,
            conn=None,
        )
    assert exc2.value.status_code == 400

    # 4. 妙记正常导入并掩码手机号
    r_min = ff_routes.api_import_feishu_minutes(
        "p", "01-议事会",
        ff_routes.ImportMinutesBody(title="议事会纪要", content="实到 28 人，联系人 13800138000"),
        _FakeReq(),
        user=user,
        conn=None,
    )
    assert r_min["ok"] is True
    assert r_min["note"]["source"] == "feishu_minutes"
    assert "138****8000" in r_min["note"]["text"]
    assert "13800138000" not in r_min["note"]["text"]


def test_build_review_card_and_file_type():
    card = fc.build_review_card(
        project="惠民", activity="08-端午", submitter="张社工", summary="14/14 齐", link="https://shegong.me/app/"
    )
    assert card["header"]["title"]["content"] == "活动材料待督导审阅"
    assert card["elements"][1]["actions"][0]["url"] == "https://shegong.me/app/"
    assert fc._feishu_file_type("a.docx") == "doc"
    assert fc._feishu_file_type("b.xlsx") == "xls"
    assert fc._feishu_file_type("c.pdf") == "pdf"
    assert fc._feishu_file_type("d.zip") == "stream"
