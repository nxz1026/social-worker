"""满意度汇总表 Web 端点：填模板 + 返回分数明细。

说明：本机未装 httpx（starlette.testclient 依赖 httpx2），且 tests/conftest.py
只有 basetemp 隔离、没有登录夹具；仓库现有 API 测试统一直接调用端点函数
（见 test_api_b2.py / test_api_web.py）。这里沿用同一做法，用临时项目目录
+ 真实版面模板走一遍 api_sat_fill，等价覆盖「POST …/satisfaction/fill」。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "api"))
sys.path.insert(0, str(REPO))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

import app  # noqa: E402
from api.routes.assets import api_sat_fill, api_sat_put  # noqa: E402

ADMIN = {"id": 1, "username": "admin", "role": "admin",
         "projects": {"community_a": "write"}}
ACT = "11-共治行动-第一期"


@pytest.fixture(autouse=True)
def _silent_audit(monkeypatch):
    monkeypatch.setattr(app, "audit", lambda *a, **k: None)
    monkeypatch.setattr("api.shared.audit.audit", lambda *a, **k: None)


@pytest.fixture
def projects_root(tmp_path, monkeypatch):
    root = tmp_path / "projects"
    project = root / "A社区项目"
    (project / "活动").mkdir(parents=True)
    (project / "A社区项目.yaml").write_text(
        yaml.safe_dump({"project": {"short": "community_a", "code_rules": {}}},
                       allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    monkeypatch.setattr(app._projects, "PROJECTS_ROOT", root)
    monkeypatch.setattr(app, "ROOT", tmp_path)
    monkeypatch.setattr("api.state.ROOT", tmp_path)
    (tmp_path / "templates" / "library").mkdir(parents=True)
    return root


def _activity(projects_root: Path) -> Path:
    act = projects_root / "A社区项目" / "活动" / ACT
    (act / "04-满意度调查表资料").mkdir(parents=True)
    (act / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026008-C-1110002", "status": "imported"},
                       allow_unicode=True, sort_keys=False),
        encoding="utf-8")
    return act


def test_sat_fill_returns_detail_rows(projects_root, monkeypatch):
    """端点返回 明细（≤4 行）、missing 为空，成品里落进明细得分。"""
    from api.shared.domain import DEFAULT_TEMPLATE_SUITE
    from scripts import build_sat_summary_template as tpl

    act = _activity(projects_root)
    api_sat_put("A社区项目", ACT, {"scores": [
        {"file": "p1.jpg", "score": 94, "satisfied": True},
        {"file": "p2.jpg", "score": 92, "satisfied": True},
        {"file": "p3.jpg", "score": 90, "satisfied": True},
    ]}, ADMIN)

    lib = projects_root.parent / "templates" / "library" / DEFAULT_TEMPLATE_SUITE
    lib.mkdir(parents=True, exist_ok=True)
    tpl.build(lib / "满意度测评汇总表.docx")

    from engine import satisfaction as sat
    monkeypatch.setattr(sat, "_facts", lambda act_dir: {
        "项目名称": "A社区项目", "活动名称": "共治行动（第一期）",
        "活动时间": "2026年11月10日", "活动地点": "某巷",
        "项目社工": "社工甲", "实际人数": 19, "年月日": "2026年11月19日",
    })

    out = api_sat_fill("A社区项目", ACT, ADMIN)

    assert out["份数"] == 3
    assert out["missing"] == []
    assert len(out["明细"]) <= 4
    assert [row["得分"] for row in out["明细"]] == ["94", "92", "90"]
    assert out["path"] == sat.SUMMARY_NAME
    assert (act / out["path"]).is_file()
