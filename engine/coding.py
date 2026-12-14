#!/usr/bin/env python3
"""项目编号生成与解析。

编号格式（2026-12-07 用户确认）：
    CDYJR{立项年4}{立项月:03d}-C-{活动月:02d}{活动日:02d}{当日流水:03d}
例：CDYJR2026005-C-1208001
    = CDYJR + 2026（项目书签订年）+ 005（项目书签订月）+ -C- + 1208（活动月日）
      + 001（当天第几场活动）

活动类型号和活动年不再进编号：同一天的多场活动靠末尾 3 位流水区分，
跨年由活动月日 + 立项年共同定位（编号里的 2026 始终是立项年，不是活动年）。

历史格式仍可解析，但不参与新流水计算：
  - 2026-11-18 方案 B：CDYJR{立项年}{立项月:03d}-C-{类型1}{活动年个位1}{月2}{流水4}
    例：CDYJR2026008-C-16110001
  - 更早：CDYJR{立项年}{立项月:03d}-C-{类型1}{月2}{流水4}
    例：CDYJR2026008-C-1110001（7 位尾巴，与新格式同长度，按新格式解释）

旧数据里存在小写 -c- 且位数错位的编号，parse_code 只做大小写容错，
不猜测错位字段；写出的编号一律大写。
"""
from __future__ import annotations

import re
from datetime import date

ORG_PREFIX = "CDYJR"

# 模板套 / 承接机构 → 编号前缀映射（默认 CDYJR，昱辰为 CDYC）
SUITE_PREFIX_MAP = {
    "益嘉仁": "CDYJR",
    "昱辰": "CDYC",
}
_PREFIX_RE = re.compile(r"^[A-Z]{2,10}$")

# 新格式：前缀 + 4 位立项年 + 3 位立项月 + -C- + 2 位活动月 + 2 位活动日 + 3 位流水
_CODE_RE = re.compile(
    r"^(?P<prefix>[A-Z]{2,10})(?P<year>\d{4})(?P<establish_month>\d{3})"
    r"-[cC]-(?P<act_month>\d{2})(?P<act_day>\d{2})(?P<serial>\d{3})$"
)

# 历史格式（2026-11-18 方案 B）：8 位尾巴 = 类型1 + 活动年个位1 + 月2 + 流水4
_LEGACY_CODE_RE = re.compile(
    r"^(?P<prefix>[A-Z]{2,10})(?P<year>\d{4})(?P<establish_month>\d{3})"
    r"-[cC]-(?P<act_type>\d)(?P<act_year>\d)(?P<act_month>\d{2})(?P<serial>\d{4})$"
)


def normalize_prefix(prefix: str | None) -> str:
    """规范化机构编号前缀：空值回落 ORG_PREFIX，非法格式抛 ValueError。"""
    raw = str(prefix or "").strip().upper()
    if not raw:
        return ORG_PREFIX
    if not _PREFIX_RE.match(raw):
        raise ValueError(f"编号前缀格式不符（需 2~10 位大写字母）：{prefix!r}")
    return raw


def prefix_for_project(project_data: dict | None = None,
                       suite: str | None = None) -> str:
    """按项目配置 / 模板套 / 承接机构推导编号前缀。

    优先级：project.code_rules.prefix > suite 显式映射 > parties.executer.name > ORG_PREFIX。
    """
    proj_dict = project_data if isinstance(project_data, dict) else {}
    proj = proj_dict.get("project") if isinstance(proj_dict.get("project"), dict) else {}
    code_rules = proj.get("code_rules") if isinstance(proj.get("code_rules"), dict) else {}
    explicit = str(code_rules.get("prefix") or "").strip().upper()
    if explicit and _PREFIX_RE.match(explicit):
        return explicit

    suite_name = str(suite or "").strip()
    if suite_name in SUITE_PREFIX_MAP:
        return SUITE_PREFIX_MAP[suite_name]

    parties = proj_dict.get("parties") if isinstance(proj_dict.get("parties"), dict) else {}
    executer = parties.get("executer") if isinstance(parties.get("executer"), dict) else {}
    exec_name = str(executer.get("name") or "")
    if "昱辰" in exec_name:
        return "CDYC"
    if "益嘉仁" in exec_name:
        return "CDYJR"
    return ORG_PREFIX

# 活动时间里的日期：2026-12-08 / 2026/12/08 / 2026年12月8日
_DATE_RE = re.compile(
    r"(?P<year>\d{4})\s*[-/.年]\s*(?P<month>\d{1,2})\s*[-/.月]\s*(?P<day>\d{1,2})\s*日?"
)
_SHORT_DATE_RE = re.compile(r"(?<!\d)(?P<month>\d{1,2})\s*月\s*(?P<day>\d{1,2})\s*日")


