"""声明式模板套配置（suite.yaml）加载与查询。

将机构/模板套差异从业务代码中抽离为数据配置：
- 仓库内置默认配置：`config/suites/<套名>.yaml`
- 模板库覆盖/新增配置：`<templates_library>/<套名>/suite.yaml`
  （新增机构时只需在模板套目录放入 `suite.yaml`，无需修改 Python 代码）
"""
from __future__ import annotations

import copy
import logging
import os
import re
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger("socialwork.suites")

REPO_ROOT = Path(__file__).resolve().parent.parent
BUILTIN_SUITES_DIR = REPO_ROOT / "config" / "suites"
DEFAULT_SUITE_NAME = os.environ.get("SOCIALWORK_DEFAULT_SUITE", "益嘉仁").strip() or "益嘉仁"

# 通用活动编号正则：兼容任意机构大写字母前缀（如机构前缀）
GENERIC_CODE_RE = re.compile(r"[A-Z]{2,10}\d{4}\d{3}-[Cc]-\d{6,7}")

# --------------------------------------------------------------------------
# suite.yaml v2 默认基线契约（旧 v1 套系缺失对应字段时自动继承）
# --------------------------------------------------------------------------
VALID_UNIT_KINDS = ("activity", "group", "group_session", "case")
VALID_DELIVERABLE_KINDS = (
    "generated_doc",
    "signed_scan",
    "numeric_sheet",
    "asset_collection",
)

DEFAULT_REIMBURSE_CONSUMABLE_WHITELIST: tuple[str, ...] = (
    "打印",
    "复印",
    "装订",
    "签字笔",
    "中性笔",
    "胶带",
    "双面胶",
    "电池",
    "垃圾袋",
    "纸杯",
    "餐巾纸",
)

DEFAULT_PROJECT_DELIVERABLES: tuple[dict[str, Any], ...] = (
    {"key": "proj_agreement", "seq": 1, "name": "项目协议", "export_dir": "协议", "keywords": ["协议"], "required": True},
    {"key": "proj_plan", "seq": 2, "name": "项目方案书", "export_dir": "方案", "keywords": ["方案书", "申报书"], "required": True},
    {"key": "proj_labor_contract", "seq": 3, "name": "项目人员劳动合同", "export_dir": "协议", "keywords": ["劳动合同"], "required": True},
    {"key": "proj_rules", "seq": 4, "name": "项目管理制度", "export_dir": "方案", "keywords": ["管理制度"], "required": True},
    {"key": "proj_notice", "seq": 5, "name": "项目立项通知", "export_dir": "方案", "keywords": ["立项通知"], "required": True},
    {"key": "proj_change", "seq": 6, "name": "项目变更申请表", "export_dir": "其他", "keywords": ["变更申请"], "required": True},
    {"key": "proj_progress", "seq": 7, "name": "项目进度管理表", "export_dir": "其他", "keywords": ["进度管理"], "required": True},
    {"key": "proj_resource_db", "seq": 8, "name": "项目资源信息库", "export_dir": "其他", "keywords": ["资源信息库"], "required": True},
    {"key": "proj_client_db", "seq": 9, "name": "项目服务对象数据库", "export_dir": "其他", "keywords": ["服务对象数据库"], "required": True},
    {"key": "proj_supervision", "seq": 10, "name": "督导记录表", "export_dir": "报告", "keywords": ["督导记录"], "required": True},
    {"key": "proj_comm", "seq": 11, "name": "项目沟通记录表", "export_dir": "报告", "keywords": ["沟通记录"], "required": True},
    {"key": "proj_procurement", "seq": 12, "name": "活动物资采购协议书", "export_dir": "协议", "keywords": ["采购协议"], "required": True},
    {"key": "proj_eval", "seq": 13, "name": "项目服务相关方评价表", "export_dir": "报告", "keywords": ["相关方评价"], "required": True},
    {"key": "proj_media", "seq": 14, "name": "媒体宣传信息清单", "export_dir": "报告", "keywords": ["媒体宣传", "宣传清单"], "required": True},
    {"key": "proj_exchange", "seq": 15, "name": "项目交流台账", "export_dir": "其他", "keywords": ["交流台账"], "required": True},
    {"key": "proj_cases", "seq": 16, "name": "项目案例", "export_dir": "报告", "keywords": ["案例"], "required": True},
    {
        "key": "proj_self_eval",
        "seq": 17,
        "name": "项目中期（结项）自评报告",
        "export_dir": "报告",
        "keywords": ["自评报告", "中期质效评估", "中期评估", "质效评估", "中期检查", "结项自评"],
        "required": True,
    },
    {"key": "proj_quarterly", "seq": 18, "name": "保障资金项目季度汇报", "export_dir": "报告", "keywords": ["季度汇报"], "required": True},
    {"key": "proj_closing", "seq": 19, "name": "项目结项申请", "export_dir": "报告", "keywords": ["结项申请"], "required": True},
)

