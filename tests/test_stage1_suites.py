"""Stage 1 声明式模板套（suite.yaml）去硬编码单元测试。"""
from __future__ import annotations

from pathlib import Path

from api import state as api_state
from engine import llm_prompts
from engine import suites


def test_builtin_suites_loaded():
    all_cfg = suites.load_all_suites()
    assert {"益嘉仁", "昱辰", "分水自主实施"}.issubset(set(all_cfg.keys()))
    assert suites.suite_template_aliases("昱辰")["简报"] == "08新闻稿模板"
    assert suites.suite_template_aliases("分水自主实施")["简报"] == "05活动简报"
    assert suites.canonical_template_name("08新闻稿模板") == "简报"
    assert suites.canonical_template_name("05活动简报") == "简报"
    assert suites.extended_plan_rows_for("01计划书") == {"环节": 10, "物资": 11}


def test_new_org_suite_zero_code_onboarding(tmp_path: Path, monkeypatch):
    """新增一家机构只需放入 templates/library/<套名>/suite.yaml，零 Python 代码改动即可生效。"""
    lib = tmp_path / "templates" / "library"
    org_dir = lib / "星光社工"
    org_dir.mkdir(parents=True)
    (org_dir / "A1_星光简报.docx").write_bytes(b"PK\x03\x04")
    (org_dir / "A2_星光计划.docx").write_bytes(b"PK\x03\x04")
    (org_dir / "suite.yaml").write_text(
        """
name: 星光社工
org:
  full_name: 某市星光社会工作服务中心
  short_name: 星光社工
  brand: 星光
  code_prefix: CDXG
aliases:
  简报: A1_星光简报
  计划书: A2_星光计划
extended_plan_rows:
  A2_星光计划:
    环节: 8
    物资: 9
""".strip(),
        encoding="utf-8",
    )

    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setenv("SOCIAL_WORK_ROOT", str(tmp_path))

    monkeypatch.setattr(suites, "_default_library_dir", lambda: lib)

    # 1. find_template 与 canonical_template_name 自动生效
    found = suites.find_template("简报", suite="星光社工")
    assert found.name == "A1_星光简报.docx"
    assert suites.canonical_template_name("A1_星光简报", library_dir=lib) == "简报"

    # 2. extended_plan_rows_for 自动读取 suite.yaml 的扩展行数
    ext = suites.extended_plan_rows_for("A2_星光计划", library_dir=lib)
    assert ext.get("环节") == 8 and ext.get("物资") == 9

    # 3. known_orgs 与 sanitize_org_names 自动覆盖新机构
    orgs = suites.known_orgs(library_dir=lib)
    assert any(brand == "星光" for _, _, brand in orgs)
    fixed, changed = llm_prompts.sanitize_org_names(
        "某市星光社会工作服务中心联合居民开展活动",
        "成都市昱辰社会工作服务中心",
    )
    assert changed is True
    assert "成都市昱辰社会工作服务中心" in fixed
    assert "星光" not in fixed


def test_validate_suite_config():
    assert suites.validate_suite_config({"org": {"code_prefix": "CDXG"}, "aliases": {"简报": "01简报"}}) == []
    errs = suites.validate_suite_config({
        "org": {"code_prefix": "bad_1"},
        "aliases": {"简报": ""},
        "extended_plan_rows": {"01计划书": {"环节": 0}},
    })
    assert len(errs) == 3






