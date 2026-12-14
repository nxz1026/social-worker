"""声明式模板套配置（suite.yaml）加载与查询。

将机构/模板套差异从业务代码中抽离为数据配置：
- 仓库内置默认配置：`config/suites/<套名>.yaml`
- 模板库覆盖/新增配置：`<templates_library>/<套名>/suite.yaml`
  （新增机构时只需在模板套目录放入 `suite.yaml`，无需修改 Python 代码）
"""
from __future__ import annotations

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

# 通用活动编号正则：兼容任意机构大写字母前缀（如 CDYJR / CDYC / 新机构前缀）
GENERIC_CODE_RE = re.compile(r"[A-Z]{2,10}\d{4}\d{3}-[Cc]-\d{6,7}")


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
    name = str(suite_name or "").strip() or DEFAULT_SUITE_NAME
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


def validate_suite_config(data: Any) -> list[str]:
    """校验 suite.yaml 结构，返回错误消息列表（空列表表示通过）。"""
    errs: list[str] = []
    if not isinstance(data, dict):
        return ["suite.yaml 顶层必须是字典（mapping）"]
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
    return errs
