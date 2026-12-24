"""Stage D 测试：api/ 直调 engine/{cognee_client,reconcile_ops,delete_ops}。"""

from __future__ import annotations

import io
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

_REPO = Path(__file__).resolve().parent.parent
os.environ.setdefault("SOCIAL_WORK_ROOT", str(_REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x"
)
for _p in (str(_REPO), str(_REPO / "api")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from api.routes import docs as docs_routes
from api.routes import kb as kb_routes
from api.routes import misc as misc_routes
from engine import cognee_client, delete_ops, reconcile_ops


class _FakeResp:
    def __init__(self, payload):
        self._buf = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._buf

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def test_cognee_search_text_formats_and_handles_timeout(monkeypatch):
    monkeypatch.setattr(cognee_client, "load_key_safe", lambda: "test-key")
    monkeypatch.setattr(
        cognee_client.urllib.request,
        "urlopen",
        lambda req, timeout=120: _FakeResp(
            [{"search_result": [{"document_name": "a.md", "score": 0.9, "text": "正文片段"}]}]
        ),
    )
    ok, text, timed_out = cognee_client.search_text("测试", dataset="shared", qtype="CHUNKS", timeout=5)
    assert ok is True and timed_out is False
    assert "### a.md" in text and "正文片段" in text

    def _timeout(req, timeout=120):
        raise TimeoutError("boom")

    monkeypatch.setattr(cognee_client.urllib.request, "urlopen", _timeout)
    ok, text, timed_out = cognee_client.search_text("测试", dataset="shared", qtype="CHUNKS", timeout=1)
    assert ok is False and text == "" and timed_out is True


def test_kb_search_and_search_datasets_use_direct_client(monkeypatch):
    monkeypatch.setattr(
        cognee_client,
        "search_text",
        lambda q, dataset=None, qtype=None, timeout=None: (True, "### demo.md (score 0.8)\n内容", False),
    )
    kb_res = kb_routes.kb_search("关键词", limit=5, user={"id": 1, "role": "admin"})
    assert kb_res["items"] and kb_res["items"][0]["source"] == "demo.md"

    ok, out, all_to = misc_routes.search_datasets("关键词", ["ds1"], qtype="CHUNKS")
    assert ok is True and all_to is False and "demo.md" in out


def test_reconcile_and_delete_ops_capture_exit_without_raising(monkeypatch):
    def _fake_reconcile_main(argv=None):
        print("reconcile ok")
        return 0

    def _fake_delete_main(argv=None):
        print("delete ok")
        return 0

    monkeypatch.setattr(reconcile_ops, "main", _fake_reconcile_main)
    monkeypatch.setattr(delete_ops, "main", _fake_delete_main)

    rc1, out1 = reconcile_ops.run_reconcile("dsn", no_notify=True)
    assert rc1 == 0 and "reconcile ok" in out1

    rc2, out2 = delete_ops.run_delete("tok1", mode="trash", yes=True)
    assert rc2 == 0 and "delete ok" in out2


def test_delete_doc_calls_engine_directly(monkeypatch):
    monkeypatch.setattr(
        docs_routes,
        "_load_manifest",
        lambda: {"files": {"tok1": {"project": "", "name": "doc.md"}}},
    )
    monkeypatch.setattr(docs_routes, "audit", lambda *a, **k: None)
    calls = []
    monkeypatch.setattr(
        delete_ops,
        "run_delete",
        lambda tok, mode="trash", yes=True: (calls.append((tok, mode, yes)) or (0, "done")),
    )
    req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"))
    resp = docs_routes.delete_doc("tok1", req, user={"id": 1, "role": "admin"}, conn=None, purge=False)
    assert resp["ok"] is True
    assert calls == [("tok1", "trash", True)]


def test_delete_cognee_skips_cleanly_without_key(monkeypatch):
    """回归：缺 .cognee-key 时绝不能抛 SystemExit 穿透 _delete_cognee 中断台账标记。"""
    monkeypatch.setattr(cognee_client, "load_key_safe", lambda: None)
    ds, key = delete_ops._delete_cognee(
        {"projects": {"huimin": {"dataset": "huimin"}}}, "huimin", "doc"
    )
    assert ds == "huimin" and key is None


def test_reconcile_releases_lock_fd_when_key_missing(monkeypatch, tmp_path):
    """回归：缺 .cognee-key 时必须释放 flock，不能导致后续调用永久拿不到锁。"""
    (tmp_path / "state").mkdir(parents=True)
    (tmp_path / "state" / "manifest.yaml").write_text("files: {}\n", encoding="utf-8")
    monkeypatch.setattr(
        reconcile_ops, "load_config", lambda p=None: SimpleNamespace(root=tmp_path)
    )
    monkeypatch.setattr(cognee_client, "load_key_safe", lambda: None)

    rc1, out1 = reconcile_ops.run_reconcile(None, no_notify=True)
    rc2, out2 = reconcile_ops.run_reconcile(None, no_notify=True)
    assert rc1 == 1 and "缺少 Cognee API key" in out1
    assert rc2 == 1 and "缺少 Cognee API key" in out2


def test_run_reconcile_and_delete_concurrent_stdout_isolated(monkeypatch):
    """回归：并发调用 run_reconcile/run_delete 时输出互不串流。"""
    import threading
    import time

    def _rec_main(argv=None):
        print("REC_START")
        time.sleep(0.05)
        print("REC_END")
        return 0

    def _del_main(argv=None):
        print("DEL_START")
        time.sleep(0.05)
        print("DEL_END")
        return 0

    monkeypatch.setattr(reconcile_ops, "main", _rec_main)
    monkeypatch.setattr(delete_ops, "main", _del_main)

    res = {}
    t1 = threading.Thread(target=lambda: res.__setitem__("rec", reconcile_ops.run_reconcile("dsn")))
    t2 = threading.Thread(target=lambda: res.__setitem__("del", delete_ops.run_delete("tok1")))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert res["rec"][0] == 0
    assert "REC_START" in res["rec"][1] and "REC_END" in res["rec"][1]
    assert "DEL_" not in res["rec"][1]
    assert res["del"][0] == 0
    assert "DEL_START" in res["del"][1] and "DEL_END" in res["del"][1]
    assert "REC_" not in res["del"][1]
