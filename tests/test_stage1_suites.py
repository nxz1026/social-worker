"""Stage 1 声明式模板套（suite.yaml）去硬编码单元测试。"""
from __future__ import annotations

from pathlib import Path

from api import state as api_state
from api.shared import domain
from engine import activity as eng_activity
from engine import ingest as eng_ingest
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

    # 1. find_template 与 canonical_template_name 自动生效
    found = domain.find_template("简报", suite="星光社工")
    assert found.name == "A1_星光简报.docx"
    assert domain.canonical_template_name("A1_星光简报") == "简报"

    # 2. extended_plan_rows 自动按 suite.yaml 展开 8 行环节
    data: dict = {}
    plan = {"环节": [{"阶段": f"S{i}", "内容": f"C{i}"} for i in range(1, 9)]}
    notes: list[str] = []
    eng_activity.expand_plan_rows(data, plan, notes=notes, template="A2_星光计划.docx")
    assert notes == []
    assert data["环节阶段_8"] == "S8"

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

    # 4. ingest.CODE_RE 支持新机构前缀
    assert eng_ingest.CODE_RE.search("编号：CDXG2026012-C-1214001") is not None
    assert eng_ingest.CODE_RE.search("编号：CDYC2026008-C-1214002") is not None


def test_validate_suite_config():
    assert suites.validate_suite_config({"org": {"code_prefix": "CDXG"}, "aliases": {"简报": "01简报"}}) == []
    errs = suites.validate_suite_config({
        "org": {"code_prefix": "bad_1"},
        "aliases": {"简报": ""},
        "extended_plan_rows": {"01计划书": {"环节": 0}},
    })
    assert len(errs) == 3


def test_staff_count_field_is_numeric_not_name(tmp_path: Path, monkeypatch):
    """项目社工人数必须是数字字符串，而不是社工姓名。"""
    import yaml
    from engine import projects as eng_projects

    pdir = tmp_path / "演示项目"
    adir = pdir / "活动" / "01-测试活动"
    adir.mkdir(parents=True)
    (pdir / "project.yaml").write_text(
        yaml.safe_dump({
            "project": {"name": "演示项目", "short": "演示"},
            "staff": {
                "leader": {"name": "张三"},
                "social_worker_1": {"name": "李四"},
                "social_worker_2": {"name": "王五"},
            },
        }, allow_unicode=True),
        encoding="utf-8",
    )
    (adir / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026006-C-1214001", "执行社工": "张三"}, allow_unicode=True),
        encoding="utf-8",
    )
    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", tmp_path)

    data = eng_activity.build_data("演示项目", "01-测试活动")
    assert data["项目社工"] == "张三"
    assert data["项目社工人数"] == "3"


def test_sw_run_empty_shell_warning_strict_and_code_mismatch(tmp_path: Path, monkeypatch):
    """纯模板填充计划书缺核心正文时告警，strict_content=True 拒落盘；串号立项月给告警。"""
    import docx
    import pytest
    import yaml
    from api.errors import ApiError
    from api.shared import agent_ops
    from engine import projects as eng_projects

    # 造最小模板套（含计划书核心占位符）
    tpl_dir = tmp_path / "templates" / "library" / "益嘉仁"
    tpl_dir.mkdir(parents=True)
    doc = docx.Document()
    doc.add_paragraph("档案编号:{{活动编号}}")
    doc.add_paragraph("项目社工人数：{{项目社工人数}}")
    doc.add_paragraph("{{活动背景内容}}")
    doc.add_paragraph("{{活动目的内容}}")
    doc.add_paragraph("{{活动目标内容}}")
    doc.save(str(tpl_dir / "计划书.docx"))

    # 造最小项目（立项月 006，但活动编号立项月写成 008 模拟串号）
    pdir = tmp_path / "A社区演示"
    adir = pdir / "活动" / "01-测试"
    adir.mkdir(parents=True)
    (pdir / "project.yaml").write_text(
        yaml.safe_dump({
            "project": {
                "name": "A社区演示",
                "short": "A社区演示",
                "code_rules": {"prefix": "CDYJR", "establish_month": 6},
            },
            "staff": {"leader": {"name": "社工A"}},
        }, allow_unicode=True),
        encoding="utf-8",
    )
    (adir / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026008-C-1110002", "执行社工": "社工A"}, allow_unicode=True),
        encoding="utf-8",
    )

    monkeypatch.setattr(api_state, "ROOT", tmp_path)
    monkeypatch.setenv("SOCIAL_WORK_ROOT", str(tmp_path))
    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", tmp_path)
    user = {"id": 1, "username": "admin", "role": "admin", "projects": {"A社区演示": "write"}}

    # 1. 默认纯模板填充：给 incomplete_content + 空壳告警 + 串号立项月告警
    res = agent_ops._sw_run_impl(
        {"project": "A社区演示", "activity": "01-测试", "template": "计划书", "dry_run": True},
        request=None, conn=None, user=user,
    )
    assert res["incomplete_content"] is True
    joined = "\n".join(res.get("warnings") or [])
    assert "缺少核心正文字段" in joined
    assert "立项月异常" in joined
    assert "项目社工人数：1" in res["preview"]

    # 2. strict_content=True：直接 400 拒绝且不落盘
    with pytest.raises(ApiError) as ei:
        agent_ops._sw_run_impl(
            {
                "project": "A社区演示", "activity": "01-测试", "template": "计划书",
                "output": "_strict_test.docx", "strict_content": True,
            },
            request=None, conn=None, user=user,
        )
    assert ei.value.status_code == 400
    assert ei.value.code == "INCOMPLETE_CONTENT"
    assert not (adir / "_strict_test.docx").exists()


def test_leader_and_social_worker_separated(tmp_path, monkeypatch):
    """项目同时配置 leader 和 social_worker 时，执行社工优先取活动级→staff.social_worker，不混用负责人。"""
    import yaml
    from engine import activity as eng_act, projects as eng_projects

    proj = "A社区分离测试"
    pdir = tmp_path / proj
    adir = pdir / "活动" / "01-测试活动"
    adir.mkdir(parents=True)
    (pdir / f"{proj}.yaml").write_text(
        yaml.safe_dump({
            "project": {"name": "A社区项目", "short": proj, "code_rules": {}},
            "staff": {
                "leader": {"name": "负责人甲", "phone": "13800000001"},
                "social_worker": {"name": "社工乙", "role": "执行社工"},
            },
        }, allow_unicode=True),
        encoding="utf-8",
    )
    monkeypatch.setattr(eng_projects, "PROJECTS_ROOT", tmp_path)

    # 活动未指定执行社工：执行社工 / 项目社工取 staff.social_worker，项目负责人取 staff.leader
    (adir / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026006-C-1225001"}, allow_unicode=True),
        encoding="utf-8",
    )
    d1 = eng_act.build_data(proj, str(adir))
    assert d1["项目负责人"] == "负责人甲"
    assert d1["执行社工"] == "社工乙"
    assert d1["项目社工"] == "社工乙"

    # 活动显式指定执行社工：优先取活动级值
    (adir / "activity.yaml").write_text(
        yaml.safe_dump({"code": "CDYJR2026006-C-1225001", "执行社工": "社工丙"}, allow_unicode=True),
        encoding="utf-8",
    )
    d2 = eng_act.build_data(proj, str(adir))
    assert d2["项目负责人"] == "负责人甲"
    assert d2["执行社工"] == "社工丙"
    assert d2["项目社工"] == "社工丙"
