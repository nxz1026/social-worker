#!/usr/bin/env python3
"""去 AI 味检测与最小改写引擎（引用上游 lieflat-less-ai-tone，不做源码拷贝）。"""
from __future__ import annotations

import importlib.util
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

from .llm_client import _chat

VALID_DOC_TYPES = {"plan", "brief", "summary"}
DOC_TYPE_LABELS = {
    "plan": "活动计划书",
    "brief": "活动简报",
    "summary": "活动总结",
}

DEFAULT_AI_TONE_DIR = Path("/home/ubuntu/opt/lieflat-less-ai-tone")

# 社工公文常见冒号前缀：属于规范格式，不判为 AI 味提示语冒号
_SOCIAL_WORK_COLON_WHITELIST = (
    "活动时间：",
    "活动地点：",
    "活动主题：",
    "活动对象：",
    "活动目标：",
    "活动流程：",
    "活动内容：",
    "参与人数：",
    "服务对象：",
    "具体如下：",
    "总结：",
)


def _upstream_dir() -> Path:
    env = os.environ.get("AI_TONE_DIR")
    if env:
        return Path(env).expanduser()
    if os.environ.get("SOCIALWORK_IN_CONTAINER") == "1" or Path("/.dockerenv").exists():
        raise FileNotFoundError("容器环境下必须通过环境变量 AI_TONE_DIR 指定上游目录")
    return DEFAULT_AI_TONE_DIR


@lru_cache(maxsize=2)
def _load_upstream_detect(detect_path_str: str) -> Any:
    detect_path = Path(detect_path_str)
    if not detect_path.is_file():
        raise RuntimeError(f"未找到上游检测脚本: {detect_path}")
    spec = importlib.util.spec_from_file_location("lieflat_detect", detect_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"无法加载上游检测脚本: {detect_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _get_detect_module() -> Any:
    return _load_upstream_detect(str(_upstream_dir() / "scripts" / "detect.py"))


def _validate_doc_type(doc_type: str) -> str:
    dt = (doc_type or "summary").strip().lower()
    if dt not in VALID_DOC_TYPES:
        raise ValueError(f"不支持的文书类型: {doc_type}，可选: {', '.join(sorted(VALID_DOC_TYPES))}")
    return dt


def detect_ai_tone(text: str, doc_type: str = "summary") -> dict[str, Any]:
    """调用上游 detect.py 做纯脚本层检测，并按社工语境做白名单过滤。"""
    dt = _validate_doc_type(doc_type)
    content = (text or "").strip()
    if not content:
        return {
            "doc_type": dt,
            "hanzi_count": 0,
            "issue_count": 0,
            "findings": [],
            "fingerprints": {"dash_per_1k": 0.0, "semicolon_per_1k": 0.0},
            "metrics": {},
        }

    mod = _get_detect_module()
    raw = mod.measure_docs([("draft.md", content)])

    # 建立规则元数据索引：name -> (level, advice)
    rule_meta = {name: (level, advice) for level, name, _, _, advice in mod.REGEX_HITS}

    findings: list[dict[str, Any]] = []
    for name, hits in (raw.get("hits") or {}).items():
        level, advice = rule_meta.get(name, ("B", ""))
        # 过滤上游已否决特征（X 级）
        if level == "X":
            continue
        for h in hits:
            excerpt = str(h.get("excerpt") or "")
            if name == "提示语冒号" and any(excerpt.startswith(w) for w in _SOCIAL_WORK_COLON_WHITELIST):
                continue
            findings.append({
                "rule": name,
                "level": level,
                "line": h.get("line", 1),
                "excerpt": excerpt,
                "advice": advice,
            })

    meta = raw.get("meta") or {}
    char_density = raw.get("char_density") or {}
    structure = raw.get("structure") or {}

    return {
        "doc_type": dt,
        "hanzi_count": int(mod.hanzi(content)),
        "issue_count": len(findings),
        "findings": findings,
        "fingerprints": {
            "dash_per_1k": round(float(char_density.get("破折号") or 0), 2),
            "semicolon_per_1k": round(float(char_density.get("分号") or 0), 2),
        },
        "metrics": {
            "sent_cv": structure.get("句长CV"),
            "sect_cv": structure.get("节长CV"),
            "head_per_1k": structure.get("小标题/千字"),
            "iso2_per_100p": structure.get("两句同构/百段"),
        },
    }


def rewrite_ai_tone(
    text: str,
    doc_type: str = "summary",
    findings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """基于检测命中项做最小改写，并自动复测前后指标。"""
    dt = _validate_doc_type(doc_type)
    original = (text or "").strip()
    if not original:
        raise ValueError("待改写文本不能为空")

    before_report = detect_ai_tone(original, dt)
    active_findings = findings if findings is not None else before_report["findings"]

    if active_findings:
        issue_lines = "\n".join(
            f"- 第{f.get('line', '?')}行 [{f.get('rule', '')}] 「{f.get('excerpt', '')}」：{f.get('advice', '')}"
            for f in active_findings[:20]
        )
    else:
        issue_lines = "- 未命中硬性套话规则，请仅做轻度语感顺滑，去掉生硬连接词与冗余修饰。"

    doc_label = DOC_TYPE_LABELS[dt]
    prompt = f"""你是一位资深社工督导兼文字编辑。请对下面这篇【{doc_label}】做「最小去 AI 味改写」。

硬性约束：
1. 必须保留原文的所有事实、数字、日期、人名、地点、服务对象信息及社工专业术语，严禁编造任何原文没有的内容。
2. 必须保留原文的公文结构与「一、二、三」等小标题，不得擅自删减段落或打乱结构。
3. 只针对下方列出的问题片段做最小幅度改写，其余本来通顺的句子尽量保持原样。
4. 直接输出改写后的完整正文，不要加任何开场白、解释或总结。

检测出的问题：
{issue_lines}

原文：
{original}
"""
    rewritten = _chat(prompt).strip()
    after_report = detect_ai_tone(rewritten, dt)

    return {
        "doc_type": dt,
        "original": original,
        "rewritten": rewritten,
        "before_report": before_report,
        "after_report": after_report,
    }
