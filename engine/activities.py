#!/usr/bin/env python3
"""按 indicators 拆活动清单与计划/历史目录名配对。

活动目录命名规则：<两位序号>-<指标名>-第<中文序数>期。
序号全局连续，不按 indicator 的 code 走。
"""
from __future__ import annotations

import re

CN_NUMS = "一二三四五六七八九十"
_CN_DIGITS = "零一二三四五六七八九"
_SEQ_PREFIX_RE = re.compile(r"^\d{2,3}-")


def ordinal(n: int) -> str:
    """1→一 … 10→十 … 12→十二 … 20→二十；超出 1..99 直接 str(n)。"""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return str(n)
    if n < 1 or n > 99:
        return str(n)
    if n <= 10:
        return CN_NUMS[n - 1]
    tens, ones = divmod(n, 10)
    head = "" if tens == 1 else _CN_DIGITS[tens]
    return head + "十" + (_CN_DIGITS[ones] if ones else "")


def plan_activities(data: dict) -> list[dict]:
    """按 indicators 拆活动。

    返回 [{seq, dirname, indicator_name, target, budget, activity_budget}]；
    count 缺省 1，count=N 时拆成 N 期，预算按 N 均摊。indicators 为空返回 []。
    """
    indicators = (data or {}).get("indicators") or []
    out: list[dict] = []
    seq = 0
    for ind in indicators:
        if not isinstance(ind, dict):
            continue
        name = str(ind.get("name") or "").strip()
        try:
            count = int(ind.get("count") or 1)
        except (TypeError, ValueError):
            count = 1
        if count < 1:
            count = 1
        budget = ind.get("budget")
        if budget is None or budget == "":
            budget = 0
        elif not isinstance(budget, (int, float)):
            try:
                budget = float(budget)
            except (TypeError, ValueError):
                budget = 0
        declared = ind.get("periods")
        by_period: dict[int, dict] = {}
        if isinstance(declared, list):
            for item in declared:
                if not isinstance(item, dict):
                    continue
                try:
                    no = int(item.get("period"))
                except (TypeError, ValueError):
                    continue
                by_period[no] = item

        for period in range(1, count + 1):
            seq += 1
            spec = by_period.get(period) or {}
            community = str(spec.get("community") or "").strip()
            tail = community or f"第{ordinal(period)}期"
            out.append({
                "seq": seq,
                "dirname": f"{seq:02d}-{name}-{tail}",
                "indicator_name": name,
                "target": ind.get("target"),
                "period": period,
                "community": community,
                "placeholder": bool(spec.get("placeholder")),
                "budget": budget,
                "activity_budget": budget if count == 1 else round(budget / count, 2),
            })
    return out


def activity_key(dirname: str) -> str:
    """活动目录的比对键：去掉序号前缀后的名字。"""
    return _SEQ_PREFIX_RE.sub("", str(dirname or "").strip())


def match_existing(planned_names: list[str],
                   existing: list[str]) -> tuple[list[str], list[str]]:
    """按去掉序号后的活动名精确匹配，返回 (待建, 已存在)。"""
    existing_keys = {activity_key(n) for n in existing}
    to_create, to_skip = [], []
    for name in planned_names:
        if activity_key(name) in existing_keys:
            to_skip.append(name)
        else:
            to_create.append(name)
    return to_create, to_skip


def pair_planned(planned: list[dict], existing: list[str],
                 ) -> tuple[list[dict], list[str], list[str]]:
    """按活动名（忽略序号）把计划与磁盘目录配对。"""
    by_key: dict[str, str] = {}
    for d in existing:
        by_key.setdefault(activity_key(d), d)
    planned_out: list[dict] = []
    missing: list[str] = []
    planned_keys: set[str] = set()
    for item in planned:
        item = dict(item)
        dirname = str(item.get("dirname") or "")
        key = activity_key(dirname)
        planned_keys.add(key)
        actual = by_key.get(key)
        item["existing"] = actual
        item["actual_dirname"] = actual
        if not actual:
            missing.append(dirname)
        planned_out.append(item)
    extra = [d for d in existing if activity_key(d) not in planned_keys]
    return planned_out, missing, extra
