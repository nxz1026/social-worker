"""官网公开访问记录端点测试。"""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from api.routes.client_ops import (
    LandingVisitBody,
    api_public_landing_visit,
)


class _Req:
    def __init__(self, headers=None, host="127.0.0.1"):
        self.headers = headers or {}
        self.client = SimpleNamespace(host=host)


def _call(request, body=None):
    return asyncio.run(api_public_landing_visit(request, body))


def test_header_auto_created_and_utm_source(monkeypatch, tmp_path):
    log_path = tmp_path / "landing-visits.txt"
    monkeypatch.setenv("SW_LANDING_VISITS_LOG", str(log_path))
    req = _Req({"user-agent": "Mozilla/5.0 Test"})
    res = _call(req, LandingVisitBody(path="/", query="?utm_source=wechat", referrer="https://example.com/a"))
    assert res == {"ok": True}
    lines = log_path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == "time_bjt\tip\tsource\tpath\treferrer\tua"
    cols = lines[1].split("\t")
    assert len(cols) == 6
    assert cols[2] == "wechat"
    assert cols[3] == "/"
    assert cols[5] == "Mozilla/5.0 Test"


def test_direct_when_no_source(monkeypatch, tmp_path):
    log_path = tmp_path / "landing-visits.txt"
    monkeypatch.setenv("SW_LANDING_VISITS_LOG", str(log_path))
    res = _call(_Req({}), LandingVisitBody())
    assert res == {"ok": True}
    cols = log_path.read_text(encoding="utf-8").splitlines()[1].split("\t")
    assert cols[2] == "direct"


def test_referrer_domain_extracted(monkeypatch, tmp_path):
    log_path = tmp_path / "landing-visits.txt"
    monkeypatch.setenv("SW_LANDING_VISITS_LOG", str(log_path))
    res = _call(_Req({}), LandingVisitBody(referrer="https://www.example.org/path?x=1"))
    assert res == {"ok": True}
    cols = log_path.read_text(encoding="utf-8").splitlines()[1].split("\t")
    assert cols[2] == "www.example.org"


def test_ua_cleans_tabs_and_newlines(monkeypatch, tmp_path):
    log_path = tmp_path / "landing-visits.txt"
    monkeypatch.setenv("SW_LANDING_VISITS_LOG", str(log_path))
    ua = "Agent\twith\nnewline\r" + "x" * 300
    res = _call(_Req({"user-agent": ua}), LandingVisitBody(path="/p"))
    assert res == {"ok": True}
    raw = log_path.read_text(encoding="utf-8").splitlines()
    assert len(raw) == 2
    cols = raw[1].split("\t")
    assert len(cols) == 6
    assert "\t" not in cols[5] and "\n" not in cols[5] and "\r" not in cols[5]
    assert len(cols[5]) <= 160
