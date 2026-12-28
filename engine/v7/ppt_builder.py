"""v7 项目/活动汇报 PPT 生成器（薄兼容壳）。

具体实现已拆分为 4 层可约束框架包 `engine.v7.ppt`：
- collector：确定性素材采集（双过滤）
- skill：声明式叙事 Skill 约束（config/ppt_skills.yaml）
- planner：纯 JSON DeckSpec 剧本策划
- renderer：模板版式确定性渲染

本模块仅 re-export 既有公开符号，保证 ppt_jobs.py / v7_ppt.py 与既有测试零破坏。
"""
from __future__ import annotations

from engine.v7.ppt import (
    PURPOSE_LABELS,
    TEMPLATE_PRESETS,
    build_deck_spec,
    collect_project_ppt_materials,
    generate_project_ppt_bytes,
    plan_project_ppt,
    render_deck_bytes,
)

__all__ = [
    "PURPOSE_LABELS",
    "TEMPLATE_PRESETS",
    "collect_project_ppt_materials",
    "build_deck_spec",
    "plan_project_ppt",
    "render_deck_bytes",
    "generate_project_ppt_bytes",
]
