#!/usr/bin/env python3
"""统一 LLM 出口：文风解析 → prompt 拼装 → 调上游 → 解析 JSON。

本模块只依赖标准库和 yaml，不 import api 包（engine 不能依赖 FastAPI）。
LLM 的 endpoint / api_key / model 与 api/app.py 读同一份 config/api.yaml 的 llm 段。

任务用 TASKS 注册。目前有 brief（简报）、plan（计划书文字部分）、
summary（总结报告表格文字）与 supervision（监督记录的活动内容）。
"""
from __future__ import annotations

import sys
from typing import Callable

from . import projects

from .llm_client import (
    API_CONFIG_FALLBACK,
    LLMError,
    _api_config,
    _chat,
    _enforce_max_chars,
    _generate,
    _llm_settings,
    _normalize,
    _normalize_rows,
    _parse_json,
)
from .llm_prompts import (
    REPO_ROOT,
    STYLE_CONFIG_FALLBACK,
    STYLE_DIR,
    TASKS,
    _CJK_RE,
    _DEFAULT_STYLE,
    _PENALTY_FORBIDDEN,
    _PENALTY_REQUIRED_ALL,
    _PENALTY_REQUIRED_ANY,
    _PENALTY_WORDS,
    _STRIP_LEADING_PUNCT,
    _WORD_RE,
    _activity_type,
    _char_count,
    _collect_text,
    _facts_text,
    _load_examples,
    _project_default_style,
    _rewrite_note,
    _style_config_path,
    _task_spec,
    _word_count,
    build_prompt,
    load_style_config,
    resolve_style,
    self_check,
    task_check,
)


def write(task: str, facts: dict, *, style: str = "",
          style_config: dict | None = None,
          max_rewrite: int = 1,
          on_progress: "Callable[[str, int], None] | None" = None,
          context_block: str = "",
          extra_instructions: str = "") -> dict:
    """生成 → 自检 → 不达标则带自检意见重写 → 再自检。

    返回字段 dict，另带两个内部键（调用方 fill 时会忽略以 _ 开头的键）：
    "_check" 自检结果，"_rewrites" 实际重写次数。
    style 留空时按 facts 里的项目名称 / 活动名称自动定文风。
    """
    _task_spec(task)                       # 未知任务尽早报错，不浪费调用
    config = style_config if style_config is not None else load_style_config()
    chosen = str(style or "").strip() or resolve_style(
        str(facts.get("项目名称") or ""), str(facts.get("活动名称") or ""))
    prompt = build_prompt(task, facts, chosen, style_config=config,
                          context_block=context_block,
                          extra_instructions=extra_instructions)

    # 进度回调：一次 LLM 调用实测 50~100 秒，前端需要知道「还活着」。
    # stage: generating / checking / rewriting / done
    def _emit(stage: str, percent: int) -> None:
        if on_progress is None:
            return
        try:
            on_progress(stage, percent)
        except Exception:            # 进度上报失败绝不能影响生成
            pass

    _emit("generating", 10)
    result = _generate(task, prompt, chat_fn=_chat)
    _emit("checking", 55)
    check = self_check(task, result, chosen, style_config=config)

    rewrites = 0
    limit = max(0, int(max_rewrite or 0))
    while not check["ok"] and rewrites < limit:
        rewrites += 1
        _emit("rewriting", 60 + rewrites * 10)
        try:
            rewritten = _generate(
                task, prompt + "\n\n" + _rewrite_note(check), chat_fn=_chat)
        except LLMError as exc:
            # 重写失败不该把已经生成好的结果丢掉，保留原稿并在 stderr 说明
            print(f"自检重写失败，保留上一次结果：{exc}", file=sys.stderr)
            break
        result = rewritten
        _emit("checking", 80)
        check = self_check(task, result, chosen, style_config=config)
        print(f"文风自检第 {rewrites} 次重写后：{check['score']} 分，"
              f"{'通过' if check['ok'] else '仍未通过'}", file=sys.stderr)

    _emit("done", 100)
    from . import llm_prompts
    expected_org = llm_prompts.executer_org_name(facts)
    sanitized, org_fixed = llm_prompts.sanitize_org_names(result, expected_org)
    out = dict(sanitized)
    out["_check"] = check
    out["_rewrites"] = rewrites
    if org_fixed:
        out["_org_sanitized"] = expected_org
    return out
