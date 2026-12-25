#!/usr/bin/env python3
"""活动数据装载层：把项目 yaml + activity.yaml + 用户输入合成填充数据。

产出的 dict 的 key 就是模板里的占位符名字（不带花括号），可直接交给
engine.fill.render_* 使用。缺的字段留 None，不抛错——让 fill 的 missing
列表告诉用户还缺什么，而不是在建数据阶段就中断。
"""
from __future__ import annotations

import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import calc as _calc
from . import projects
from . import checks as checks_mod
from .ingest import read_activity_yaml

# 中国标准时间（UTC+8），服务器时区不可靠时也能拿到当天日期
CST = timezone(timedelta(hours=8))

# 「年 月 日」写活动举办日、不写打印日的表单（对外归档件，日期即活动日期）
ACTIVITY_DATED_FORMS = frozenset({
    "服务对象满意度调查表",
    "满意度测评汇总表",
    "满意度调查表",
    "活动满意度调查表",
    "简报",
    "活动简报",
    "新闻稿模板",
    "活动决算表",
})

# 必须出现在返回结果里的 key；顺序即文档顺序
REQUIRED_KEYS = (
    "项目名称", "活动名称", "活动时间", "活动地点", "服务对象", "预计人数",
    "实际人数", "人手分配", "项目社工", "项目社工人数", "项目负责人", "执行社工团队", "项目编号", "年月日",
    "填表日期", "执行社工", "出纳", "经办人", "收款单位", "账号", "开户行",
    "费用归属部门", "领取人数", "测评人数", "总得分", "满意率", "平均分",
    "评定等级",
)

# 计划书里的多行表格：LLM 给的对象数组 → 模板里的 {{前缀_N}}。
# columns 是「元素子字段 → 占位符前缀」，rows 是模板固定行数（超出的截断）。
PLAN_ROW_SPECS = {
    "环节": {
        "columns": {"阶段": "环节阶段", "时间": "环节时间", "内容": "环节内容",
                    "物资": "环节物资", "人员": "环节人员", "备注": "环节备注"},
        "rows": 5,
    },
    "预计困难": {
        "columns": {"困难": "预计困难", "方案": "解决方案"},
        "rows": 2,
    },
    # 物资是计划书的必备内容（用户 2026-11-23 强调）。LLM 的 plan 任务已经
    # 输出物资列表，但原来没进 PLAN_ROW_SPECS，导致 {{物资名称_1}} 等
    # 28 个占位符全部填不上。小计由代码算（单价×数量），不让模型算。
    "物资": {
        "columns": {"类别": "物资类别", "名称": "物资名称", "规格": "物资规格",
                    "单价": "物资单价"},
        "rows": 5,
        "computed": {"小计": "物资小计"},
        "total": "合计金额",       # 模板里的 {{合计金额}} 就是物资合计
    },
}


# 模板里人数类占位符自带单位（如「人    数：{{实际人数}} 人」），
# 如果 activity.yaml 写到「14人」，两边一拼就成「14人 人」（真实 E2E 实测）。
# 这里把值里**冗余的人/人次单位**剥掉，让模板的统一单位生效。
_COUNT_KEYS = {"预计人数", "实际人数", "领取人数", "测评人数", "志愿者人数"}
_UNIT_TAIL = re.compile(r"\s*(?:人次|人|名)\s*$")


_ISO_DATE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})\s*(.*)$")


def _rmb_upper_or_blank(amount) -> str:
    """金额 → 人民币大写；空值或非法金额返回空串（模板里留白手填）。"""
    if amount in (None, ""):
        return ""
    try:
        return _calc.rmb_upper(amount)
    except (ValueError, ArithmeticError):
        return ""


def _cn_date(text) -> str | None:
    """2026-11-11 → 2026年11月11日；已带中文或格式不符则原样返回。"""
    raw = _text(text)
    if raw is None:
        return None
    m = _ISO_DATE.match(raw)
    if not m:
        return raw
    y, mo, d, rest = m.groups()
    out = f"{int(y)}年{int(mo)}月{int(d)}日"
    return f"{out}{rest.strip()}" if rest.strip() else out