DEFAULT_ACTIVITY_DELIVERABLES: tuple[dict[str, Any], ...] = (
    {
        "key": "plan",
        "seq": 1,
        "prefix": "01-",
        "name": "活动计划",
        "kind": "generated_doc",
        "template": "活动计划书.docx",
        "llm_task": "plan",
        "export_pattern": "01-活动计划书.docx",
        "keywords": ["计划书", "活动计划"],
    },
    {
        "key": "notice",
        "seq": 2,
        "prefix": "02-",
        "name": "活动通知",
        "kind": "generated_doc",
        "template": "活动通知.docx",
        "llm_task": "notice",
        "export_pattern": "02-活动通知.docx",
        "keywords": ["活动通知", "通知"],
    },
    {
        "key": "signin",
        "seq": 3,
        "prefix": "03-",
        "name": "签到表",
        "kind": "signed_scan",
        "blank_template": "签到表.docx",
        "export_pattern": "03-签到表{ext}",
        "keywords": ["签到表", "签到"],
    },
    {
        "key": "satisfaction_raw",
        "seq": 14,
        "prefix": "04-",
        "name": "满意度测评表",
        "kind": "signed_scan",
        "blank_template": "服务对象满意度调查表.docx",
        "export_pattern": "04-满意度测评表{ext}",
        "keywords": ["满意度测评表", "满意度调查表"],
    },
    {
        "key": "satisfaction_summary",
        "seq": 4,
        "prefix": "05-",
        "name": "满意度测评汇总表",
        "kind": "numeric_sheet",
        "template": "满意度测评汇总表.docx",
        "export_pattern": "05-满意度测评汇总表.docx",
        "keywords": ["满意度测评汇总表", "满意度汇总"],
    },
    {
        "key": "summary",
        "seq": 5,
        "prefix": "06-",
        "name": "总结报告",
        "kind": "generated_doc",
        "template": "总结报告.docx",
        "llm_task": "summary",
        "export_pattern": "06-总结报告.docx",
        "keywords": ["总结报告", "活动总结"],
    },
    {
        "key": "brief",
        "seq": 6,
        "prefix": "07-",
        "name": "简报",
        "kind": "generated_doc",
        "template": "简报.docx",
        "llm_task": "brief",
        "with_images": True,
        "export_pattern": "07-简报.docx",
        "keywords": ["简报", "新闻稿"],
    },
    {
        "key": "settlement",
        "seq": 7,
        "prefix": "08-",
        "name": "决算表",
        "kind": "numeric_sheet",
        "template": "决算表.docx",
        "export_pattern": "08-决算表.docx",
        "keywords": ["决算表"],
    },
    {
        "key": "supervision",
        "seq": 8,
        "prefix": "09-",
        "name": "监督记录表",
        "kind": "signed_scan",
        "draft_template": "监督记录表.docx",
        "llm_task": "supervision",
        "with_images": True,
        "export_pattern": "09-监督记录表{ext}",
        "keywords": ["监督记录", "监督纪律", "监督"],
    },
    {
        "key": "reimbursement",
        "seq": 9,
        "prefix": "21-",
        "prefixes": ["21-", "09-"],
        "name": "报销单",
        "kind": "numeric_sheet",
        "template": "报销单.xlsx",
        "export_pattern": "21-报销单.xlsx",
        "keywords": ["报销单"],
    },
    {
        "key": "photos_material",
        "seq": 10,
        "prefix": "10-",
        "name": "物资照片",
        "kind": "asset_collection",
        "export_dir": "10-物资照片资料",
        "keywords": ["物资照片", "物资实物", "物资图"],
    },
    {
        "key": "photos_activity",
        "seq": 11,
        "prefix": "11-",
        "name": "活动照片",
        "kind": "asset_collection",
        "export_dir": "11-活动照片资料",
        "keywords": ["活动照片", "照片", "图片"],
    },
    {
        "key": "invoices",
        "seq": 12,
        "prefix": "12-",
        "name": "发票照片",
        "kind": "asset_collection",
        "export_dir": "12-发票",
        "keywords": ["发票"],
    },
    {
        "key": "extra_evidence",
        "seq": 13,
        "prefix": "13-",
        "name": "其他佐证",
        "kind": "asset_collection",
        "export_dir": "13-其他佐证",
        "keywords": ["其他佐证", "佐证", "证明", "资质"],
    },
)

