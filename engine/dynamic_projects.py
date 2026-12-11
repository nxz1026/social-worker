#!/usr/bin/env python3
"""动态项目 → 归档流水线规则。

`POST /api/docs` 的归档链路（archive.py → scan-inbox.py）原本只认
`feishu-flow.yaml` 里手写的三个历史项目（huimin / huadu_baozhang / huadu_jili），
新建项目上传文档一律 500「未知项目」。

这里把 `<root>/projects/<目录名>/<目录名>.yaml` 里的每个项目合成一条归档规则：

    key    = project.short（缺省用目录名）
    label  = 目录名（= 项目中文全名）
    vault  = vault-<key>
    folder = ""            # 新项目不配飞书目录：只落本地，不推到飞书

调用方（archive.py / scan-inbox.py / api.routes.docs）用同一份规则，保证
「API 判定的 key」「归档写入的 key」「台账里的 key」三者一致。

规则只读，不建目录、不碰项目 yaml。
"""
from __future__ import annotations

from pathlib import Path

import yaml


def _project_yaml(project_dir: Path) -> Path | None:
    """项目目录里的主数据 yaml：优先同名文件，其次第一个 *.yaml。"""
    same = project_dir / f"{project_dir.name}.yaml"
    if same.is_file():
        return same
    for p in sorted(project_dir.glob("*.yaml")):
        if p.is_file():
            return p
    return None


def _short_of(project_dir: Path, data: dict | None) -> str:
    """yaml 里的 project.short；没有就用目录名。"""
    proj = (data or {}).get("project") if isinstance(data, dict) else None
    short = str((proj or {}).get("short") or "").strip()
    return short or project_dir.name


def dynamic_projects(root, taken=()) -> dict[str, dict]:
    """扫 <root>/projects/* 合成归档规则。

    taken：已被历史 feishu-flow 占用的 key，动态项目撞名时加 `-p2` 后缀，
    不覆盖历史规则（否则新项目会写进旧项目的 vault）。
    """
    base = Path(root) / "projects"
    if not base.is_dir():
        return {}
    used = set(str(k) for k in taken)
    out: dict[str, dict] = {}
    for project_dir in sorted(p for p in base.iterdir()
                              if p.is_dir() and not p.name.startswith(".")):
        try:
            yml = _project_yaml(project_dir)
            data = yaml.safe_load(yml.read_text(encoding="utf-8")) if yml else {}
        except Exception:
            # 单个项目 yaml 坏了不能拖垮整轮归档：退回目录名当 key
            data = {}
        key = _short_of(project_dir, data)
        candidate = key
        i = 2
        while candidate in used:
            candidate = f"{key}-p{i}"
            i += 1
        used.add(candidate)
        out[candidate] = {
            "label": project_dir.name,
            "dataset": candidate,
            "vault": f"vault-{candidate}",
            "folder": "",
            "dynamic": True,
        }
    return out


def merged_projects(legacy: dict | None, root, taken=()) -> dict:
    """历史规则 + 动态项目；历史 key 优先（撞名时动态项目已自动加后缀）。"""
    out = dict(legacy or {})
    for key, meta in dynamic_projects(root, taken=taken).items():
        out.setdefault(key, meta)
    return out


def keyword_rules(projects: dict) -> dict[str, list[str]]:
    """给 classify_rules 用：key → [label]，让显式指定项目时规则表也认得。"""
    return {k: [str((v or {}).get("label") or k)]
            for k, v in (projects or {}).items() if isinstance(v, dict)}
