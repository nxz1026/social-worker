"""W13：POST /api/kb/public/ingest 的单元测试。

全部直接调用端点函数，不访问网络 / docker / 数据库：
抓取、scan-inbox、Cognee 一律 monkeypatch。
"""
from __future__ import annotations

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
import wx_ingest  # noqa: E402

URL = "https://mp.weixin.qq.com/s/abcdef123456"
EDITOR = {"id": 7, "role": "editor", "projects": {"共享参考资料": "write"}}


@pytest.fixture
def root(tmp_path, monkeypatch):
    """隔离 ROOT，并让端点使用仓库里的 scripts（不然会指向 /srv）。"""
    monkeypatch.setattr(kb, "ROOT", tmp_path)
    monkeypatch.setattr(kb, "SCRIPTS", REPO / "scripts")
    return tmp_path


def _call(payload):
    return kb.kb_ingest(payload, user=EDITOR, conn=None)


def test_invalid_params_400(root):
    """URL 非 http(s) / 域名不对，以及 category 不在白名单，统一 400。"""
    for payload in (
        {"url": "ftp://mp.weixin.qq.com/s/x"},
        {"url": "https://example.com/s/x"},
        {"url": ""},
        {"url": URL, "category": "新闻"},
    ):
        with pytest.raises(ApiError) as exc:
            _call(payload)
        assert exc.value.status_code == 400
        assert exc.value.code in {"INVALID_URL", "INVALID_CATEGORY", "INVALID"}


def test_duplicate_url_409(root):
    """manifest 里已有同 URL 的 md → 409 DUPLICATE。"""
    md = root / "vault-shared" / "md" / "时事资讯" / "已有文章.md"
    md.parent.mkdir(parents=True)
    md.write_text(f"> 原文：[已有]({URL})\n\n正文\n", encoding="utf-8")
    (root / "state").mkdir()
    (root / "state" / "manifest.yaml").write_text(
        "files:\n"
        "  local-aaaaaaaaaaaaaaaa:\n"
        "    project: 共享参考资料\n"
        "    category: 时事资讯\n"
        "    md: vault-shared/md/时事资讯/已有文章.md\n",
        encoding="utf-8")

    with pytest.raises(ApiError) as exc:
        _call({"url": URL})
    assert exc.value.status_code == 409
    assert exc.value.code == "DUPLICATE"
    assert exc.value.message == "该链接已入库"


def test_wx_news_error_502(root, monkeypatch):
    """wx_news 抓取抛错 → 502，并原样带出自定义异常消息。"""
    def boom(*args, **kwargs):
        raise RuntimeError("抓取失败(重试 4 次), 末次=captcha")

    monkeypatch.setattr(wx_ingest.wx_news, "process", boom)
    with pytest.raises(ApiError) as exc:
        _call({"url": URL})
    assert exc.value.status_code == 502
    assert exc.value.code == "FETCH_FAILED"
    assert "captcha" in exc.value.message