def cn_date(text) -> str | None:
    """只读接口用的中文日期（如活动详情给前端预填「年月日」）。"""
    return _cn_date(text)


# 活动编号里的活动日期：{机构前缀}{立项年}{立项月:03d}-C-{活动月}{活动日}{流水}
# 例：CDXXA2026006-C-1209001 / CDXXB2026008-C-1209001 → 2026年12月9日
_CODE_DATE_RE = re.compile(
    r"^(?P<prefix>[A-Z]{2,10})(?P<year>\d{4})\d{3}-[cC]-(?P<month>\d{2})(?P<day>\d{2})\d{3}$"
)


def _code_date_cn(code) -> str | None:
    """从活动编号反推活动日期（activity.yaml 没写活动时间时的兜底）。

    编号是建活动时按活动日期生成的，比「当天」可靠：归档件上的日期应当是
    活动举办日。格式不匹配或月日非法返回 None，绝不猜。
    """
    raw = _text(code)
    if raw is None:
        return None
    match = _CODE_DATE_RE.match(raw.upper())      # 编号小写也要能认
    if not match:
        return None
    year, month, day = (int(match.group("year")), int(match.group("month")),
                        int(match.group("day")))
    try:
        datetime(year, month, day)      # 校验月日是否真实存在
    except ValueError:
        return None
    return f"{year}年{month}月{day}日"


# 活动时间文本里的日期部分（丢弃「14:00-16:30」这类时段）
_DATE_IN_TEXT_RE = re.compile(
    r"(?P<year>\d{4})\s*[-/.年]\s*(?P<month>\d{1,2})\s*[-/.月]\s*(?P<day>\d{1,2})"
)


def _cn_date_only(text) -> str | None:
    """活动时间 → 纯日期（2026-12-09 14:00 → 2026年12月9日）。"""
    raw = _text(text)
    if raw is None:
        return None
    match = _DATE_IN_TEXT_RE.search(raw)
    if not match:
        return None
    return (f"{int(match.group('year'))}年{int(match.group('month'))}月"
            f"{int(match.group('day'))}日")


_ADMIN_PREFIX = re.compile(r"^(?:四川省|\d{2}省)?(?:成都市)?(?:[\u4e00-\u9fa5]{2,4}区)?(?:[\u4e00-\u9fa5]{2,4}(?:街道|镇))?")


def _community_short(name: str | None) -> str | None:
    """社区全称 → 通知抬头用的简称。

    「某省某市某区某街道A社区居民委员会」→「A社区居民委员会」。
    去掉省/市/区/街道前缀，方便「XX社区居民委员会居民：」这种抬头。
    """
    text = _text(name)
    if text is None:
        return None
    short = _ADMIN_PREFIX.sub("", text)
    return short or text


def _count_text(value) -> str | None:
    """人数类字段：去掉尾部单位，只留数字/区间。

    只在**剥完仍有阿拉伯数字**时才剥：「14人」→「14」，
    但「十人」→ 保持「十人」（原来是「十」，把中文数字吃掉了）。
    「8-10人」这种区间保留「8-10」。
    """
    text = _text(value)
    if text is None:
        return None
    stripped = _UNIT_TAIL.sub("", text)
    if not stripped or not any(ch.isdigit() for ch in stripped):
        return text
    return stripped