def _check_int(name: str, value, low: int, high: int) -> int:
    """字段校验：必须是整数且落在 [low, high]，否则 ValueError。"""
    if isinstance(value, bool):
        raise ValueError(f"{name} 必须是整数：{value!r}")
    try:
        num = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} 必须是整数：{value!r}")
    if num < low or num > high:
        raise ValueError(f"{name} 超出范围 {low}..{high}：{num}")
    return num


def activity_date(text) -> tuple[int, int] | None:
    """从活动时间文本里取 (月, 日)；取不到或日期非法返回 None。

    支持 「2026-12-08 10:00-12:30」「2026-12-08 下午」「2026年12月8日」
    「2026/12/08」以及只有「12月8日」的写法。
    """
    raw = str(text if text is not None else "").strip()
    if not raw:
        return None
    m = _DATE_RE.search(raw) or _SHORT_DATE_RE.search(raw)
    if not m:
        return None
    month, day = int(m.group("month")), int(m.group("day"))
    try:
        date(2000, month, day)      # 用闰年校验，2 月 29 日合法
    except ValueError:
        return None
    return month, day


def make_code(*, year: int, establish_month: int,
              act_month: int, act_day: int, serial: int,
              prefix: str = ORG_PREFIX) -> str:
    """生成完整编号，任一参数越界或活动日期不存在抛 ValueError。

    year 2000..2100（立项年）、establish_month 1..12、act_month 1..12、
    act_day 1..31（且必须是真实日期）、serial 1..999。
    """
    org_prefix = normalize_prefix(prefix)
    year = _check_int("year", year, 2000, 2100)
    establish_month = _check_int("establish_month", establish_month, 1, 12)
    act_month = _check_int("act_month", act_month, 1, 12)
    act_day = _check_int("act_day", act_day, 1, 31)
    serial = _check_int("serial", serial, 1, 999)
    # 用闰年校验月日：编号里只有月日，活动年可能是非闰年，2 月 29 日照样放行
    try:
        date(2000, act_month, act_day)
    except ValueError:
        raise ValueError(f"活动日期不存在：{act_month:02d} 月 {act_day:02d} 日")
    return (f"{org_prefix}{year}{establish_month:03d}-C-"
            f"{act_month:02d}{act_day:02d}{serial:03d}")


def parse_code(code: str) -> dict:
    """解析编号，返回各字段（prefix 为字符串）。

    新格式返回 year/establish_month/act_month/act_day/serial；
    历史 8 位尾巴返回 act_type/act_year 且 act_day 为 None（信息本来就丢了）。
    7 位尾巴按新格式解释（与更早的 7 位历史编号同形，无法区分）。
    格式不符抛 ValueError。
    """
    raw = str(code if code is not None else "").strip()
    m = _CODE_RE.match(raw)
    if m:
        return {
            "prefix": m.group("prefix"),
            "year": int(m.group("year")),
            "establish_month": int(m.group("establish_month")),
            "act_month": int(m.group("act_month")),
            "act_day": int(m.group("act_day")),
            "serial": int(m.group("serial")),
        }
    m = _LEGACY_CODE_RE.match(raw)
    if not m:
        raise ValueError(f"编号格式不符：{raw!r}")
    return {
        "prefix": m.group("prefix"),
        "year": int(m.group("year")),
        "establish_month": int(m.group("establish_month")),
        "act_type": int(m.group("act_type")),
        "act_year": int(m.group("act_year")),
        "act_month": int(m.group("act_month")),
        "act_day": None,          # 历史格式没有活动日，无从还原
        "serial": int(m.group("serial")),
    }


def next_serial(existing_codes: list[str], *, year: int, establish_month: int,
                act_month: int, act_day: int) -> int:
    """同立项年 + 同签约月 + 同活动月日 下，现有最大流水号 + 1；没有则 1。

    历史 8 位尾巴编号没有活动日，无法判断属于哪一天，直接跳过；
    无法解析的编号同样跳过（旧数据 / 人工命名不应阻断生成）。
    """
    year = _check_int("year", year, 2000, 2100)
    establish_month = _check_int("establish_month", establish_month, 1, 12)
    act_month = _check_int("act_month", act_month, 1, 12)
    act_day = _check_int("act_day", act_day, 1, 31)
    max_serial = 0
    for code in existing_codes or []:
        try:
            parsed = parse_code(code)
        except ValueError:
            continue
        if parsed.get("act_day") is None:
            continue
        if (parsed["year"] != year
                or parsed["establish_month"] != establish_month
                or parsed["act_month"] != act_month
                or parsed["act_day"] != act_day):
            continue
        max_serial = max(max_serial, parsed["serial"])
    return max_serial + 1


def bump_serial(code: str) -> str:
    """把编号末尾 3 位流水号 +1，用于同批去重；尾巴不是数字就原样返回。"""
    head, tail = str(code)[:-3], str(code)[-3:]
    if tail.isdigit():
        return f"{head}{int(tail) + 1:03d}"
    return str(code)