DEFAULT_CASE_DELIVERABLES: tuple[dict[str, Any], ...] = (
    {
        "key": "case_intake",
        "seq": 1,
        "prefix": "01-",
        "name": "个案接案登记表",
        "kind": "generated_doc",
        "template": "个案接案登记表.docx",
        "export_pattern": "01-个案接案登记表.docx",
        "keywords": ["接案"],
    },
    {
        "key": "case_plan",
        "seq": 2,
        "prefix": "02-",
        "name": "个案服务计划",
        "kind": "generated_doc",
        "template": "个案服务计划.docx",
        "export_pattern": "02-个案服务计划.docx",
        "keywords": ["服务计划"],
    },
    {
        "key": "case_records",
        "seq": 3,
        "prefix": "03-",
        "name": "个案跟进记录",
        "kind": "generated_doc",
        "template": "个案跟进记录表.docx",
        "export_pattern": "03-个案跟进记录.docx",
        "keywords": ["跟进记录", "个案记录"],
    },
    {
        "key": "case_closing",
        "seq": 4,
        "prefix": "04-",
        "name": "个案结案评估表",
        "kind": "generated_doc",
        "template": "个案结案评估表.docx",
        "export_pattern": "04-个案结案评估表.docx",
        "keywords": ["结案", "典型案例"],
    },
)

DEFAULT_UNIT_PROFILES: dict[str, dict[str, Any]] = {
    "activity": {
        "packs": {
            "pre_pack": ["plan", "notice", "signin_blank", "satisfaction_blank"],
            "post_pack": ["brief", "supervision", "summary"],
            "finance_pack": ["settlement", "invoice_detail"],
        },
        "deliverables": [copy.deepcopy(d) for d in DEFAULT_ACTIVITY_DELIVERABLES],
    },
    "group": {
        "packs": {
            "pre_pack": ["plan"],
            "post_pack": ["summary"],
            "finance_pack": ["settlement", "invoice_detail"],
        },
        "deliverables": ["plan", "settlement", "reimbursement", "invoices", "summary"],
    },
    "group_session": {
        "packs": {
            "pre_pack": ["signin_blank"],
            "post_pack": ["brief"],
            "finance_pack": [],
        },
        "deliverables": ["signin", "photos_activity", "brief"],
    },
    "case": {
        "packs": {
            "pre_pack": ["case_intake", "case_plan"],
            "post_pack": ["case_records", "case_closing"],
            "finance_pack": [],
        },
        "deliverables": [copy.deepcopy(d) for d in DEFAULT_CASE_DELIVERABLES],
    },
}


def _default_library_dir() -> Path | None:
    env_tpl = (os.environ.get("SOCIALWORK_TEMPLATES") or "").strip()
    if env_tpl:
        p = Path(env_tpl).expanduser()
        if (p / "library").is_dir():
            return p / "library"
        if p.is_dir():
            return p
    for root_env in ("SOCIAL_WORK_ROOT",):
        raw = (os.environ.get(root_env) or "").strip()
        if raw:
            cand = Path(raw).expanduser() / "templates" / "library"
            if cand.is_dir():
                return cand
    for cand in (REPO_ROOT / "templates" / "library", Path("/srv/social-work/templates/library")):
        if cand.is_dir():
            return cand
    return None


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception as exc:
        log.warning("读取模板套配置失败 %s: %s", path, exc)
        return {}


