"""W15：POST /api/kb/public/text-ingest 的单元测试。

直接调用端点函数，不访问网络 / docker / 数据库：scan-inbox 与 Cognee 全部
monkeypatch。测试只验证参数校验、判重与 inbox/meta 写入。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "scripts"))
os.environ.setdefault("SOCIALWORK_DB_DSN", "host=127.0.0.1 dbname=test user=t password=x")

from api.errors import ApiError  # noqa: E402
from api.routes import kb  # noqa: E402
import text_ingest  # noqa: E402

URL = "https://mp.weixin.qq.com/s/abcdef123456"
EDITOR = {"id": 7, "role": "editor", "projects": {"共享参考资料": "write"}}
CONTENT = "这是一篇长度足够的公众号正文内容。"


@pytest.fixture
def root(tmp_path, monkeypatch):
    """隔离 ROOT，并让端点使用仓库里的 scripts（不然会指向 /srv）。"""
    monkeypatch.setattr(kb, "ROOT", tmp_path)
    monkeypatch.setattr(kb, "SCRIPTS", REPO / "scripts")
    return tmp_path


def _call(payload):
    return kb.kb_text_ingest(payload, user=EDITOR, conn=None)


def test_missing_title_400(root):
    with pytest.raises(ApiError) as exc:
        _call({"content": CONTENT})
    assert exc.value.status_code == 400
    assert exc.value.code == "INVALID"


def test_content_too_short_400(root):
    with pytest.raises(ApiError) as exc:
        _call({"title": "标题", "content": "太短"})
    assert exc.value.status_code == 400
    assert exc.value.code == "INVALID"


def test_non_weixin_url_400(root):
    with pytest.raises(ApiError) as exc:
        _call({"title": "标题", "content": CONTENT,
               "source_url": "https://example.com/s/abc"})
    assert exc.value.status_code == 400
    assert exc.value.code == "INVALID"


def test_duplicate_source_url_409(root):
    md = root / "vault-shared" / "md" / "时事资讯" / "已有文章" / "已有文章.md"
    md.parent.mkdir(parents=True)
    md.write_text(f"> 原文：[已有]({URL})\n\n正文\n", encoding="utf-8")
    (root / "state").mkdir()
    (root / "state" / "manifest.yaml").write_text(
        "files:\n"
        "  local-aaaaaaaaaaaaaaaa:\n"
        "    project: 共享参考资料\n"
        "    category: 时事资讯\n"
        "    md: vault-shared/md/时事资讯/已有文章/已有文章.md\n",
        encoding="utf-8")

    with pytest.raises(ApiError) as exc:
        _call({"title": "新文章", "content": CONTENT, "source_url": URL})
    assert exc.value.status_code == 409
    assert exc.value.code == "DUPLICATE"


def test_success_writes_inbox_and_meta(root, monkeypatch):
    calls = []

    class Proc:
        returncode = 0
        stdout = stderr = ""

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return Proc()

    monkeypatch.setattr(text_ingest.subprocess, "run", fake_run)
    monkeypatch.setattr(text_ingest, "_cognee", lambda *a, **k: "skip")

    out = _call({"title": "成都社工招聘", "content": CONTENT, "source_url": URL,
                 "account": "成都社工", "publish_date": "2026-12-03",
                 "category": "时事资讯"})
    assert out["ok"] is True
    assert out["category"] == "时事资讯"
    assert out["cognee"] == "skip"
    assert out["file"] == ("vault-shared/md/时事资讯/"
                           "成都社工招聘-20261203/成都社工招聘-20261203.md")

    md = root / "inbox" / "成都社工招聘-20261203.md"
    text = md.read_text(encoding="utf-8")
    assert f"> 原文：[成都社工招聘]({URL})" in text
    assert "> 公众号：成都社工　发布：2026-12-03" in text
    assert "## 正文" in text and CONTENT in text

    meta = json.loads((root / "inbox" / "成都社工招聘-20261203.md.meta.json")
                      .read_text(encoding="utf-8"))
    assert meta == {"project": "共享参考资料", "category": "时事资讯", "url": URL,
                    "source": "workbuddy", "account": "成都社工",
                    "publish_date": "2026-12-03"}

    assert len(calls) == 1
    assert "--only" in calls[0][0] and calls[0][1]["cwd"] == str(root)
