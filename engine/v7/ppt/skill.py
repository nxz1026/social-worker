"""PPT 4 层框架 · 第 2 层：声明式叙事 Skill 加载与约束辅助。

从 config/ppt_skills.yaml 读取 4 套 purpose 约束与顶层 readability 硬预算；
文件缺失或解析失败时使用内置默认。
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import yaml

log = logging.getLogger("social-work.v7.ppt.skill")

_REPO_ROOT = Path(__file__).resolve().parents[3]
CONFIG_PATH = _REPO_ROOT / "config" / "ppt_skills.yaml"

_DEFAULT_READABILITY: dict[str, Any] = {
    "min_body_pt": 13,
    "max_chars_per_slide": 600,
    "bento_gap_in": 0.22,
    "available_bento_grids": ["two_col", "asymmetric", "hero_top", "three_col"],
}

_DEFAULT_PURPOSES: dict[str, dict[str, Any]] = {
    "evaluation": {
        "label": "中期 / 末期评估汇报",
        "narrative_goal": "以已开展活动的真实实绩为主线，用可核对的数据与执行清单交账，突出服务成效与居民获得感。",
        "default_sequence": [
            "cover",
            "kpi_overview",
            "alignment_2col",
            "story_case",
            "org_tier_chart",
            "finance_percent",
            "timeline_with_reflection",
            "closing",
        ],
        "story_focus": "outcome",
        "max_bullet_chars": 90,
        "max_bullets_per_slide": 5,
        "allow_empty_story_slide": False,
        "hide_expense_by_default": False,
        "missing_photo_prompt": "建议配图：{title} 现场互动 / 居民参与真实照片",
    },
    "publicity": {
        "label": "宣传展示 / 对外宣讲",
        "narrative_goal": "用有温度的故事与现场画面讲清项目价值，弱化经费细节，强化居民声音与品牌记忆点。",
        "default_sequence": ["cover", "kpi_overview", "story_case", "timeline_with_reflection", "closing"],
        "story_focus": "resident_voice",
        "max_bullet_chars": 80,
        "max_bullets_per_slide": 4,
        "allow_empty_story_slide": False,
        "hide_expense_by_default": True,
        "missing_photo_prompt": "建议配图：{title} 居民互动 / 活动现场抓拍（突出人物表情与场景氛围）",
    },
    "progress": {
        "label": "工作推进 / 内部复盘",
        "narrative_goal": "聚焦阶段推进节奏、待办排期与风险收口，让团队快速对齐进度与下一步动作。",
        "default_sequence": [
            "cover",
            "kpi_overview",
            "table_list",
            "story_case",
            "timeline_with_reflection",
            "closing",
        ],
        "story_focus": "progress",
        "max_bullet_chars": 90,
        "max_bullets_per_slide": 5,
        "allow_empty_story_slide": False,
        "hide_expense_by_default": False,
        "missing_photo_prompt": "建议配图：{title} 推进节点 / 团队协作现场照片",
    },
    "party": {
        "label": "党建 / 上级督导汇报",
        "narrative_goal": "突出党建引领与组织统筹，以规范台账、实绩数据和典型做法接受上级督导检查。",
        "default_sequence": [
            "cover",
            "kpi_overview",
            "alignment_2col",
            "story_case",
            "org_tier_chart",
            "timeline_with_reflection",
            "closing",
        ],
        "story_focus": "party_lead",
        "max_bullet_chars": 90,
        "max_bullets_per_slide": 5,
        "allow_empty_story_slide": False,
        "hide_expense_by_default": False,
        "missing_photo_prompt": "建议配图：{title} 党建引领 / 党员志愿服务现场照片",
    },
}


def _read_config(path: Path | None = None) -> dict[str, Any]:
    p = path or CONFIG_PATH
    if not p.is_file():
        return {}
    try:
        raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
        return raw if isinstance(raw, dict) else {}
    except Exception as exc:  # noqa: BLE001
        log.warning("读取 PPT Skill 配置失败 %s，使用内置默认：%s", p, exc)
        return {}


def get_readability_rules() -> dict[str, Any]:
    """返回可读性硬预算（字号下限 / 单页字数上限 / Bento 间距 / 可用栅格）。"""
    rules: dict[str, Any] = {
        "min_body_pt": _DEFAULT_READABILITY["min_body_pt"],
        "max_chars_per_slide": _DEFAULT_READABILITY["max_chars_per_slide"],
        "bento_gap_in": _DEFAULT_READABILITY["bento_gap_in"],
        "available_bento_grids": list(_DEFAULT_READABILITY["available_bento_grids"]),
    }
    raw = _read_config()
    cfg = raw.get("readability") if isinstance(raw, dict) else None
    if isinstance(cfg, dict):
        for key in ("min_body_pt", "max_chars_per_slide", "bento_gap_in"):
            if cfg.get(key) is not None:
                try:
                    rules[key] = int(cfg[key]) if key != "bento_gap_in" else float(cfg[key])
                except (TypeError, ValueError):
                    pass
        grids = cfg.get("available_bento_grids")
        if isinstance(grids, list) and grids:
            rules["available_bento_grids"] = [str(g).strip() for g in grids if str(g).strip()]
    return rules


def _load_purposes(path: Path | None = None) -> dict[str, dict[str, Any]]:
    p = path or CONFIG_PATH
    if not p.is_file():
        return {k: dict(v) for k, v in _DEFAULT_PURPOSES.items()}
    try:
        raw = _read_config(p)
        purposes = raw.get("purposes") if isinstance(raw, dict) else None
        if not isinstance(purposes, dict) or not purposes:
            raise ValueError("purposes 缺失或为空")
        merged: dict[str, dict[str, Any]] = {}
        for key, val in purposes.items():
            if not isinstance(val, dict):
                continue
            base = dict(_DEFAULT_PURPOSES.get(str(key), _DEFAULT_PURPOSES["evaluation"]))
            base.update(val)
            merged[str(key)] = base
        if not merged:
            raise ValueError("无有效 purpose 配置")
        # 保证内置 4 套齐全（外部文件漏配时补齐）
        for key, val in _DEFAULT_PURPOSES.items():
            if key not in merged:
                merged[key] = dict(val)
        return merged
    except Exception as exc:  # noqa: BLE001
        log.warning("读取 PPT Skill 配置失败 %s，使用内置默认：%s", p, exc)
        return {k: dict(v) for k, v in _DEFAULT_PURPOSES.items()}


def list_available_skills() -> dict[str, dict[str, Any]]:
    return {k: dict(v) for k, v in _load_purposes().items()}


def get_purpose_skill(purpose: str) -> dict[str, Any]:
    purposes = _load_purposes()
    key = str(purpose or "").strip().lower()
    if key not in purposes:
        key = "evaluation"
    return dict(purposes[key])


PURPOSE_LABELS: dict[str, str] = {
    k: str(v.get("label") or k) for k, v in _load_purposes().items()
}


def build_planner_constraints_text(purpose: str, custom_prompt: str = "") -> str:
    skill = get_purpose_skill(purpose)
    readability = get_readability_rules()
    lines = [
        f"用途：{skill.get('label')}",
        f"叙事主线目标：{skill.get('narrative_goal')}",
        f"推荐版式序列：{' -> '.join(str(x) for x in (skill.get('default_sequence') or []))}",
        f"故事页侧重：{skill.get('story_focus')}",
        f"单条要点字数上限：{skill.get('max_bullet_chars')}",
        f"单页要点条数上限：{skill.get('max_bullets_per_slide')}",
        f"正文字号下限：{readability.get('min_body_pt')}pt",
        f"单页字数上限：{readability.get('max_chars_per_slide')}",
        f"Bento 卡片间距下限：{readability.get('bento_gap_in')}in",
        f"无实质内容绝不生成故事页：{not bool(skill.get('allow_empty_story_slide', False))}",
        f"默认隐藏经费明细：{bool(skill.get('hide_expense_by_default', False))}",
    ]
    cp = (custom_prompt or "").strip()
    if cp:
        lines.append(f"用户补充要求：{cp}")
    return "\n".join(lines)
