"""ima_sync 纯逻辑测试：不连网、不连 IMA，_api / _cos_upload 全部 monkeypatch。"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "scripts"))

import ima_sync  # noqa: E402

PROJECT = "B社区激励资金项目"
ACT = "01-队伍招募与组建-第一期"
PUSHABLE = [
    "协议/花小帮邻里队-B社区矛盾纠纷预防与化解微治理项目协议.doc",
    "方案/花小帮邻里队-项目申报书-20260921.docx",
    f"活动/{ACT}/01-计划书-队伍招募与组建（第一期）.docx",
    f"活动/{ACT}/02-活动通知.docx",
    f"活动/{ACT}/05-满意度测评汇总表.docx",
    f"活动/{ACT}/06-总结报告.docx",
    f"活动/{ACT}/07-简报.docx",
    f"活动/{ACT}/08-决算表.docx",
]
DISTRACTORS = [
    f"活动/{ACT}/03-签到表-世纪朝阳.docx",
    f"活动/{ACT}/25-物资领取表-队伍招募与组建（第一期）.docx",
    f"活动/{ACT}/项目管理目录.docx",
    f"活动/{ACT}/活动目录.docx",
    f"活动/{ACT}/01-计划书-队伍招募与组建（第一期）.md",
    f"活动/{ACT}/activity.yaml",
    f"活动/{ACT}/_photos.json",
    f"活动/{ACT}/_01-队伍招募与组建-第一期-资料索引.md",
    f"活动/{ACT}/.trash/01-计划书.docx",
    f"活动/{ACT}/.preview/01-计划书.docx",
    "协议/花小帮邻里队-B社区矛盾纠纷预防与化解微治理项目协议.md",
    "_B社区激励资金项目-项目资料索引.md",
]


@pytest.fixture(autouse=True)
def _grant_all(monkeypatch):
    """默认给测试项目写权限，避免每个用例都连 PG 查授权。"""
    monkeypatch.setattr(ima_sync, "write_projects", lambda root=None: {PROJECT})


def _make_tree(root: Path) -> Path:
    base = root / "projects" / PROJECT
    for rel in PUSHABLE + DISTRACTORS:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 10)
    return base


def test_collect_only_whitelisted(tmp_path):
    _make_tree(tmp_path)
    items, skipped = ima_sync.collect(tmp_path)
    assert sorted(i["key"] for i in items) == sorted(f"{PROJECT}/{r}" for r in PUSHABLE)
    assert all(i["size"] == 10 for i in items)
    reasons = {s["key"]: s["reason"] for s in skipped}
    assert f"{PROJECT}/活动/{ACT}/03-签到表-世纪朝阳.docx" in reasons
    assert f"{PROJECT}/活动/{ACT}/25-物资领取表-队伍招募与组建（第一期）.docx" in reasons


def _ok(data=None):
    return {"code": 0, "msg": "成功", "data": data or {}}


def _patch_upload(monkeypatch, calls, repeated=False):
    def fake_api(name, body):
        calls.append((name, body))
        if name.endswith("get_knowledge_list"):
            return _ok({"knowledge_list": [], "is_end": True})
        if name.endswith("create_folder"):
            return _ok({"media_id": "folder_" + body["name"]})
        if name.endswith("check_repeated_names"):
            return _ok({"results": [{"name": body["params"][0]["name"], "is_repeated": repeated}]})
        if name.endswith("create_media"):
            return _ok({"media_id": "media_1", "cos_credential": {
                "secret_id": "s", "secret_key": "k", "token": "t",
                "bucket_name": "b", "region": "r", "cos_key": "ck",
                "start_time": 1, "expired_time": 2,
            }})
        if name.endswith("add_knowledge"):
            return _ok({"media_id": "media_1"})
        raise AssertionError(f"unexpected api {name}")

    monkeypatch.setattr(ima_sync, "_api", fake_api)
    monkeypatch.setattr(ima_sync, "_cos_upload", lambda *a, **k: None)


def test_ledger_same_size_skips_without_api(tmp_path, monkeypatch):
    """老账本只有 size、没有 sha256 时按 size 兼容跳过（升级过渡）。"""
    _make_tree(tmp_path)
    items, _ = ima_sync.collect(tmp_path)
    ledger = {"version": 1, "kb_id": ima_sync.DEFAULT_KB,
              "items": {i["key"]: {"size": i["size"]} for i in items}}
    ledger_path = tmp_path / "state" / "ledger.json"
    ledger_path.parent.mkdir(parents=True)
    ledger_path.write_text(json.dumps(ledger), encoding="utf-8")

    calls = []
    monkeypatch.setattr(ima_sync, "_api", lambda *a: calls.append(a) or _ok())
    rc = ima_sync.main(["--root", str(tmp_path), "--ledger", str(ledger_path)])
    assert rc == 0
    assert calls == []


def test_size_changed_uses_timestamped_name(tmp_path, monkeypatch):
    base = _make_tree(tmp_path)
    rel = PUSHABLE[1]
    target = base / rel
    target.write_bytes(b"y" * 20)          # 账本记 10，实际 20 → 新版
    key = f"{PROJECT}/{rel}"
    ledger_path = tmp_path / "state" / "ledger.json"
    ledger_path.parent.mkdir(parents=True)
    ledger_path.write_text(json.dumps({"version": 1, "kb_id": ima_sync.DEFAULT_KB,
                                       "items": {key: {"size": 10}}}), encoding="utf-8")

    calls = []
    _patch_upload(monkeypatch, calls, repeated=True)
    rc = ima_sync.main(["--root", str(tmp_path), "--ledger", str(ledger_path),
                        "--project", PROJECT])
    assert rc == 0
    names = [n for n, _ in calls]
    assert "openapi/wiki/v1/check_repeated_names" in names
    add = [b for n, b in calls if n.endswith("add_knowledge")
           and b["title"].startswith("花小帮邻里队-项目申报书-20260921")]
    assert len(add) == 1
    title = add[0]["title"]
    assert title.startswith("花小帮邻里队-项目申报书-20260921_")
    assert title.endswith(".docx")
    assert add[0]["file_info"]["file_name"] == title
    saved = json.loads(ledger_path.read_text(encoding="utf-8"))
    assert saved["items"][key]["size"] == 20


def test_existing_folder_reused(tmp_path, monkeypatch):
    _make_tree(tmp_path)
    calls = []

    def fake_api(name, body):
        calls.append((name, body))
        if name.endswith("get_knowledge_list"):
            return _ok({"knowledge_list": [
                {"media_id": "folder_" + n, "title": n, "media_type": 99}
                for n in (PROJECT, "协议", "方案", "报告", "其他", "活动", ACT)
            ], "is_end": True})
        if name.endswith("check_repeated_names"):
            return _ok({"results": [{"is_repeated": False}]})
        if name.endswith("create_media"):
            return _ok({"media_id": "m", "cos_credential": {
                "secret_id": "s", "secret_key": "k", "token": "t",
                "bucket_name": "b", "region": "r", "cos_key": "ck",
                "start_time": 1, "expired_time": 2}})
        if name.endswith("add_knowledge"):
            return _ok({"media_id": "m"})
        raise AssertionError(f"unexpected api {name}")

    monkeypatch.setattr(ima_sync, "_api", fake_api)
    monkeypatch.setattr(ima_sync, "_cos_upload", lambda *a, **k: None)
    rc = ima_sync.main(["--root", str(tmp_path), "--ledger", str(tmp_path / "l.json")])
    assert rc == 0
    assert not [n for n, _ in calls if n.endswith("create_folder")]


def test_list_never_calls_api(tmp_path, monkeypatch):
    _make_tree(tmp_path)

    def boom(*a, **k):
        raise AssertionError("--list 不应调用 _api")

    monkeypatch.setattr(ima_sync, "_api", boom)
    assert ima_sync.main(["--list", "--root", str(tmp_path)]) == 0


def test_one_failure_continues_and_exits_3(tmp_path, monkeypatch):
    _make_tree(tmp_path)
    calls = []

    def fake_api(name, body):
        calls.append((name, body))
        if name.endswith("get_knowledge_list"):
            return _ok({"knowledge_list": [], "is_end": True})
        if name.endswith("create_folder"):
            return _ok({"media_id": "folder_" + body["name"]})
        if name.endswith("check_repeated_names"):
            if body["params"][0]["name"].startswith("花小帮邻里队-B社区"):
                return {"code": 500, "msg": "服务端炸了", "data": {}}
            return _ok({"results": [{"is_repeated": False}]})
        if name.endswith("create_media"):
            return _ok({"media_id": "m", "cos_credential": {
                "secret_id": "s", "secret_key": "k", "token": "t",
                "bucket_name": "b", "region": "r", "cos_key": "ck",
                "start_time": 1, "expired_time": 2}})
        if name.endswith("add_knowledge"):
            return _ok({"media_id": "m"})
        raise AssertionError(f"unexpected api {name}")

    monkeypatch.setattr(ima_sync, "_api", fake_api)
    monkeypatch.setattr(ima_sync, "_cos_upload", lambda *a, **k: None)
    rc = ima_sync.main(["--root", str(tmp_path), "--ledger", str(tmp_path / "l.json")])
    assert rc == 3
    added = [b["title"] for n, b in calls if n.endswith("add_knowledge")]
    assert len(added) == len(PUSHABLE) - 1


def test_ledger_same_size_but_changed_content_is_resynced(tmp_path, monkeypatch):
    """2026-12-05 审计 P2：内容改了但字节数没变，必须重新同步（sha256 判定）。"""
    _make_tree(tmp_path)
    items, _ = ima_sync.collect(tmp_path)
    ledger = {"version": 1, "kb_id": ima_sync.DEFAULT_KB,
              "items": {i["key"]: {"size": i["size"], "sha256": "0" * 64}
                        for i in items}}
    ledger_path = tmp_path / "state" / "ledger.json"
    ledger_path.parent.mkdir(parents=True)
    ledger_path.write_text(json.dumps(ledger), encoding="utf-8")

    uploaded = []
    monkeypatch.setattr(ima_sync, "Folders", lambda *a, **k: type(
        "F", (), {"ensure_chain": lambda self, *x: ""})())

    def _sync(item, *a, **k):
        uploaded.append(item["key"])
        ledger["items"][item["key"]] = {"size": item["size"], "sha256": item["sha256"]}

    monkeypatch.setattr(ima_sync, "sync_file", _sync)
    rc = ima_sync.main(["--root", str(tmp_path), "--ledger", str(ledger_path)])
    assert rc == 0
    assert len(uploaded) == len(items), "内容变了却没有重新上传"


def test_unchanged_prefers_sha256():
    item = {"size": 10, "sha256": "a" * 64}
    assert ima_sync._unchanged({"size": 10, "sha256": "a" * 64}, item) is True
    assert ima_sync._unchanged({"size": 10, "sha256": "b" * 64}, item) is False
    # 老账本无 sha256，退回比 size
    assert ima_sync._unchanged({"size": 10}, item) is True


def test_cos_upload_keeps_secrets_out_of_argv(tmp_path, monkeypatch):
    """2026-12-05 审计 P2：secret-key/token 不得出现在子进程命令行里。"""
    seen = {}

    def _run(cmd, **kw):
        seen["argv"] = cmd
        seen["files"] = {Path(cmd[i + 1]).name: Path(cmd[i + 1]).read_text(encoding="utf-8")
                         for i, a in enumerate(cmd) if isinstance(a, str) and a.endswith("-file")
                         and Path(cmd[i + 1]).exists()}
        class R:
            returncode = 0
            stdout = stderr = ""
        return R()

    monkeypatch.setattr(ima_sync.subprocess, "run", _run)
    cred = {"secret_id": "AKID_FAKE_ID", "secret_key": "SECRET_KEY_VALUE",
            "token": "TOKEN_VALUE", "bucket_name": "b", "region": "r",
            "cos_key": "k", "start_time": "1", "expired_time": "2"}
    ima_sync._cos_upload(tmp_path / "x.docx", cred, "application/octet-stream")
    argv_text = " ".join(seen["argv"])
    assert "SECRET_KEY_VALUE" not in argv_text
    assert "TOKEN_VALUE" not in argv_text
    assert any(k.startswith("secret-key-") for k in seen["files"])
    assert any(k.startswith("token-") for k in seen["files"])


def test_collect_filters_projects_without_write(tmp_path):
    """2026-12-07：没有写权限授权的项目整目录不推，并留下跳过原因。"""
    _make_tree(tmp_path)
    other = tmp_path / "projects" / "同事项目"
    (other / "协议").mkdir(parents=True)
    (other / "协议" / "某协议.docx").write_bytes(b"x" * 10)

    items, skipped = ima_sync.collect(tmp_path, allowed={PROJECT})
    assert sorted(i["key"] for i in items) == sorted(f"{PROJECT}/{r}" for r in PUSHABLE)
    reasons = {s["key"]: s["reason"] for s in skipped}
    assert "写权限" in reasons["同事项目"]
    assert not any("同事项目/" in i["key"] for i in items)


def test_load_dsn_prefers_env_then_env_service(tmp_path, monkeypatch):
    monkeypatch.delenv("SOCIALWORK_DB_DSN", raising=False)
    (tmp_path / ".env.service").write_text(
        "OTHER=1\nSOCIALWORK_DB_DSN=host=h dbname=d\n", encoding="utf-8")
    assert ima_sync._load_dsn(tmp_path) == "host=h dbname=d"
    monkeypatch.setenv("SOCIALWORK_DB_DSN", "host=env dbname=d")
    assert ima_sync._load_dsn(tmp_path) == "host=env dbname=d"


def test_main_fails_closed_when_grant_check_unavailable(tmp_path, monkeypatch):
    """查不到写权限时整轮不同步、返回 2，且不落账本。"""
    _make_tree(tmp_path)

    def _boom(_root):
        raise RuntimeError("db down")

    monkeypatch.setattr(ima_sync, "write_projects", _boom)
    ledger = tmp_path / "state" / "ima_sync_ledger.json"
    assert ima_sync.main(["--root", str(tmp_path), "--ledger", str(ledger)]) == 2
    assert not ledger.exists()


def test_collect_v7_uses_original_filename_and_alias(tmp_path):
    """v7 同步应读取 PG + blobs/，并使用原文件名（而非 sha256 blob 名）和兼容别名目录。"""
    import sqlite3
    from engine.v7 import blob_store, db as v7_db, repo

    conn = sqlite3.connect(":memory:")
    v7_db.init_sqlite_v7(conn)
    broot = tmp_path / "blobs"

    proj = repo.create_project(conn, slug="short-a", name="A社区完整项目名")
    conn.execute("INSERT INTO v7_project_aliases(alias_name, project_id) VALUES (?, ?)", (PROJECT, proj["id"]))
    conn.commit()
    u = repo.create_unit(conn, project_id=proj["id"], title="茶话会-第一期", seq_no=3)

    a_brief = blob_store.put_blob(
        conn, b"PK-brief-bytes", orig_filename="07-简报.docx",
        project_id=proj["id"], unit_id=u["id"], blobs_root=broot,
    )
    a_md = blob_store.put_blob(
        conn, b"# md", orig_filename="07-简报.md",
        project_id=proj["id"], unit_id=u["id"], blobs_root=broot,
    )
    repo.upsert_deliverable(conn, project_id=proj["id"], unit_id=u["id"], deliverable_key="brief", current_asset_id=a_brief["id"])
    repo.upsert_deliverable(conn, project_id=proj["id"], unit_id=u["id"], deliverable_key="summary", current_asset_id=a_md["id"])

    items, skipped = ima_sync.collect_v7(tmp_path, allowed={PROJECT}, conn=conn)
    assert len(items) == 1
    it = items[0]
    assert it["key"] == f"{PROJECT}/活动/03-茶话会-第一期/07-简报.docx"
    assert it["upload_name"] == "07-简报.docx"
    assert it["path"].endswith(".docx") and it["upload_name"] != Path(it["path"]).name
    assert any("格式 .md 不同步" in s["reason"] for s in skipped)
