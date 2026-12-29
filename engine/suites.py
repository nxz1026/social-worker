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

def _load_defaults_yaml() -> dict[str, Any]:
    path = BUILTIN_SUITES_DIR / "_defaults.yaml"
    if not path.is_file():
        return {}
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    return raw if isinstance(raw, dict) else {}


_DEFAULTS = _load_defaults_yaml()
DEFAULT_REIMBURSE_CONSUMABLE_WHITELIST: tuple[str, ...] = tuple(
    _DEFAULTS.get("reimburse_consumable_whitelist") or ()
)
DEFAULT_PROJECT_DELIVERABLES: tuple[dict[str, Any], ...] = tuple(
    _DEFAULTS.get("project_deliverables") or ()
)
DEFAULT_ACTIVITY_DELIVERABLES: tuple[dict[str, Any], ...] = tuple(
    _DEFAULTS.get("activity_deliverables") or ()
)
DEFAULT_CASE_DELIVERABLES: tuple[dict[str, Any], ...] = tuple(
    _DEFAULTS.get("case_deliverables") or ()
)
_RAW_UNIT_PROFILES: dict[str, dict[str, Any]] = dict(_DEFAULTS.get("unit_profiles") or {})
DEFAULT_UNIT_PROFILES: dict[str, dict[str, Any]] = {
    "activity": {
        "packs": copy.deepcopy((_RAW_UNIT_PROFILES.get("activity") or {}).get("packs") or {}),
        "deliverables": [copy.deepcopy(d) for d in DEFAULT_ACTIVITY_DELIVERABLES],
    },
    "group": copy.deepcopy(_RAW_UNIT_PROFILES.get("group") or {}),
    "group_session": copy.deepcopy(_RAW_UNIT_PROFILES.get("group_session") or {}),
    "case": {
        "packs": copy.deepcopy((_RAW_UNIT_PROFILES.get("case") or {}).get("packs") or {}),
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
            if p.is_file() and not p.stem.startswith("_"):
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
            return {
                str(k): int(v)
                for k, v in ext[stem].items()
                if isinstance(v, (int, float)) and not isinstance(v, bool)
            }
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
        if isinstance(ver, bool) or not isinstance(ver, int) or ver not in (1, 2):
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
                    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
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
DEFAULT_TEMPLATE_SUITE = DEFAULT_SUITE_NAME


def validate_suite_name(suite: str | None = None) -> str:
    raw = str(suite or "").strip()
    if not raw:
        return DEFAULT_TEMPLATE_SUITE
    if raw in (".", "..") or "/" in raw or "\\" in raw or ".." in raw or any(ch in raw for ch in "*?[]"):
        raise ValueError(f"模板套名称非法：{raw}")
    return raw


def list_template_suites(library_dir: Path | None = None) -> list[str]:
    lib = library_dir or _default_library_dir()
    if lib is None or not lib.is_dir():
        return []
    return sorted(p.name for p in lib.iterdir() if p.is_dir() and not p.name.startswith("."))


def find_template(name: str, suite: str | None = None, library_dir: Path | None = None) -> Path:
    """按逻辑名在模板套目录中定位 .docx/.xlsx 模板（精确 → 别名 → 去数字序号兜底）。"""
    raw = str(name or "").strip()
    if not raw or "/" in raw or "\\" in raw or ".." in raw or any(ch in raw for ch in "*?[]"):
        raise ValueError(f"模板名非法：{raw}")
    suite_name = validate_suite_name(suite)
    lib = library_dir or _default_library_dir()
    if lib is None or not lib.is_dir():
        raise FileNotFoundError(f"模板库目录不存在：{lib}")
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
        and re.sub(r"^\d+[-_.\s]*", "", p.stem.strip()) == raw
    )
    if hits:
        return hits[0]
    raise FileNotFoundError(f"模板不存在：{suite_name}/{raw}")