def _text(value) -> str | None:
    """空值统一成 None，其余转字符串（编号这类字段 yaml 里可能写成数字）。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _today_text() -> str:
    """当天 CST 日期，格式 2026年11月18日。"""
    now = datetime.now(CST)
    return f"{now.year}年{now.month}月{now.day}日"


def _name_from_dir(dirname: str) -> str | None:
    """从活动目录名反推活动名称。

    「11-共治行动-第一期」→「共治行动（第一期）」
    「01-走访调研-第一期」→「走访调研（第一期）」
    """
    raw = re.sub(r"^\d+[-_]", "", str(dirname or "").strip())
    if not raw:
        return None
    match = re.match(r"^(.*?)[-_]第(.+期)$", raw)
    if match:
        return f"{match.group(1)}（第{match.group(2)}）"
    return raw


def _resolve_activity_dir(project_name: str, activity_dir: str) -> Path:
    """活动目录定位：支持绝对路径、目录名，也容忍「项目名/目录名」写法。"""
    raw = str(activity_dir if activity_dir is not None else "").strip()
    if not raw:
        raise ValueError("活动目录不能为空")

    path = Path(raw)
    if path.is_absolute():
        return path

    parts = list(path.parts)
    if len(parts) > 1 and parts[0] == project_name:
        parts = parts[1:]
    if not parts:
        raise ValueError(f"活动目录不能只写项目名：{raw}")
    return projects.activity_dir(project_name, str(Path(*parts)))


def _load_project(project_name: str) -> dict:
    """读项目 yaml；项目目录或 yaml 不存在时返回空 dict（字段留 None）。"""
    try:
        return projects.load_project(project_name)
    except FileNotFoundError:
        return {}


def _project_code(project_name: str) -> str | None:
    """项目 yaml 里已写回的 project.code（通常是空串）。"""
    try:
        return _text(projects.project_meta(project_name).get("code"))
    except (FileNotFoundError, ValueError):
        return None


def _as_int(value) -> int | None:
    """把「3」「3人」这类值转成整数；转不了返回 None。"""
    match = re.match(r"^\s*(\d+)", str(value if value is not None else ""))
    return int(match.group(1)) if match else None


def _count_names(text) -> int | None:
    """从「①社工A（…）；②社工B（…）；③社工C（…）」里数出人名个数。

    真正的执行团队常写在 activity.yaml 的「执行社工团队」里，
    比项目 staff 岗位数准（一项目多岗、单场活动只来部分人）。
    数不出来返回 None，让调用方退回下一级。
    """
    raw = _text(text)
    if not raw:
        return None
    # 圈码 ①②③… 是最可靠的段落标记
    circled = re.findall(r"[①-⑳]", raw)
    if circled:
        return len(circled)
    # 退而数「姓名（」的个数
    found = re.findall(r"([\u4e00-\u9fa5]{2,4})\s*[（(]", raw)
    return len(found) or None


def _staff_count(staff: dict) -> int:
    """数项目 yaml staff 段里有姓名的岗位数：leader / social_worker … 各算 1 人。

    兼容 staff 写成列表的形式；一个都数不出来时按 1 人兜底，避免填出「0名项目社工」。
    """
    if isinstance(staff, list):
        count = sum(1 for item in staff
                    if isinstance(item, dict) and _text(item.get("name")))
        return count or 1
    count = sum(1 for item in staff.values()
                if isinstance(item, dict) and _text(item.get("name")))
    return count or 1


def _staffing_text(staff: dict, data: dict) -> str:
    """推导 {{人手分配}}：「3名项目社工，2个社区网格、0个微网格」。

    社工人数优先取活动情况（extra / activity.yaml 的 社工人数），否则按项目
    yaml 的 staff 岗位数；网格数只有明确给了才拼上，没给就只写社工。
    """
    # 人数优先级：显式给的 > 执行社工团队里数出的姓名数 > 项目 staff 岗位数
    count = (_as_int(data.get("社工人数")) or _as_int(data.get("项目社工人数"))
             or _count_names(data.get("执行社工团队"))
             or _staff_count(staff))
    text = f"{count}名项目社工"
    grids = _as_int(data.get("社区网格数"))
    micro = _as_int(data.get("微网格数"))
    if grids is not None:
        text += f"，{grids}个社区网格"
    if micro is not None:
        text += f"、{micro}个微网格"
    return text


_SPEC_QTY = re.compile(r"^\s*(\d+(?:\.\d+)?)")


def _material_qty(spec) -> float | None:
    """从「5米」「4个」「2箱」这种规格里取开头的数量。取不到返回 None。"""
    m = _SPEC_QTY.match(str(spec or ""))
    return float(m.group(1)) if m else None


def _material_subtotal(item: dict) -> str:
    """物资小计 = 单价 × 规格开头的数量。任一项缺就不填，避免瞎算。"""
    price = _material_qty(item.get("单价"))
    qty = _material_qty(item.get("规格"))
    if price is None or qty is None:
        return ""
    value = price * qty
    return f"{value:.2f}".rstrip("0").rstrip(".") if value != int(value) else str(int(value))


def _material_total(rows, limit: int) -> str:
    """物资合计：把每行小计加起来；一条都算不出就返回空串。"""
    total = 0.0
    got = False
    for item in list(rows)[:limit]:
        if not isinstance(item, dict):
            continue
        sub = _material_subtotal(item)
        if sub:
            total += float(sub)
            got = True
    if not got:
        return ""
    return f"{total:.2f}".rstrip("0").rstrip(".") if total != int(total) else str(int(total))


# 环节 → 安排 别名映射（兼容「安排阶段/时间/内容/物资/人员/备注_N」类模板）
_STAGE_ALIAS_COLS = {
    "阶段": "安排阶段",
    "时间": "安排时间",
    "内容": "安排内容",
    "物资": "安排物资",
    "人员": "安排人员",
    "备注": "安排备注",
}


def expand_plan_rows(data: dict, plan: dict,
                     notes: list[str] | None = None,
                     template: str | None = None) -> None:
    """把 plan 的 环节 / 预计困难 / 物资 展开成 环节内容_1… 这类带序号的值。

    就地写入 data：模板每行都占位，所以行数固定——条目不足补空串（避免文档里
    留下 {{环节内容_4}} 这类原始占位符），超出模板行数的截断并把说明追加到 notes。
    扩展行数上限从 suite.yaml 的 `extended_plan_rows` 动态读取。
    """
    from .suites import extended_plan_rows_for

    tpl_stem = Path(template).stem.strip() if template else ""
    ext_limits = extended_plan_rows_for(tpl_stem)

    for key, spec in PLAN_ROW_SPECS.items():
        rows = plan.get(key)
        if not isinstance(rows, (list, tuple)):
            continue
        limit = ext_limits.get(key, spec["rows"])
        if len(rows) > limit:
            note = (f"{key}共 {len(rows)} 条，模板只有 {limit} 行，"
                    f"已截断后 {len(rows) - limit} 条")
            if notes is not None:
                notes.append(note)
            else:
                print(f"警告：{note}", file=sys.stderr)

        for seq in range(1, limit + 1):
            item = rows[seq - 1] if seq <= len(rows) else {}
            if not isinstance(item, dict):
                item = {}
            for src, prefix in spec["columns"].items():
                val = _text(item.get(src)) or ""
                data[f"{prefix}_{seq}"] = val
                if key == "环节" and src in _STAGE_ALIAS_COLS:
                    alias_key = f"{_STAGE_ALIAS_COLS[src]}_{seq}"
                    data.setdefault(alias_key, val)
            # 派生列（物资小计 = 单价 × 规格里的数量）由代码算，不让模型算。
            for out_prefix in spec.get("computed", {}).values():
                data[f"{out_prefix}_{seq}"] = _material_subtotal(item)
        total = spec.get("total")
        if total:
            data[total] = _material_total(rows, limit)


_BACKFILL_LABELS = {
    "活动地点": ("活动地点", "地点", "地　点"),
    "服务对象": ("服务对象", "对象", "对　象", "参与对象"),
    "预计人数": ("预计参与人数", "预计人数", "参与人数"),
    "实际人数": ("实际人数", "人数"),
    "活动背景内容": ("活动背景",),
    "活动目的内容": ("活动目的", "目的"),
    "活动目标内容": ("活动目标", "目标"),
}


def backfill_from_materials(act_dir: Path) -> dict:
    """从已生成/已归档的计划书、总结报告里回读字段，补 activity.yaml 的空白。

    activity.yaml 通常只有 code/时间/社工 几个键，地点、对象、人数、背景、
    目的这些要么在 01-计划书 里（最早成稿），要么在 06-总结报告 里（实际发生）。
    原来 build_data 只读 yaml，于是十几万的计划书生成出来这些格子全空
    （2026-11-24 审计实测：活动13 生成件「活动地点：」后面什么都没有）。

    只补 yaml 里没有的，不覆盖人工填过的值。读不到就返回空 dict。
    """
    act_dir = Path(act_dir)
    if not act_dir.is_dir():
        return {}
    out: dict[str, object] = {}
    # 计划书优先（计划数据），总结报告补实际人数
    sources = [
        (".docx", ("活动计划",), ("活动地点", "服务对象", "预计人数", "活动背景内容", "活动目的内容", "活动目标内容")),
        (".docx", ("总结报告",), ("实际人数",)),
    ]
    for _ext, item_names, keys in sources:
        path = None
        for name in item_names:
            path = checks_mod.find_first_file(act_dir, name)
            if path is not None:
                break
        if path is None:
            continue
        try:
            from . import markdown as _markdown
            md = _markdown.docx_to_md(path)
        except Exception:
            continue
        for key in keys:
            if key in out:
                continue
            for label in _BACKFILL_LABELS.get(key, (key,)):
                # 真实模板常用散空格对齐标签（「人　　数：」「对　　象：」），
                # 所以把标签字符之间也允许空白
                pattern = r"\s*".join(re.escape(ch) for ch in label)
                m = re.search(rf"{pattern}\s*[：:]\s*([^\n|]{{1,80}})", md)
                if m:
                    value = m.group(1).strip()
                    if value and "{{" not in value:
                        out[key] = value
                    break
    return out


_CODE_RANGE_RE = re.compile(r"^\s*(\d+)\s*(?:[-~～]\s*(\d+))?\s*$")
_DIR_SEQ_RE = re.compile(r"^(\d+)")


def _indicator_budget(project: dict, act_dir_name: str,
                      act_name: str) -> tuple[str | None, str | None]:
    """从 project.yaml 的 indicators 匹配当前活动对应的项目书预算。

    返回 (单期预算上限字符串, 供 LLM 参考的中文预算说明)。
    匹配优先级：1) 活动目录序号落在 indicator.code 区间内；2) indicator.name 是活动名/目录名子串。
    """
    indicators = project.get("indicators")
    if not isinstance(indicators, list) or not indicators:
        return None, None

    seq_match = _DIR_SEQ_RE.match(act_dir_name or "")
    act_seq = int(seq_match.group(1)) if seq_match else None

    matched = None
    # 1. 按活动目录序号匹配 code 区间（如 05-实操技能培训 → code: "05-07"）
    if act_seq is not None:
        for ind in indicators:
            if not isinstance(ind, dict):
                continue
            code = str(ind.get("code") or "").strip()
            m = _CODE_RANGE_RE.match(code)
            if not m:
                continue
            lo = int(m.group(1))
            hi = int(m.group(2)) if m.group(2) else lo
            if lo <= act_seq <= hi:
                matched = ind
                break

    # 2. 按指标名子串匹配
    if matched is None:
        haystack = f"{act_dir_name} {act_name}"
        for ind in indicators:
            if not isinstance(ind, dict):
                continue
            iname = _text(ind.get("name"))
            if iname and iname in haystack:
                matched = ind
                break

    if matched is None:
        return None, None

    raw_budget = matched.get("budget")
    try:
        total_budget = float(raw_budget) if raw_budget is not None else 0.0
    except (TypeError, ValueError):
        total_budget = 0.0
    if total_budget <= 0:
        return None, None

    count = _as_int(matched.get("count"))
    if not count:
        target_str = str(matched.get("target") or "")
        tm = re.search(r"(\d+)\s*[期场次]", target_str)
        count = int(tm.group(1)) if tm else 1
    count = max(count, 1)

    per_session = round(total_budget / count)
    total_disp = int(total_budget) if total_budget.is_integer() else total_budget
    iname = _text(matched.get("name")) or "对应指标"
    ref = f"项目书指标「{iname}」总预算 {total_disp} 元（{count}期），单期约 {per_session} 元"
    return str(per_session), ref


def build_data(project_name: str, activity_dir: str,
               extra: dict | None = None, notes: list[str] | None = None,
               user: dict | None = None, template: str | None = None,
               *, for_llm: bool = False) -> dict:
    """合成填充数据，返回的 key 即占位符名字（不带 {{}}）。

    来源优先级：extra > activity.yaml > 项目 yaml > 目录名推断 > None。
    extra 里的「环节」「预计困难」按 PLAN_ROW_SPECS 展开；截断说明追加到 notes。
    user 传入时，用其 real_name 填「归档人」；脚本调用没有 user 就留空。
    template 传模板名（如「服务对象满意度调查表」）时，该类表单的「年月日」
    取活动举办日期而不是当天 —— 归档件上的日期是活动日期，不是打印日。
    """
    project = _load_project(project_name)
    act_dir = _resolve_activity_dir(project_name, activity_dir)
    # 从 01-计划书 / 06-总结报告 回读 yaml 里没有的字段
    _backfill = backfill_from_materials(act_dir)
    activity = read_activity_yaml(act_dir) if act_dir.is_dir() else {}

    proj = project.get("project") if isinstance(project.get("project"), dict) else {}
    parties = project.get("parties") if isinstance(project.get("parties"), dict) else {}
    staff = project.get("staff") if isinstance(project.get("staff"), dict) else {}
    executer = parties.get("executer") if isinstance(parties.get("executer"), dict) else {}
    leader = staff.get("leader") if isinstance(staff.get("leader"), dict) else {}
    funder = parties.get("funder") if isinstance(parties.get("funder"), dict) else {}
    # 活动通知等对外文书要写社区名与联系电话：funder 是社区全称，
    # 电话优先取活动里的「联系电话」，其次执行社工（staff.social_worker.phone），最后负责人。
    community = _text(funder.get("name"))
    phone = (_text(activity.get("联系电话"))
             or _text(activity.get("phone"))
             or _text((staff.get("social_worker") or {}).get("phone"))
             or _text(leader.get("phone")))

    today = _today_text()

    # 活动日期三个来源，按可靠性排序：
    # 1) activity.yaml 的 活动时间 / time / date
    # 2) 01-计划书 / 06-总结报告 回读出来的活动时间
    # 3) 活动编号里的月日（CDXXA2026006-C-1209001 → 2026年12月9日）
    # 都没有就留 None，让模板空着，不拿「当天」冒充活动日期。
    act_time_raw = (_text(activity.get("活动时间")) or _text(activity.get("time"))
                    or _text(activity.get("date"))
                    or _text(_backfill.get("活动时间")))
    act_code = _text(activity.get("code")) or _text(activity.get("项目编号"))
    activity_date_cn = _cn_date_only(act_time_raw) or _code_date_cn(act_code)

    # 满意度调查表/测评汇总表的日期栏是活动举办日（对外归档件），其余模板用当天
    form_date = today
    tpl_norm = re.sub(r"^\d+[-_.\s]*", "", Path(template).stem.strip()) if template else ""
    if tpl_norm in ACTIVITY_DATED_FORMS:
        form_date = activity_date_cn or _cn_date(act_time_raw) or today

    # 项目书指标预算参考：匹配当前活动在 project.yaml indicators 里的单期预算
    act_name_val = (_text(activity.get("活动名称")) or _text(activity.get("name"))
                    or _name_from_dir(act_dir.name))
    budget_limit = (_text(activity.get("预算上限")) or _text(activity.get("活动预算"))
                    or _text(activity.get("预算")))
    budget_ref = None
    ind_limit, ind_ref = _indicator_budget(project, act_dir.name, act_name_val or "")
    if not budget_limit and ind_limit:
        budget_limit = ind_limit
    if ind_ref:
        budget_ref = ind_ref
    data = {
        # 项目 yaml
        "项目名称": _text(proj.get("name")) or project_name,
        # 执行社工与项目负责人是两个角色：leader 是负责人，不是执行社工。
        # 执行社工优先取 activity.yaml（每场活动可能不同），没配才退回 leader 以外的社工，
        # 最后才用 leader 兜底（单人社工站的常见情形）。
        "项目社工": (_text(activity.get("执行社工"))
                     or _text((staff.get("social_worker") or {}).get("name"))
                     or _text(leader.get("name"))),
        "项目负责人": (_text(activity.get("项目负责人"))
                       or _text(leader.get("name"))),
        "账号": _text(executer.get("account")),
        "开户行": _text(executer.get("bank")),
        "收款单位": _text(executer.get("name")),
        "承办机构": _text(executer.get("name")),
        # 对外文书（活动通知）用：社区名去掉行政区前缀，只留「XX社区居民委员会」
        "社区名称": _community_short(community),
        "社区全称": community,
        "联系电话": phone,
        # activity.yaml
        # 活动编号与项目编号在 yaml 里是同一个 code 字段（{机构前缀}{立项年}{立项月:03d}-C-{活动月}{活动日}{当天流水}）。
        # 签到表等对外文书抬头写「档案编号/活动编号」，这里给个别名，语义更准。
        "项目编号": (_text(activity.get("code")) or _text(activity.get("项目编号"))
                     or _project_code(project_name)),
        "活动编号": None,  # 往下统一填成项目编号
        "活动名称": act_name_val,
        "活动时间": (activity_date_cn or act_time_raw) if (template and not for_llm) else act_time_raw,
        # 对外文书统一用中文日期：activity.yaml → 计划书回读 → 活动编号兜底。
        # 简报机构行、监督记录日期栏都取这个字段，所以必须稳定，不能是 None。
        "活动时间_cn": activity_date_cn,
        "活动简介": _text(activity.get("活动简介")) or _text(activity.get("简介")),
        "活动地点": (_text(activity.get("活动地点")) or _text(activity.get("place"))
                     or _text(_backfill.get("活动地点"))),
        "服务对象": (_text(activity.get("服务对象"))
                     or _text(_backfill.get("服务对象"))),
        "预计人数": _count_text(activity.get("预计人数")
                              or _backfill.get("预计人数")),
        "实际人数": _count_text(activity.get("实际人数")
                              or _backfill.get("实际人数")),
        "执行社工": _text(activity.get("执行社工")),
        "执行社工团队": _text(activity.get("执行社工团队")),
        "出纳": _text(activity.get("出纳")),
        "经办人": _text(activity.get("经办人")),
        # 对公付款申请单：付款原因默认取「活动名称 + 活动费用」，金额/大写按 activity.yaml 的 付款金额 推导
        "付款原因": (_text(activity.get("付款原因"))
                     or (f"{act_name_val}活动费用" if act_name_val else "")),
        "金额": _text(activity.get("付款金额")) or _text(activity.get("金额")),
        "人民币大写": _rmb_upper_or_blank(activity.get("付款金额") or activity.get("金额")),
        "费用归属部门": _text(activity.get("费用归属部门")),
        "领取人数": _count_text(activity.get("领取人数")),
        "测评人数": _count_text(activity.get("测评人数")),
        "总得分": _text(activity.get("总得分")),
        "满意率": _text(activity.get("满意率")),
        "平均分": _text(activity.get("平均分")),
        "评定等级": _text(activity.get("评定等级")),
        # 日期：默认当天；满意度类表单取活动日期（见上面 form_date）
        "年月日": form_date,
        "填表日期": today,
        # 归档人：调用方传了登录用户就取真实姓名，脚本调用没有就留空
        "归档人": _text((user or {}).get("real_name")),
    }
    if budget_limit:
        data["预算上限"] = budget_limit
    if budget_ref:
        data["项目书活动预算参考"] = budget_ref

    # 契约兜底：即使上面漏写，也保证 REQUIRED_KEYS 里的 key 都存在
    for key in REQUIRED_KEYS:
        data.setdefault(key, None)

    if extra:
        for key, value in extra.items():
            # 人数类字段走同一规整（LLM 可能输出「25人」，模板自带单位会重复）
            data[key] = _count_text(value) if key in _COUNT_KEYS else value
            if key in PLAN_ROW_SPECS:
                # 结构化多行由 expand_plan_rows 展开成 环节内容_1…，不走通用列表展开
                continue
            # 列表值展开成「字段_1」「字段_2」……，供多行表格占位符按行取值；
            # 原列表 key 保留，兼容无序号占位符。显式传入的 X_1 不被覆盖。
            if isinstance(value, (list, tuple)):
                for seq, item in enumerate(value, start=1):
                    data.setdefault(f"{key}_{seq}", item)
        expand_plan_rows(data, extra, notes, template=template)
        # 满意度/简报类表单：若调用方在 extra 中传了活动时间但未显式覆盖年月日，同步更新年月日为纯活动日期
        if tpl_norm in ACTIVITY_DATED_FORMS and "年月日" not in extra:
            extra_time = extra.get("活动时间") or extra.get("活动时间_cn")
            extra_date = _cn_date_only(extra_time)
            if extra_date:
                data["年月日"] = extra_date

    # 渲染模板时（非给 LLM 写正文用的 facts），表头/基本信息栏的 {{活动时间}} / {{活动时间_cn}}
    # 统一只留纯活动日期、去掉具体钟点；正文（环节时间_N / 安排时间_N / LLM 正文）不受影响。
    if template and not for_llm:
        pure_date = _cn_date_only(data.get("活动时间")) or activity_date_cn
        if pure_date:
            data["活动时间"] = pure_date
        pure_cn = _cn_date_only(data.get("活动时间_cn")) or activity_date_cn
        if pure_cn:
            data["活动时间_cn"] = pure_cn

    # 回填计划书回读的背景/目的/目标（仅在 extra 与 yaml 均未提供时兜底）
    for _bk in ("活动背景内容", "活动目的内容", "活动目标内容"):
        if not data.get(_bk) and _backfill.get(_bk):
            data[_bk] = _backfill[_bk]

    # 人手分配与项目社工人数都要用到 extra / activity.yaml 里的社工人数，所以放在合并之后推导；
    # extra 显式给了就尊重显式值
    data["人手分配"] = data.get("人手分配") or _staffing_text(staff, data)
    staff_cnt = (
        _as_int(data.get("社工人数"))
        or _as_int(data.get("项目社工人数"))
        or _count_names(data.get("执行社工团队"))
        or _staff_count(staff)
    )
    data["项目社工人数"] = str(staff_cnt)
    # 执行社工未显式填写时回落到项目社工，避免机构B模板 {{执行社工}} 留空
    data["执行社工"] = data.get("执行社工") or data.get("项目社工")
    # 活动编号默认等同项目编号，但尊重调用方在 extra 里显式传入的「活动编号」
    if not data.get("活动编号"):
        data["活动编号"] = data.get("项目编号")

    # 活动简介是可选的：有内容才补「，」前缀，避免生成「…进行X活动，。现进行…」
    # 简介自带句末标点时（LLM 生成的都是一整句），要先去掉再接「，」，
    # 否则模板里「{{活动简介_suffix}}。现进行活动通知」会渲染成「……。 。现进行」
    # （2026-11-24 活动通知接 LLM 后实测踩到）。
    if not data.get("活动简介"):
        data["活动简介_suffix"] = ""
    else:
        body = re.sub(r"[。．.；;，,！!？?、\s]+$", "", str(data["活动简介"]))
        data["活动简介_suffix"] = "，" + body if body else ""

    # 第二套模板（机构C自主实施）纯代码别名与派生字段
    data.setdefault("预计参与人数", data.get("预计人数"))
    data.setdefault("签到人数", data.get("实际人数") or data.get("预计人数"))
    data.setdefault("目标人群", data.get("服务对象"))
    data.setdefault("负责人电话", data.get("联系电话"))
    data.setdefault("计划目标", data.get("活动目标内容"))
    if not data.get("监督开展情况"):
        target_grp = data.get("服务对象") or "社区居民"
        actual_cnt = data.get("实际人数") or data.get("预计人数") or ""
        cnt_part = f"参与人数{actual_cnt}人，" if actual_cnt else ""
        data["监督开展情况"] = (
            f"1.本期活动服务对象为{target_grp}，{cnt_part}居民参与积极，现场秩序良好。\n"
            "2.活动按计划顺利开展，物资发放与签到记录规范。"
        )
    for idx in range(1, 16):
        if f"物资小计_{idx}" in data and f"金额_{idx}" not in data:
            data[f"金额_{idx}"] = data[f"物资小计_{idx}"]

    # 注入一线现场速记（飞书现场采集 / Web 记录），供 LLM 写作作为高优先级一手事实
    if act_dir is not None and not data.get("现场速记"):
        from . import field_notes as _field_notes
        fn_text = _field_notes.format_field_notes_for_prompt(act_dir)
        if fn_text:
            data["现场速记"] = fn_text

    return data