def _merge_suite(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            merged = dict(out[k])
            merged.update(v)
            out[k] = merged
        else:
            out[k] = v
    return out


def load_suite(suite_name: str, library_dir: Path | None = None) -> dict[str, Any]:
    """加载单个模板套配置（`<library>/<suite>/suite.yaml` 覆盖 `config/suites/<suite>.yaml`）。"""
    name = validate_suite_name(str(suite_name or "").strip() or DEFAULT_SUITE_NAME)
    data: dict[str, Any] = {}
    builtin = BUILTIN_SUITES_DIR / f"{name}.yaml"
    if builtin.is_file():
        data = _read_yaml(builtin)
    lib = library_dir if library_dir is not None else _default_library_dir()
    if lib is not None:
        ext = Path(lib) / name / "suite.yaml"
        if ext.is_file():
            data = _merge_suite(data, _read_yaml(ext))
    if data and "name" not in data:
        data["name"] = name
    return data


def load_all_suites(library_dir: Path | None = None) -> dict[str, dict[str, Any]]:
    """加载全部已知模板套配置（内置 + 模板库目录）。"""
    names: set[str] = set()
    if BUILTIN_SUITES_DIR.is_dir():
        for p in BUILTIN_SUITES_DIR.glob("*.yaml"):
            if p.is_file():
                names.add(p.stem)
    lib = library_dir if library_dir is not None else _default_library_dir()
    if lib is not None and Path(lib).is_dir():
        for d in Path(lib).iterdir():
            if d.is_dir() and not d.name.startswith(".") and (d / "suite.yaml").is_file():
                names.add(d.name)
    return {name: load_suite(name, library_dir=lib) for name in sorted(names)}


def suite_template_aliases(suite_name: str, library_dir: Path | None = None) -> dict[str, str]:
    """返回指定模板套的 `{逻辑名: 实际模板 stem}` 映射。"""
    cfg = load_suite(suite_name, library_dir=library_dir)
    aliases = cfg.get("aliases")
    if not isinstance(aliases, dict):
        return {}
    return {str(k).strip(): str(v).strip() for k, v in aliases.items() if str(k).strip() and str(v).strip()}


def all_suite_aliases(library_dir: Path | None = None) -> dict[str, dict[str, str]]:
    """返回全部模板套的 `{套名: {逻辑名: 实际模板 stem}}` 映射。"""
    out: dict[str, dict[str, str]] = {}
    for name, cfg in load_all_suites(library_dir=library_dir).items():
        aliases = cfg.get("aliases")
        if isinstance(aliases, dict) and aliases:
            out[name] = {
                str(k).strip(): str(v).strip()
                for k, v in aliases.items()
                if str(k).strip() and str(v).strip()
            }
    return out


def canonical_template_name(stem: str, library_dir: Path | None = None) -> str:
    """把带序号/机构专属模板名归一成标准逻辑名（如 08新闻稿模板 → 简报）。"""
    raw = str(stem or "").strip()
    if not raw:
        return ""
    rev: dict[str, str] = {}
    for aliases in all_suite_aliases(library_dir=library_dir).values():
        for logical, actual in aliases.items():
            rev.setdefault(actual, logical)
    if raw in rev:
        return rev[raw]
    stripped = re.sub(r"^\d+[-_.\s]*", "", raw).strip()
    return rev.get(stripped, stripped or raw)


def extended_plan_rows_for(tpl_stem: str, library_dir: Path | None = None) -> dict[str, int]:
    """查询指定模板 stem 的扩展行数上限（如 `01计划书` → `{"环节": 10, "物资": 11}`）。"""
    stem = str(tpl_stem or "").strip()
    if not stem:
        return {}
    for cfg in load_all_suites(library_dir=library_dir).values():
        ext = cfg.get("extended_plan_rows")
        if isinstance(ext, dict) and isinstance(ext.get(stem), dict):
            return {str(k): int(v) for k, v in ext[stem].items() if isinstance(v, (int, float))}
    return {}


def known_orgs(library_dir: Path | None = None) -> list[tuple[str, str, str]]:
    """返回所有已配置机构的 `(full_name, short_name, brand)` 列表。"""
    out: list[tuple[str, str, str]] = []
    seen: set[str] = set()
    for cfg in load_all_suites(library_dir=library_dir).values():
        org = cfg.get("org")
        if not isinstance(org, dict):
            continue
        full = str(org.get("full_name") or "").strip()
        short = str(org.get("short_name") or "").strip()
        brand = str(org.get("brand") or "").strip()
        if full and brand and full not in seen:
            seen.add(full)
            out.append((full, short or f"{brand}社工", brand))
    return out


def default_org_name(library_dir: Path | None = None) -> str:
    """返回默认模板套对应的机构全称。"""
    cfg = load_suite(DEFAULT_SUITE_NAME, library_dir=library_dir)
    org = cfg.get("org")
    if isinstance(org, dict) and str(org.get("full_name") or "").strip():
        return str(org["full_name"]).strip()
    return "成都市益嘉仁社会工作服务中心"


def suite_consumable_whitelist(
    suite_name: str,
    library_dir: Path | None = None,
) -> list[str]:
    """返回报销账实核对免检耗材白名单（suite.yaml v2，缺失时回退默认基线）。"""
    cfg = load_suite(suite_name, library_dir=library_dir)
    raw = cfg.get("reimburse_consumable_whitelist")
    if isinstance(raw, list):
        cleaned = [str(x).strip() for x in raw if str(x).strip()]
        if cleaned:
            return cleaned
    return list(DEFAULT_REIMBURSE_CONSUMABLE_WHITELIST)


def suite_project_deliverables(
    suite_name: str,
    library_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """返回项目级档案清单（原 19 项配置化，缺失时回退默认基线）。"""
    cfg = load_suite(suite_name, library_dir=library_dir)
    raw = cfg.get("project_deliverables")
    if isinstance(raw, list) and raw:
        return [copy.deepcopy(item) for item in raw if isinstance(item, dict)]
    return [copy.deepcopy(item) for item in DEFAULT_PROJECT_DELIVERABLES]


def _activity_deliverable_index(cfg: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """汇总 activity 交付物定义索引，供 group / group_session 引用 key 时展开。"""
    index = {d["key"]: copy.deepcopy(d) for d in DEFAULT_ACTIVITY_DELIVERABLES}
    for d in DEFAULT_CASE_DELIVERABLES:
        index.setdefault(d["key"], copy.deepcopy(d))
    profiles = cfg.get("unit_profiles")
    if isinstance(profiles, dict):
        act_prof = profiles.get("activity")
        if isinstance(act_prof, dict) and isinstance(act_prof.get("deliverables"), list):
            for entry in act_prof["deliverables"]:
                if isinstance(entry, dict) and entry.get("key"):
                    index[str(entry["key"])] = copy.deepcopy(entry)
    return index


def suite_unit_profile(
    suite_name: str,
    unit_kind: str = "activity",
    library_dir: Path | None = None,
) -> dict[str, Any]:
    """返回指定服务单元类型（activity/group/group_session/case）的完整配置档。

    - 若交付物列表中某项是字符串 key，则自动从 `activity` 定义或默认基线展开为完整字典。
    - 返回结构：`{"unit_kind": ..., "packs": {...}, "deliverables": [{key, seq, prefix, name, kind, ...}]}`。
    """
    kind = str(unit_kind or "activity").strip() or "activity"
    if kind not in VALID_UNIT_KINDS:
        kind = "activity"
    cfg = load_suite(suite_name, library_dir=library_dir)
    profiles = cfg.get("unit_profiles") if isinstance(cfg.get("unit_profiles"), dict) else {}
    base_prof = DEFAULT_UNIT_PROFILES.get(kind, DEFAULT_UNIT_PROFILES["activity"])
    raw_prof = profiles.get(kind) if isinstance(profiles.get(kind), dict) else {}

    packs = copy.deepcopy(base_prof.get("packs") or {})
    if isinstance(raw_prof.get("packs"), dict):
        for pk, pv in raw_prof["packs"].items():
            if isinstance(pv, list):
                packs[str(pk)] = [str(x).strip() for x in pv if str(x).strip()]

    raw_dlvs = raw_prof.get("deliverables")
    if not isinstance(raw_dlvs, list) or not raw_dlvs:
        raw_dlvs = base_prof.get("deliverables") or []

    idx = _activity_deliverable_index(cfg)
    expanded: list[dict[str, Any]] = []
    for entry in raw_dlvs:
        if isinstance(entry, str):
            k = entry.strip()
            if k in idx:
                expanded.append(copy.deepcopy(idx[k]))
            elif k:
                expanded.append({"key": k, "name": k, "kind": "generated_doc"})
        elif isinstance(entry, dict) and str(entry.get("key") or "").strip():
            k = str(entry["key"]).strip()
            merged = copy.deepcopy(idx.get(k, {}))
            merged.update(copy.deepcopy(entry))
            expanded.append(merged)

    return {
        "unit_kind": kind,
        "packs": packs,
        "deliverables": expanded,
    }


def validate_suite_config(data: Any) -> list[str]:
    """校验 suite.yaml 结构（兼容 v1 与 v2），返回错误消息列表（空列表表示通过）。"""
    errs: list[str] = []
    if not isinstance(data, dict):
        return ["suite.yaml 顶层必须是字典（mapping）"]
    if "version" in data:
        ver = data["version"]
        if not isinstance(ver, int) or ver not in (1, 2):
            errs.append(f"version 必须是 1 或 2：{ver!r}")
    if "org" in data:
        org = data["org"]
        if not isinstance(org, dict):
            errs.append("org 必须是字典")
        else:
            prefix = str(org.get("code_prefix") or "").strip()
            if prefix and not re.fullmatch(r"[A-Z]{2,10}", prefix):
                errs.append(f"org.code_prefix 格式非法（需 2-10 位大写字母）：{prefix}")
    if "aliases" in data:
        if not isinstance(data["aliases"], dict):
            errs.append("aliases 必须是字典（逻辑名 -> 模板文件名）")
        else:
            for k, v in data["aliases"].items():
                if not isinstance(k, str) or not isinstance(v, str) or not k.strip() or not v.strip():
                    errs.append(f"aliases 键值必须是非空字符串：{k!r} -> {v!r}")
    if "extended_plan_rows" in data:
        ext = data["extended_plan_rows"]
        if not isinstance(ext, dict):
            errs.append("extended_plan_rows 必须是字典")
        else:
            for tpl, mapping in ext.items():
                if not isinstance(mapping, dict):
                    errs.append(f"extended_plan_rows.{tpl} 必须是字典")
                    continue
                for col, limit in mapping.items():
                    if not isinstance(limit, int) or limit <= 0:
                        errs.append(f"extended_plan_rows.{tpl}.{col} 必须是正整数：{limit!r}")
    if "reimburse_consumable_whitelist" in data:
        wl = data["reimburse_consumable_whitelist"]
        if not isinstance(wl, list) or any(not isinstance(x, str) or not x.strip() for x in wl):
            errs.append("reimburse_consumable_whitelist 必须是非空字符串列表")
    if "project_deliverables" in data:
        pds = data["project_deliverables"]
        if not isinstance(pds, list):
            errs.append("project_deliverables 必须是列表")
        else:
            for i, item in enumerate(pds):
                if not isinstance(item, dict) or not str(item.get("key") or "").strip():
                    errs.append(f"project_deliverables[{i}] 必须是包含非空 key 的字典")
                    continue
                if "keywords" in item and (not isinstance(item["keywords"], list) or not all(isinstance(w, str) for w in item["keywords"])):
                    errs.append(f"project_deliverables[{i}].keywords 必须是字符串列表")
    if "unit_profiles" in data:
        ups = data["unit_profiles"]
        if not isinstance(ups, dict):
            errs.append("unit_profiles 必须是字典")
        else:
            for kind, prof in ups.items():
                if kind not in VALID_UNIT_KINDS:
                    errs.append(f"unit_profiles.{kind} 非法单元类型（可选：{', '.join(VALID_UNIT_KINDS)}）")
                if not isinstance(prof, dict):
                    errs.append(f"unit_profiles.{kind} 必须是字典")
                    continue
                if "packs" in prof and not isinstance(prof["packs"], dict):
                    errs.append(f"unit_profiles.{kind}.packs 必须是字典")
                if "deliverables" in prof:
                    dlvs = prof["deliverables"]
                    if not isinstance(dlvs, list):
                        errs.append(f"unit_profiles.{kind}.deliverables 必须是列表")
                    else:
                        for j, d in enumerate(dlvs):
                            if isinstance(d, str):
                                if not d.strip():
                                    errs.append(f"unit_profiles.{kind}.deliverables[{j}] 不能为空字符串")
                            elif isinstance(d, dict):
                                if not str(d.get("key") or "").strip():
                                    errs.append(f"unit_profiles.{kind}.deliverables[{j}] 缺少非空 key")
                                dkind = d.get("kind")
                                if dkind is not None and dkind not in VALID_DELIVERABLE_KINDS:
                                    errs.append(
                                        f"unit_profiles.{kind}.deliverables[{j}].kind 非法：{dkind!r}"
                                    )
                            else:
                                errs.append(f"unit_profiles.{kind}.deliverables[{j}] 必须是字符串或字典")
    return errs


# ------------------------------------------------------------------
# 模板套定位 helper（自 api/shared/domain.py 迁入）
# ------------------------------------------------------------------
import os as _os  # noqa: E402
import re as _re  # noqa: E402

DEFAULT_TEMPLATE_SUITE = _os.environ.get("SOCIALWORK_DEFAULT_SUITE", "益嘉仁").strip() or "益嘉仁"


def _default_library_dir() -> Path:
    root = Path(_os.environ.get("SOCIAL_WORK_ROOT", "/srv/social-work"))
    return root / "templates" / "library"


def validate_suite_name(suite: str | None = None) -> str:
    raw = str(suite or "").strip()
    if not raw:
        return DEFAULT_TEMPLATE_SUITE
    if raw in (".", "..") or "/" in raw or "\\" in raw or ".." in raw or any(ch in raw for ch in "*?[]"):
        raise ValueError(f"模板套名称非法：{raw}")
    return raw


def list_template_suites(library_dir: Path | None = None) -> list[str]:
    lib = library_dir or _default_library_dir()
    if not lib.is_dir():
        return []
    return sorted(p.name for p in lib.iterdir() if p.is_dir() and not p.name.startswith("."))


def find_template(name: str, suite: str | None = None, library_dir: Path | None = None) -> Path:
    """按逻辑名在模板套目录中定位 .docx/.xlsx 模板（精确 → 别名 → 去数字序号兜底）。"""
    raw = str(name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw or any(ch in raw for ch in "*?[]"):
        raise ValueError(f"模板名非法：{raw}")
    suite_name = validate_suite_name(suite)
    lib = library_dir or _default_library_dir()
    suite_dir = lib / suite_name
    if not suite_dir.is_dir():
        raise FileNotFoundError(f"模板套不存在：{suite_name}")
    candidates = [raw]
    alias = suite_template_aliases(suite_name, library_dir=lib).get(raw)
    if alias and alias not in candidates:
        candidates.append(alias)
    for cand in candidates:
        hits = sorted(
            p for p in suite_dir.glob(f"{cand}.*")
            if p.is_file() and p.suffix.lower() in (".docx", ".xlsx")
        )
        if hits:
            return hits[0]
        hits = sorted(
            p for p in suite_dir.glob("*")
            if p.is_file() and p.suffix.lower() in (".docx", ".xlsx") and p.stem.strip() == cand
        )
        if hits:
            return hits[0]
    hits = sorted(
        p for p in suite_dir.glob("*")
        if p.is_file() and p.suffix.lower() in (".docx", ".xlsx")
        and _re.sub(r"^\d+[-_.\s]*", "", p.stem.strip()) == raw
    )
    if hits:
        return hits[0]
    raise FileNotFoundError(f"模板不存在：{suite_name}/{raw}")
