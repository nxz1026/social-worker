#!/usr/bin/env python3
"""项目主数据读取（供权限授权、管理台、API Key 及人员模块复用）。"""
from __future__ import annotations

import os
from pathlib import Path

import yaml


def _default_projects_root() -> Path:
    explicit = os.environ.get("SOCIAL_WORK_PROJECTS")
    if explicit:
        return Path(explicit)
    root = os.environ.get("SOCIAL_WORK_ROOT")
    if root:
        return Path(root) / "projects"
    return Path("/srv/social-work/projects")


PROJECTS_ROOT = _default_projects_root()


def _safe_name(name: str) -> str:
    """项目名校验：空串、`.`、`..`、含斜杠、绝对路径一律拒绝。"""
    raw = str(name if name is not None else "").strip()
    if not raw:
        raise ValueError("项目名不能为空")
    if raw in (".", "..") or ".." in raw:
        raise ValueError(f"项目名非法：{raw}")
    if "/" in raw or "\\" in raw:
        raise ValueError(f"项目名不能包含路径分隔符：{raw}")
    if Path(raw).is_absolute():
        raise ValueError(f"项目名不能是绝对路径：{raw}")
    return raw


def _project_dir(name: str) -> Path:
    """校验后的项目目录；顺带做一次 resolve 越界检查。"""
    raw = _safe_name(name)
    root = Path(PROJECTS_ROOT)
    path = root / raw
    try:
        path.resolve().relative_to(root.resolve())
    except ValueError:
        raise ValueError(f"项目路径越界：{raw}")
    return path


def _yaml_in(project_dir: Path) -> Path | None:
    """目录里的项目 yaml：优先 <目录名>.yaml，否则取排序后第一个。"""
    if not project_dir.is_dir():
        return None
    candidates = sorted(project_dir.glob("*.yaml"))
    if not candidates:
        return None
    same = project_dir / f"{project_dir.name}.yaml"
    return same if same.is_file() else candidates[0]


def _read_yaml(path: Path) -> dict:
    """读 yaml；解析失败抛 ValueError。"""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ValueError(f"yaml 解析失败：{path.name}：{exc}")
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ValueError(f"yaml 根节点不是映射：{path.name}")
    return data


def _as_int(value) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def load_project(name: str) -> dict:
    """读单个项目 yaml。目录 / yaml 不存在抛 FileNotFoundError，解析失败抛 ValueError。"""
    project_dir = _project_dir(name)
    if not project_dir.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{name}")
    yaml_path = _yaml_in(project_dir)
    if yaml_path is None:
        raise FileNotFoundError(f"项目没有 yaml：{name}")
    return _read_yaml(yaml_path)


def list_projects() -> list[dict]:
    """扫 projects/*/*.yaml，返回 [{name, yaml_path, data, has_config}]。"""
    root = Path(PROJECTS_ROOT)
    if not root.is_dir():
        return []
    out: list[dict] = []
    for project_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        yaml_path = _yaml_in(project_dir)
        out.append({
            "name": project_dir.name,
            "yaml_path": str(yaml_path) if yaml_path else None,
            "data": _read_yaml(yaml_path) if yaml_path else None,
            "has_config": yaml_path is not None,
        })
    return out


def project_meta(name: str) -> dict:
    """项目元数据：{name, short, code, code_rules, establish_month, act_types, has_config}。"""
    project_dir = _project_dir(name)
    if not project_dir.is_dir():
        raise FileNotFoundError(f"项目目录不存在：{name}")
    yaml_path = _yaml_in(project_dir)
    if yaml_path is None:
        return {
            "name": name,
            "short": name,
            "code": "",
            "code_rules": {},
            "establish_month": None,
            "act_types": {},
            "has_config": False,
        }

    data = _read_yaml(yaml_path)
    proj = data.get("project") if isinstance(data.get("project"), dict) else {}
    rules = proj.get("code_rules")
    if not isinstance(rules, dict):
        rules = {}
    act_types = rules.get("act_types")
    if not isinstance(act_types, dict):
        act_types = {}
    return {
        "name": name,
        "short": str(proj.get("short") or name),
        "code": str(proj.get("code") or ""),
        "code_rules": rules,
        "establish_month": _as_int(rules.get("establish_month")),
        "act_types": {str(k): _as_int(v) for k, v in act_types.items()},
        "has_config": True,
    }
