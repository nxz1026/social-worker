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
        project="A社区", activity="08-端午", submitter="张社工", summary="14/14 齐", link="https://shegong.me/app/"
    )
    assert card["header"]["title"]["content"] == "活动材料待督导审阅"
    assert card["elements"][1]["actions"][0]["url"] == "https://shegong.me/app/"
    assert fc._feishu_file_type("a.docx") == "doc"
    assert fc._feishu_file_type("b.xlsx") == "xls"
    assert fc._feishu_file_type("c.pdf") == "pdf"
    assert fc._feishu_file_type("d.zip") == "stream"


def test_overwrite_backup_cooldown_dedup_and_retention(tmp_path: Path):
    import hashlib
    from datetime import datetime, timedelta
    from api.services.activity_files import backup_file_before_overwrite
    from api.state import TZ

    act_dir = tmp_path / "01-计划活动"
    act_dir.mkdir()
    doc = act_dir / "01-计划书.docx"
    doc.write_bytes(b"v1")

    # 造一个用户手动软删除的历史子目录，确保裁剪逻辑绝不触碰
    manual_dir = act_dir / ".trash" / "20261201-090000"
    manual_dir.mkdir(parents=True)
    manual_file = manual_dir / "手动删除文件.docx"
    manual_file.write_bytes(b"manual")

    t0 = datetime(2026, 12, 24, 21, 0, 0, tzinfo=TZ)

    # 1) 首次覆盖（v1 → v2）：新建第 1 份备份
    sha_v2 = hashlib.sha256(b"v2").hexdigest()
    b1, c1 = backup_file_before_overwrite(act_dir, doc, new_sha256=sha_v2, now=t0)
    assert c1 is True
    assert b1 == ".trash/20261224-210000_01-计划书.docx"
    assert (act_dir / b1).read_bytes() == b"v1"
    doc.write_bytes(b"v2")

    # 2) 10 秒后再次覆盖（v2 → v3）：命中 10 分钟冷却期，复用第 1 份快照
    sha_v3 = hashlib.sha256(b"v3").hexdigest()
    b2, c2 = backup_file_before_overwrite(act_dir, doc, new_sha256=sha_v3, now=t0 + timedelta(seconds=10))
    assert c2 is False
    assert b2 == b1
    assert len([p for p in (act_dir / ".trash").iterdir() if p.is_file()]) == 1
    assert (act_dir / b1).read_bytes() == b"v1"
    doc.write_bytes(b"v3")

    # 3) 内容完全相同（v3 → v3，哪怕已过冷却期）：不新建备份
    b_same, c_same = backup_file_before_overwrite(act_dir, doc, new_sha256=sha_v3, now=t0 + timedelta(minutes=30))
    assert c_same is False
    assert b_same == b1
    assert len([p for p in (act_dir / ".trash").iterdir() if p.is_file()]) == 1

    # 4) 冷却期外连续覆盖 4 次：加上第 1 份共 5 份，自动裁剪仅保留最近 3 份
    for i in range(1, 5):
        new_bytes = f"v{i + 3}".encode("utf-8")
        new_sha = hashlib.sha256(new_bytes).hexdigest()
        b_i, c_i = backup_file_before_overwrite(
            act_dir, doc, new_sha256=new_sha, now=t0 + timedelta(minutes=20 * i)
        )
        assert c_i is True
        doc.write_bytes(new_bytes)

    kept = sorted(p.name for p in (act_dir / ".trash").iterdir() if p.is_file())
    assert len(kept) == 3
    assert kept == [
        "20261224-214000_01-计划书.docx",
        "20261224-220000_01-计划书.docx",
        "20261224-222000_01-计划书.docx",
    ]
    # 手动软删除子目录不受影响
    assert manual_file.is_file() and manual_file.read_bytes() == b"manual"


def test_tidy_plan_and_apply_accepts_int_item_numbers(tmp_path: Path, monkeypatch):
    from engine import tidy as tidy_engine

    act_dir = tmp_path / "12-安全隐患专项排查"
    act_dir.mkdir()
    (act_dir / "12-发票.pdf").write_bytes(b"pdf1")
    (act_dir / "13-宣传海报.pdf").write_bytes(b"pdf2")

    raw_plan = tidy_engine.plan(act_dir)
    assert any(isinstance(a.get("item"), int) for a in raw_plan["actions"])

    user = {"id": 1, "username": "admin", "role": "admin", "projects": {"p": "write"}}
    monkeypatch.setattr(assets_routes, "activity_meta_or_404", lambda n, d, u, write=False: (act_dir, {"name": n}))
    monkeypatch.setattr(assets_routes._audit_mod, "audit", lambda *a, **kw: None)

    plan_out = assets_routes.api_activity_tidy_plan("p", "12-安全隐患专项排查", user=user)
    validated_plan = assets_routes.TidyPlanResponse.model_validate(plan_out)
    assert len(validated_plan.actions) == len(raw_plan["actions"])
    dumped_actions = [a.model_dump(by_alias=True, exclude_none=True) for a in validated_plan.actions]

    apply_body = assets_routes.TidyApplyBody.model_validate({"actions": dumped_actions})
    apply_out = assets_routes.api_activity_tidy_apply(
        "p", "12-安全隐患专项排查", _FakeReq(), body=apply_body, user=user, conn=None
    )
    validated_apply = assets_routes.TidyApplyResponse.model_validate(apply_out)
    assert validated_apply.moved == len(validated_plan.actions)
    assert validated_apply.errors == []


