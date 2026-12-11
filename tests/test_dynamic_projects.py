#!/usr/bin/env python3
"""D1：新建项目（projects/ 动态项目）参与文档归档。

原来 POST /api/docs 只认 config/feishu-flow.yaml 里手写的 huimin / huadu_*，
新建项目上传文档一律 500「未知项目」。这里钉住三件事：

1. engine.dynamic_projects 从 projects/<目录名>/<目录名>.yaml 推出 key/label/vault；
2. 撞上历史 key 时自动加 -p2 后缀，不覆盖历史项目的归档目录；
3. API 层能把「中文项目全名 ↔ 动态 key」互转，且 _scope_project 能按全名命中 key。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "api"))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))
os.environ.setdefault(
    "SOCIALWORK_DB_DSN", "host=127.0.0.1 port=5432 dbname=test user=test password=x")

import app  # noqa: E402,F401  先加载 app，routes 依赖它设置的状态
from engine import dynamic_projects as dp  # noqa: E402


def _mk_project(root: Path, dirname: str, short: str | None = None) -> None:
    d = root / "projects" / dirname
    d.mkdir(parents=True)
    body = "project:\n  short: " + (short or "") + "\n" if short is not None else "project: {}\n"
    (d / f"{dirname}.yaml").write_text(body, encoding="utf-8")


def test_dynamic_project_from_yaml_short(tmp_path):
    _mk_project(tmp_path, "E2E-A主链路", "e2ea")
    projs = dp.dynamic_projects(tmp_path)
    assert "e2ea" in projs
    meta = projs["e2ea"]
    assert meta["label"] == "E2E-A主链路"
    assert meta["vault"] == "vault-e2ea"
    assert meta["folder"] == ""          # 不配飞书目录，只落本地
    assert meta["dynamic"] is True


def test_missing_short_falls_back_to_dirname(tmp_path):
    _mk_project(tmp_path, "新项目甲")
    assert "新项目甲" in dp.dynamic_projects(tmp_path)


def test_collision_with_legacy_key_gets_suffix(tmp_path):
    _mk_project(tmp_path, "撞名项目", "huimin")
    projs = dp.dynamic_projects(tmp_path, taken={"huimin"})
    assert "huimin" not in projs
    assert "huimin-p2" in projs
    assert projs["huimin-p2"]["vault"] == "vault-huimin-p2"


def test_merged_projects_keeps_legacy_rules(tmp_path):
    _mk_project(tmp_path, "新项目乙", "newb")
    legacy = {"huimin": {"label": "惠民", "vault": "vault-huimin", "folder": "tok"}}
    merged = dp.merged_projects(legacy, tmp_path)
    assert merged["huimin"] == legacy["huimin"]
    assert merged["newb"]["label"] == "新项目乙"


def test_keyword_rules_for_classifier(tmp_path):
    _mk_project(tmp_path, "新项目丙", "newc")
    rules = dp.keyword_rules(dp.dynamic_projects(tmp_path))
    assert rules == {"newc": ["新项目丙"]}


def test_broken_yaml_does_not_drop_project(tmp_path):
    d = tmp_path / "projects" / "坏yaml"
    d.mkdir(parents=True)
    (d / "坏yaml.yaml").write_text("project: [unclosed\n", encoding="utf-8")
    assert "坏yaml" in dp.dynamic_projects(tmp_path)


def test_api_resolves_dynamic_project_label(tmp_path, monkeypatch):
    """API 层：全名 → 动态 key；key → 全名；项目过滤能命中。"""
    from api.routes import docs as dr

    _mk_project(tmp_path, "E2E-A主链路", "e2ea")
    monkeypatch.setattr(dr, "ROOT", tmp_path)
    monkeypatch.setattr(dr, "_DYN_CACHE", {"mtime": None, "projects": {}})
    monkeypatch.setattr(dr, "_LABELS_CACHE", {"mtime": None, "labels": {}})

    assert dr._legacy_project_key("E2E-A主链路") == "e2ea"
    assert dr._project_name_of("e2ea") == "E2E-A主链路"
    assert dr._scope_project({"project": "e2ea"}, ["E2E-A主链路"]) == "E2E-A主链路"
    assert dr._scope_project({"project": "e2ea"}, ["惠民社区保障资金项目"]) is None


def test_unknown_project_still_returned_raw(tmp_path, monkeypatch):
    from api.routes import docs as dr

    monkeypatch.setattr(dr, "ROOT", tmp_path)
    monkeypatch.setattr(dr, "_DYN_CACHE", {"mtime": None, "projects": {}})
    monkeypatch.setattr(dr, "_LABELS_CACHE", {"mtime": None, "labels": {}})
    assert dr._legacy_project_key("不存在的项目") == "不存在的项目"