def test_upload_auto_classify_routes_images_and_reuses_dirs(tmp_path: Path, monkeypatch):
    act_dir = tmp_path / "01-消防培训"
    act_dir.mkdir()
    (act_dir / "10-物资照片资料").mkdir()
    (act_dir / "11-活动照片资料").mkdir()

    monkeypatch.setattr(assets_routes, "activity_meta_or_404", lambda n, d, u, write=False: (act_dir, {"name": n}))
    monkeypatch.setattr(assets_routes, "_check_activity_code_owner", lambda n, d: None)
    monkeypatch.setattr(assets_routes._audit_mod, "audit", lambda *a, **kw: None)
    user = {"id": 1, "username": "admin", "role": "admin", "projects": {"p": "write"}}

    # 发票图 → 自动创建 12-发票照片/
    r_inv = assets_routes.api_activity_upload(
        "p", "01-消防培训", file=UploadFile(filename="发票照片.jpg", file=io.BytesIO(b"inv")),
        sub="", create_sub=False, overwrite=False, auto_classify=True, expected_sha256="", user=user, conn=None,
    )
    assert r_inv["path"] == "12-发票照片/发票照片.jpg"

    # 物资图 → 复用已有 10-物资照片资料/
    r_mat = assets_routes.api_activity_upload(
        "p", "01-消防培训", file=UploadFile(filename="横幅.jpg", file=io.BytesIO(b"mat")),
        sub="", create_sub=False, overwrite=False, auto_classify=True, expected_sha256="", user=user, conn=None,
    )
    assert r_mat["path"] == "10-物资照片资料/横幅.jpg"

    # 签字主件 → 保留根目录
    r_sig = assets_routes.api_activity_upload(
        "p", "01-消防培训", file=UploadFile(filename="03-签到表.jpg", file=io.BytesIO(b"sig")),
        sub="", create_sub=False, overwrite=False, auto_classify=True, expected_sha256="", user=user, conn=None,
    )
    assert r_sig["path"] == "03-签到表.jpg"


def test_upload_overwrite_expected_sha256_conflict_409(tmp_path: Path, monkeypatch):
    import hashlib

    act_dir = tmp_path / "01-议事"
    act_dir.mkdir()
    doc = act_dir / "01-计划书.docx"
    doc.write_bytes(b"ai-new-version")
    stale_sha = hashlib.sha256(b"old-wps-base").hexdigest()
    fresh_sha = hashlib.sha256(b"ai-new-version").hexdigest()

    monkeypatch.setattr(assets_routes, "activity_meta_or_404", lambda n, d, u, write=False: (act_dir, {"name": n}))
    monkeypatch.setattr(assets_routes, "_check_activity_code_owner", lambda n, d: None)
    monkeypatch.setattr(assets_routes._audit_mod, "audit", lambda *a, **kw: None)
    user = {"id": 1, "username": "admin", "role": "admin", "projects": {"p": "write"}}

    # 远端已变 → 返回 409 且不覆盖新版
    with pytest.raises(HTTPException) as exc:
        assets_routes.api_activity_upload(
            "p", "01-议事", file=UploadFile(filename="01-计划书.docx", file=io.BytesIO(b"stale-wps-edit")),
            sub="", create_sub=False, overwrite=True, auto_classify=False, expected_sha256=stale_sha, user=user, conn=None,
        )
    assert exc.value.status_code == 409
    assert doc.read_bytes() == b"ai-new-version"

    # 基准哈希一致 → 正常覆盖
    r_ok = assets_routes.api_activity_upload(
        "p", "01-议事", file=UploadFile(filename="01-计划书.docx", file=io.BytesIO(b"merged-edit")),
        sub="", create_sub=False, overwrite=True, auto_classify=False, expected_sha256=fresh_sha, user=user, conn=None,
    )
    assert r_ok["path"] == "01-计划书.docx"
    assert doc.read_bytes() == b"merged-edit"
