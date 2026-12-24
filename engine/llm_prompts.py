#!/usr/bin/env python3
"""LLM Prompt 模板组装、文风配置解析与规则自检。"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

import yaml

from . import projects

REPO_ROOT = Path(__file__).resolve().parent.parent
# 文风样例目录：yaml 里的 examples 路径都相对这里
STYLE_DIR = Path(__file__).resolve().parent / "llm_styles"

STYLE_CONFIG_FALLBACK = Path("/srv/social-work/config/llm_style.yaml")

# 文风配置缺项时的兜底，避免 yaml 少写一个字段就崩
_DEFAULT_STYLE = "务实"

# 任务注册表。schema 即要求模型输出的 JSON 骨架，字段顺序就是段落顺序。
# lists 描述结构化字段：item 是每条必填的子字段，min 是条数下限（上限由模板行数决定，
# 在 engine/activity.py 展开时截断，不在 normalize 阶段拒绝）。
TASKS: dict[str, dict] = {
    "brief": {
        "doc": "社区活动简报",
        # 字段名必须与「简报.docx」的占位符一致，否则生成内容填不进模板
        "fields": ("简报导语", "诉求描述", "达到目标"),
        # 简报是给社区归档看的，只讲清事情：三小段合起来 260~460 字。
        # 任务级 chars 口径会盖掉文风的 min_words / max_words（见 task_check），
        # 这样同一套文风去写计划书、总结报告时不会被简报的长度区间卡住。
        "min_chars": 240,
        "max_chars": 700,
        "schema": {
            "简报导语": "背景+目的合并，80~150 字：一句话说清谁有诉求、要解决什么，"
                        "再写「本次活动旨在以「XX主题」为主题，通过……，达成……」；"
                        "不复述活动名称、时间、地点、人数",
            "诉求描述": "过程段，130~220 字：只写实际发生的 2~4 个动作，一个动作一句话，"
                        "用「活动伊始……随后……接着……最后……」轻连接；"
                        "不写心理活动、不写对话、不写政策背景",
            "达到目标": "成效段，60~120 字：以「通过此次活动开展……」开头，"
                        "说清从什么变成什么，只讲能对照的结果",
        },
        "rules": (
            "只用上面给的事实，不编造人名、数字、政策文号",
            "不写「深入贯彻落实」这类开头（党建风除外，党建风按 extra 里的要求）",
            "第一句直接说事：不写党代会精神、政策文件、领导讲话这类背景铺陈",
            "不复述模板上已印好的活动名称、时间、地点、参与人数",
            "不写「下一步，……」展望段（党建风、计划书除外）",
            "正文合计 260~460 字（Word 口径，含标点）；宁可少写，不可凑字",
        ),
    },
    "plan": {
        "doc": "社区活动计划书",
        "intro": "需要生成 6 段文字与 3 个列表（环节 / 预计困难 / 物资），"
                 "严格按下面骨架。只输出 JSON，不要任何解释：",
        "fields": ("活动背景内容", "活动目的内容", "活动目标内容", "目标人群",
                   "宣传方式", "筛选方式", "环节", "预计困难", "物资",
                   # 下面三个原本只从 activity.yaml 取，没填就留空 —— 计划书
                   # 因此到处是空行。用户 2026-11-23 要求：只要符合活动实际需求，
                   # 没指定的也先按合理值生成，用户再改或删。
                   "活动地点", "服务对象", "预计人数", "志愿者人数"),
        "schema": {
            "活动背景内容": "分三层意思写：问题现状 + 需求来源 + 回应思路，"
                            "150~250 字，不要小标题，段内不分行",
            "活动目的内容": "一句话目的，以「依据……开展……，达成……」这类句式，30~60 字",
            "活动目标内容": "3~5 条可核对的结果，写成「1. ……；2. ……；3. ……」，"
                            "分号连接，一条一句，不换行",
            "目标人群": "从服务对象与招募要求推导出具体人群，20~50 字",
            "活动地点": "合理的活动场地，10~25 字，如「社区党群服务中心一楼活动室」；"
                        "按活动类型给最常见也最稳妥的场地",
            "服务对象": "活动面向的人群，15~30 字，与目标人群一致但更口语，"
                        "如「辖区 55 岁以上老年居民、菜市经营户」",
            "预计人数": "合理的参与人数，只写数字，不带单位；按活动类型给常见规模"
                        "（社区小型活动 15~30 人）",
            "志愿者人数": "合理的志愿者人数，只写数字；按活动规模给 3~8 人量级",
            "宣传方式": "从通知渠道推导，列 2~4 种具体渠道，30~80 字",
            "筛选方式": "从对象范围推导招募与筛选口径，30~80 字",
            "环节": [
                {"阶段": "环节名，如 签到入场 / 开场致辞 / 分组行动 / 分享总结 / 合影离场",
                 "时间": "该环节的钟点或时长，如 9:00-9:15、约 20 分钟",
                 "内容": "该环节做什么，40~80 字",
                 "物资": "该环节所需物资，顿号分隔",
                 "人员": "该环节由谁负责，写岗位或姓名",
                 "备注": "补充说明（如「视天气调整」）；没有就留空"},
            ],
            "预计困难": [
                {"困难": "可能出现的困难，20~40 字",
                 "方案": "对应的可执行措施，30~60 字"},
            ],
            "物资": [
                {"类别": "只能是 广告宣传费 / 活动物资费 / 劳务费 / 培训物资费 之一",
                 "名称": "具体物品名称，如 横幅、KT板、矿泉水",
                 "规格": "数量 + 单位，如 5米、4个、2箱；开头的数字即数量",
                 "单价": "单个数量的价格（元），数字，不带单位"},
            ],
        },
        "lists": {
            # item 是「必须存在且非空」的子字段白名单；不在这里的会被丢弃。
            # 阶段/时间/备注是模板 {{环节阶段_N}} {{环节时间_N}} {{环节备注_N}} 要的，
            # 原来漏了 → 模型就算生成了也会被归一化丢掉（2026-11-23 实测）。
            "环节": {"item": ("阶段", "时间", "内容", "物资", "人员", "备注"),
                     "min": 3,
                     "optional": ("备注",)},
            "预计困难": {"item": ("困难", "方案"), "min": 2},
            # 预算为 0 的活动可以给空清单，所以下限是 0，条数由 rules 约束
            "物资": {"item": ("类别", "名称", "规格", "单价"), "min": 0},
        },
        "rules": (
            "只用上面给的事实，不编造人名、数字、政策文号；正文里不写物资单价与金额",
            "环节给 3~5 条，按活动从准备、执行到收尾的真实顺序排列；"
            "每条都要写：阶段（环节名，如签到入场/开场致辞/分组行动/分享总结）、"
            "时间（钟点或时长）、做什么、用什么物资、谁负责、备注（没有就留空）",
            "预计困难给 2~4 条，每条都要有能落地的解决措施，不写「加强沟通」这类空话",
            "活动目标 3~5 条，每条一个可核对的结果，不要写成口号",
            "背景段里的事由、诉求必须来自上面的事实，不能凭空造场景",
            "物资清单给 3~8 条，类别只能从「广告宣传费」「活动物资费」"
            "「劳务费」「培训物资费」里选；名称写具体物品，不写「活动物资」这类笼统说法",
            "物资的规格必须以数字开头并带单位（如 5米、4个、2箱），"
            "单价是单个数量的价格；先参照事实里的「预算上限」「项目书活动预算参考」"
            "或参考材料（项目书）中对应活动的预算金额，让单价×数量的合计与项目书该活动"
            "单期预算大致相当（上下浮动约 10% 以内，不大幅超出也不要过低）；"
            "若项目书与事实中均未给出预算（为空或为 0），按活动类型的常见市场价合理估算，不要留空"
            "（用户会自行删减，计划赶不上变化）",
            "上面「写作要求」里的「导语段 / 过程段 / 成效段」是简报的说法，"
            "在本文分别对应活动背景内容、环节、活动目标内容",
            "不出现「营造出……浓厚氛围」「打造……新格局」「双向奔赴」这类套话",
        ),
    },
    "summary": {
        "doc": "社区活动总结报告",
        "intro": "需要生成 19 个格子的文字，按「阶段 × 内容类型」排列。"
                 "严格按下面骨架，只输出 JSON，不要任何解释：",
        # 顺序即模板表 1 从上到下的行序
        "fields": (
            "策划目标", "策划问题", "策划行动",
            "准备目标", "准备问题", "准备行动",
            "执行目标", "执行内容", "执行表现", "执行挑战", "执行行动",
            "宣传目标", "宣传成效",
            "总结目标", "总结挑战", "总结行动",
            "工作员表现", "工作员反思",
            "跟进工作",
        ),
        "schema": {
            "策划目标": "活动策划阶段的具体目标：这次活动想解决什么、做到什么程度，40~80 字",
            "策划问题": "活动策划阶段所面临的问题：需求怎么摸清、方案怎么定、"
                        "资源与指标怎么对上，50~100 字",
            "策划行动": "活动策划阶段工作员的工作重点与专业行动：做了哪些调研、"
                        "协商、方案设计与报批，80~150 字",
            "准备目标": "活动准备阶段的具体目标：场地、人员、物资、通知要准备到什么状态，40~80 字",
            "准备问题": "活动准备阶段所面临的问题：通知到不到人、志愿者够不够、"
                        "物资与场地有什么变数，50~100 字",
            "准备行动": "活动准备阶段工作员的工作重点与专业行动：怎么通知招募、"
                        "怎么分工、怎么备物资与预案，80~150 字",
            "执行目标": "活动执行阶段的具体目标：现场要完成哪些动作、达到什么结果，40~80 字",
            "执行内容": "活动内容及合适度：先用一句话概括实际做了什么（不要逐环节复述），"
                        "再用一句话说明安排与对象需求、场地条件的匹配程度，60~120 字",
            "执行表现": "参加者表现：到场情况、参与动作、互动与配合程度，"
                        "有具体场景就写场景，60~120 字",
            "执行挑战": "活动执行阶段所面临的挑战与问题：现场出现的阻力、"
                        "突发状况与没做到位的地方，50~100 字",
            "执行行动": "活动执行阶段工作员的工作重点与专业行动：怎么分工、"
                        "怎么劝导协调、怎么处置突发，80~150 字",
            "宣传目标": "活动宣传的具体目标：想让哪些人知道、知道什么、"
                        "留下什么宣传材料，40~80 字",
            "宣传成效": "宣传成效：用了哪些渠道、覆盖了谁、形成了哪些可留存的材料，"
                        "60~120 字（这一段受文风影响）",
            "总结目标": "活动总结阶段的具体目标：资料、评估与归档要做到什么程度，40~80 字",
            "总结挑战": "活动总结阶段所面临的挑战与问题：资料收不齐、"
                        "成效难量化、遗留问题怎么交接，50~100 字",
            "总结行动": "活动总结阶段工作员的工作重点与专业行动：怎么整理资料、"
                        "怎么做评估、怎么形成结论与后续安排，80~150 字",
            "工作员表现": "工作员表现：按分工写每个人/每个岗位做了什么，"
                          "协作与临场处理如何，60~120 字",
            "工作员反思": "工作员反思：这次做得不够的地方、下次怎么改，"
                          "60~120 字（这一段受文风影响）",
            "跟进工作": "跟进工作或其他：活动后要持续做的事、责任人与节奏，60~120 字",
        },
        # 总结报告整体平实陈述，文风只作用于这两段
        "style_scope": ("工作员反思", "宣传成效"),
        "rules": (
            "只用上面给的事实，不编造人名、数字、政策文号；细节不确定时用概括说法",
            "19 个字段都要写，不能空，不能把两个阶段合并成一段",
            "每个字段严格按骨架标注的字数区间写，写完逐条自检：超上限必须删到上限内，"
            "低于下限补一个具体细节；宁可写短，不要超长",
            "按「策划—准备—执行—宣传—总结」的时间顺序写，前后事实要能对上",
            "目标写活动前定下的可核对结果，不要写成事后的口号或升华",
            "问题与挑战写具体表现和原因，行动写谁做了什么、结果如何，不写「加强沟通」这类空话",
            "除「工作员反思」「宣传成效」外，其余字段按事实陈述，不用文风句式",
            "不出现「营造出……浓厚氛围」「打造……新格局」「双向奔赴」这类套话",
        ),
    },
    # 监督记录要交街道办监委会审阅签字，比简报正式：只写一段完整叙述
    "supervision": {
        "doc": "监督记录表",
        "fields": ("活动内容",),
        "schema": {
            "活动内容": "一段 300~450 字的正式叙述：活动过程（按环节）、取得的收获、"
                        "发现的问题与整改方向。用于街道办监委会审阅签字。",
        },
        "rules": (
            "以「年月日，某社区联合某机构在何处开展某事」开头",
            "过程按环节顺序，用「首先/其次/再次/最后」串联",
            "必须写具体数字（人数、金额、数量）",
            "问题要写真实发现的问题，不写套话",
            "不编造未提供的事实",
        ),
    },
    # 活动通知：模板里只有一句正文段，其余（时间/地点/对象/联系人）都是数据。
    # 只生成「活动简介」，由 build_data 补「，」后接在「进行{{活动名称}}」后面
    # （写进 {{活动简介_suffix}}），所以只能写成承接活动名的补充句：
    # 不能另起一段、不能重复活动名、**行首不要自己加「，」**（会变成「，，」）。
    # 2026-11-24 用户要求：活动通知正文走 LLM，但废话要少。
    "notice": {
        "doc": "社区活动通知",
        "intro": "只需要生成 1 个字段的正文，严格按下面骨架。"
                 "只输出 JSON，不要任何解释：",
        "fields": ("活动简介",),
        "schema": {
            "活动简介": "一句话补充说明，60~100 字（超过 120 字不合格），"
                        "接在「将在X月X日进行（活动名称）」后面读得通顺，"
                        "行首不要加逗号（程序会自动补「，」），"
                        "写清居民到现场能做什么、为什么值得来：给一个能对上事实的"
                        "具体去处或收获。只写这一句，不要标题、不要分点、不要罗列。",
        },
        "rules": (
            "只写活动正文那一段（活动简介一句话），不要标题、不要分点、不要罗列；"
            "不重复活动名称，也不重复时间、地点、参与对象（模板别处已经有了）",
            "60~100 字，超过 120 字算不合格；写不够就把具体事项写清楚，"
            "不要用形容词凑字数",
            "不写「深入贯彻落实」「营造浓厚氛围」「打造新格局」「双向奔赴」"
            "「赋能」「新标杆」「新引擎」这类口号和网络化套话",
            "不编造具体人名、金额、政策文号；上面事实里没有的环节、成果、"
            "福利（如赠品、证书、补贴）一律不写",
            "直接说清：这是什么活动、居民能来做什么、为什么值得来",
            "用陈述句，不用感叹号，不写「望广大社区居民朋友」「欢迎踊跃参加」"
            "这类号召语（模板正文后面已有）",
            "不要用「我们」开头或自称：模板正文已经写了「我们将在…进行…」，"
            "接「我们在…」会重复。直接从活动内容写起（动词开头，如「现场设…」"
            "「居民可…」），称呼居民用「居民」，不评价活动效果（活动还没开）",
        ),
        # 字数硬校验：由 self_check 按 chars 口径判定（见 task_check）
        "max_chars": 120,
        "min_chars": 40,
    },
}

# 这些字段由 activity.build_data 补标点/前缀后接进模板，模型自己带的行首标点要去掉。
# 目前只有活动通知的「活动简介」：写进 {{活动简介_suffix}} 时会补一个「，」。
_STRIP_LEADING_PUNCT = {"活动简介"}


def _task_spec(task: str) -> dict:
    """取任务定义；未注册的任务直接报错，避免拼出空骨架。"""
    spec = TASKS.get(str(task or "").strip())
    if spec is None:
        raise ValueError(f"未知任务：{task}；已注册：{'、'.join(sorted(TASKS))}")
    return spec


def task_check(task: str, style: str,
               style_config: dict | None = None) -> dict:
    """本次自检实际使用的 check 配置：文风 check 打底，任务级规则覆盖。

    `max_chars` / `min_chars` 是**任务级字数硬约束**（按字符算，标点也算），
    给「一段话必须控制在多少字内」这类任务用（如活动通知 120 字上限）。
    文风的 min_words / max_words 是给整篇简报写的，套到一句话的任务上没意义，
    所以任务声明了 chars 口径时，chars 优先于 words，避免宽区间把硬约束盖掉。
    """
    config = style_config if style_config is not None else load_style_config()
    style_spec = (config.get("styles") or {}).get(str(style)) or {}
    check = dict(style_spec.get("check") or {})
    spec = _task_spec(task)
    for key in ("min_chars", "max_chars"):
        if spec.get(key) is not None:
            check[key] = spec[key]
    if check.get("max_chars") is not None or check.get("min_chars") is not None:
        check.pop("min_words", None)
        check.pop("max_words", None)
    return check


# --------------------------------------------------------------------------
# 配置定位
# --------------------------------------------------------------------------

def _style_config_path(path: Path | str | None = None) -> Path:
    """文风配置查找顺序：显式入参 → 环境变量 → 仓库 config → 部署根 config。"""
    if path:
        return Path(path).expanduser()
    env = os.environ.get("SOCIAL_WORK_LLM_STYLE")
    if env:
        return Path(env).expanduser()
    for candidate in (REPO_ROOT / "config" / "llm_style.yaml", STYLE_CONFIG_FALLBACK):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "找不到文风配置：设置 SOCIAL_WORK_LLM_STYLE，或放置 "
        f"{REPO_ROOT / 'config' / 'llm_style.yaml'}")


def load_style_config(path: Path | None = None) -> dict:
    """读 config/llm_style.yaml，返回 {default, styles, type_style}。

    styles 里的 examples 仍是相对 STYLE_DIR 的路径字符串，读取样例在 build_prompt 里做，
    这样配置文件本身可以原样看、原样改。
    """
    config_path = _style_config_path(path)
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise ValueError(f"文风配置解析失败：{config_path}：{exc}")
    if not isinstance(raw, dict):
        raise ValueError(f"文风配置根节点不是映射：{config_path}")

    styles: dict[str, dict] = {}
    for name, spec in (raw.get("styles") or {}).items():
        if not isinstance(spec, dict):
            continue
        examples = spec.get("examples") or []
        if isinstance(examples, str):
            examples = [examples]
        check = spec.get("check")
        # 文风级骨架覆盖：{任务名: {字段名: 段要求}}，只替换列出的字段说明
        schema = {
            str(task_name): {str(field): str(desc) for field, desc in fields.items()}
            for task_name, fields in (spec.get("schema") or {}).items()
            if isinstance(fields, dict)
        }
        # 文风级追加规则：{任务名: [规则…]}，排在任务规则之后（越靠后权重越高）
        rules = {
            str(task_name): [str(rule) for rule in items]
            for task_name, items in (spec.get("rules") or {}).items()
            if isinstance(items, (list, tuple))
        }
        styles[str(name)] = {
            "desc": str(spec.get("desc") or "").strip(),
            "examples": [str(item) for item in examples],
            "extra": str(spec.get("extra") or "").strip(),
            # 生成后的规则自检配置（required_any / required_all / forbidden /
            # min_words / max_words）；没写就是不自检
            "check": check if isinstance(check, dict) else {},
            # 文风要求覆盖段落骨架的开关，build_prompt 里用
            "overwrite_skeleton": bool(spec.get("overwrite_skeleton")),
            # 骨架字段覆盖与追加规则（按任务区分）：没有该任务就是空 dict
            "schema": schema,
            "rules": rules,
        }

    type_style = {
        str(key): str(value)
        for key, value in (raw.get("type_style") or {}).items()
        if value
    }
    default = str(raw.get("default") or "").strip() or _DEFAULT_STYLE
    if default not in styles and styles:
        # default 写了个不存在的名字：退回第一个文风，别让调用方拿到空值
        default = next(iter(styles))
    return {"path": str(config_path), "default": default,
            "styles": styles, "type_style": type_style}


def _activity_type(activity_name: str) -> str:
    """活动名 → 活动类型：去掉目录编号与「-第X期」后缀。

    「11-共治行动-第一期」→「共治行动」；
    「惠民共治行动——民乐北巷…」保持原样，靠子串匹配落到「共治行动」。
    """
    raw = re.sub(r"^\d+\s*[-_]", "", str(activity_name or "").strip())
    return re.sub(r"\s*[-_]第[一二三四五六七八九十百\d]+期$", "", raw).strip()


def _project_default_style(project_name: str) -> str:
    """项目 yaml 的 llm_style.default；没配或读不到就返回空串。"""
    if not project_name:
        return ""
    try:
        data = projects.load_project(project_name)
    except (FileNotFoundError, ValueError):
        return ""
    spec = data.get("llm_style")
    if not isinstance(spec, dict):
        return ""
    return str(spec.get("default") or "").strip()


def resolve_style(project_name: str, activity_name: str,
                  explicit: str = "") -> str:
    """定文风。优先级：explicit > 项目 yaml llm_style.default
    > config 的 type_style[活动类型] > config 的 default。
    """
    explicit = str(explicit or "").strip()
    if explicit:
        return explicit

    config = load_style_config()
    project_style = _project_default_style(project_name)
    if project_style:
        return project_style

    act_type = _activity_type(activity_name)
    for key, style in config["type_style"].items():
        if key and key in act_type:
            return style
    return config["default"]


# --------------------------------------------------------------------------
# prompt 拼装
# --------------------------------------------------------------------------

def _load_examples(paths: list[str]) -> list[str]:
    """按 yaml 给的相对路径读样例正文；缺文件只警告，不中断。"""
    texts: list[str] = []
    for rel in paths:
        path = STYLE_DIR / rel
        if not path.is_file():
            print(f"警告：文风样例缺失 {path}", file=sys.stderr)
            continue
        text = path.read_text(encoding="utf-8").strip()
        if text:
            texts.append(text)
    return texts


from .suites import default_org_name as _default_org_name
from .suites import known_orgs as _known_orgs


def executer_org_name(facts: dict | None) -> str:
    """从 facts 提取本项目承办机构名称；未配置时回落默认模板套机构名。"""
    if not isinstance(facts, dict):
        return _default_org_name()
    for key in ("承办机构", "收款单位"):
        val = str(facts.get(key) or "").strip()
        if val:
            return val
    return _default_org_name()


def _org_short_name(full_name: str) -> str:
    """从机构全称提取简称（如「成都市昱辰社会工作服务中心」→「昱辰社工」）。"""
    m = re.match(r"^(?:成都市|四川省)?([\u4e00-\u9fa5]{2,6}?)(?:社会工作服务中心|社工服务中心|服务中心)$",
                 full_name.strip())
    if m:
        return f"{m.group(1)}社工"
    return full_name


def sanitize_org_names(value, expected_org: str):
    """白名单防线：若 LLM 照抄参考样例中的其他机构名，自动纠正为本项目承办机构。"""
    target = str(expected_org or "").strip()
    if not target:
        return value, False
    short_target = _org_short_name(target)
    changed = False
    orgs = _known_orgs()

    def _fix_str(s: str) -> str:
        nonlocal changed
        out = s
        for full, short, brand in orgs:
            if brand in target:
                continue
            if full in out:
                out = out.replace(full, target)
                changed = True
            if short in out:
                out = out.replace(short, short_target)
                changed = True
            if brand in out:
                out = out.replace(brand, short_target.removesuffix("社工") or target)
                changed = True
        return out

    def _walk(v):
        if isinstance(v, str):
            return _fix_str(v)
        if isinstance(v, list):
            return [_walk(x) for x in v]
        if isinstance(v, dict):
            return {k: (v[k] if str(k).startswith("_") else _walk(val))
                    for k, val in v.items()}
        return v

    return _walk(value), changed


def _facts_text(facts: dict) -> str:
    """facts → 「- 键：值」列表；列表值用「、」连接，空值跳过。"""
    lines: list[str] = []
    for key, value in (facts or {}).items():
        if value is None:
            continue
        if isinstance(value, (list, tuple)):
            value = "、".join(str(item).strip() for item in value
                              if str(item).strip())
        if isinstance(value, float) and value.is_integer():
            value = int(value)                 # 1662.0 → 1662，别让模型照抄小数
        text = str(value).strip()
        if not text:
            continue
        lines.append(f"- {key}：{text}")
    return "\n".join(lines)


def build_prompt(task: str, facts: dict, style: str,
                 style_config: dict | None = None,
                 context_block: str = "",
                 extra_instructions: str = "") -> str:
    """三层拼装 prompt：角色 → 文风与样例 → 本次内容与输出骨架。

    context_block 是「冷化材料」（项目书/协议/知识库片段），插在事实之后、
    骨架之前，让模型有据可依。extra_instructions 是社工本次口语补充要求
    （如预算调整、面向对象、主题侧重、环节增删）。两者为空时行为与原来完全一致。
    """
    spec = _task_spec(task)
    config = style_config if style_config is not None else load_style_config()
    style_spec = (config.get("styles") or {}).get(style)
    if style_spec is None:
        available = "、".join(sorted(config.get("styles") or {}))
        raise ValueError(f"未知文风：{style}；可用：{available}")
    # 文风可以改写该任务若干字段的骨架说明、追加专属规则（如「轻松活泼」换掉
    # 「本次活动旨在以…」这类公文式段首）；没配就与原来完全一致
    schema = dict(spec["schema"])
    schema.update((style_spec.get("schema") or {}).get(task) or {})
    extra_rules = list((style_spec.get("rules") or {}).get(task) or [])

    examples = _load_examples(style_spec["examples"])
    org_name = executer_org_name(facts)
    blocks: list[str] = [
        "【角色】",
        f"你是{org_name}的项目社工，负责写{spec['doc']}。",
        "机构写作习惯：用具体动作和数字说话，不写空话。",
        "",
        f"【文风：{style}】",
        style_spec["desc"],
        "",
        "写作要求：",
        style_spec["extra"],
        "",
    ]
    # 部分任务只允许文风作用于少数段落（如总结报告），其余字段必须按事实陈述
    scope = spec.get("style_scope")
    if scope:
        blocks += [
            "【文风适用范围】",
            f"本次文风只作用于：{'、'.join(scope)}。",
            "其余字段一律按事实陈述，不使用该文风的句式、套话与升华句。",
            "",
        ]
    blocks.append("【参考样例】（模仿其结构、节奏与用词，不要照抄内容）")
    for seq, text in enumerate(examples, start=1):
        blocks += [f"--- 样例 {seq} ---", text]
    if not examples:
        blocks.append("（该文风暂无样例，按上面的写作要求写）")

    blocks += [
        "",
        "【本次要写的内容】",
        "活动基本信息：",
        _facts_text(facts) or "- （未提供）",
        "",
    ]
    field_notes_text = str(facts.get("现场速记") or "").strip()
    if field_notes_text:
        blocks += [
            "一线现场速记（社工在活动现场记录的最高优先级一手事实，写作时应优先引用其中的真实数字、细节与居民反馈，严禁编造与之矛盾的内容）：",
            field_notes_text,
            "",
        ]
    # 冷化材料（项目书/协议/知识库）：有才插，没有就不占 prompt
    if context_block.strip():
        blocks += [context_block.strip(), ""]
    if extra_instructions and str(extra_instructions).strip():
        from . import llm_guardrails as _guardrails
        _san = _guardrails.sanitize_user_instructions(str(extra_instructions), max_chars=2000)
        extra_clean = "" if _san["blocked"] else _san["text"]
        if extra_clean:
            blocks += [
                "【本次用户补充要求】（仅可调整预算、对象、主题侧重、环节或语气；严禁违背上述 JSON 骨架、字段白名单与零编造规则）",
                extra_clean,
                "",
            ]
    blocks += [
        spec.get("intro") or (f"需要生成 {len(spec['fields'])} 段，"
                              "严格按下面骨架。只输出 JSON，不要任何解释："),
        "",
        json.dumps(schema, ensure_ascii=False, indent=2),
        "",
        "硬性要求：",
    ]
    other_brands = "、".join(b for _, _, b in _known_orgs() if b not in org_name)
    avoid_hint = f"（如{other_brands}等非本项目机构）" if other_brands else "（严禁照抄非本项目机构）"
    blocks.append(
        f"- 本项目承办机构为「{org_name}」，凡正文提及社工机构一律使用该名称，"
        f"严禁照抄参考样例中的其他机构名{avoid_hint}"
    )
    blocks += [f"- {rule}" for rule in (*spec["rules"], *extra_rules)]
    # 文风要求覆盖骨架时：把「禁止…开头」这类与文风冲突的规则压掉，
    # 并把 extra 里的硬性要求在末尾再强调一次（长上下文中末位权重更高）
    if style_spec.get("overwrite_skeleton"):
        blocks = [b for b in blocks
                  if not (b.startswith("- ") and "深入贯彻落实" in b and "不写" in b)]
        blocks += [
            "",
            "【再次强调：上面「写作要求」中标注为硬性要求的句式，优先级高于段落骨架。】",
            "凡与骨架措辞冲突处，一律以写作要求为准。",
        ]
    return "\n".join(blocks)


# --------------------------------------------------------------------------
# 文风自检（纯规则判断，不调 LLM）
# --------------------------------------------------------------------------

# 每命中一类问题扣的分；分数只用于展示，ok 只看有没有问题
_PENALTY_REQUIRED_ALL = 20
_PENALTY_REQUIRED_ANY = 20
_PENALTY_FORBIDDEN = 15
_PENALTY_WORDS = 15

# 字数口径：中文字符 + 英文单词
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_WORD_RE = re.compile(r"[A-Za-z]+(?:['-][A-Za-z]+)*")


def _collect_text(value) -> str:
    """把结果里所有字符串拼成一段文本：列表展开、字典展开、跳过 _ 开头的内部键。"""
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return "\n".join(_collect_text(item) for key, item in value.items()
                         if not str(key).startswith("_"))
    if isinstance(value, (list, tuple)):
        return "\n".join(_collect_text(item) for item in value)
    if value is None:
        return ""
    return str(value)


def _word_count(text: str) -> int:
    """字数：中文字符数 + 英文单词数（数字与标点不计）。"""
    return len(_CJK_RE.findall(text)) + len(_WORD_RE.findall(text))


def _char_count(text: str) -> int:
    """字符数：去掉所有空白后的长度，标点也算。

    社工说的「60~100 字」是 Word 的字数统计口径（含标点），
    所以任务级硬约束（max_chars / min_chars）按这个算，不按 _word_count。
    """
    return len(re.sub(r"\s+", "", text or ""))


def self_check(task: str, result: dict, style: str,
               style_config: dict | None = None) -> dict:
    """检查生成结果是否符合文风要求。

    返回 {
      "ok": bool,
      "score": int,            # 0~100
      "hits": {"required_all": [...命中...], "required_any": [...命中...]},
      "miss": {"required_all": [...缺...], "required_any": bool, "forbidden": [...命中违禁词...]},
      "words": int,
      "chars": int,            # 去空白后的字符数（标点也算）
      "issues": [str, ...]     # 人读的问题列表
    }

    统计口径：把 result 里所有字符串值拼起来算（列表也要展开）。
    字数按中文字符 + 英文单词计；任务声明了 max_chars / min_chars 时改按字符计
    （标点也算，见 _char_count），且以任务级硬约束为准。
    带 style_scope 的任务（如总结报告）文风只作用于少数段落，因此只统计那几段，
    也不做整篇字数判定——文风的字数区间是给整篇简报写的。
    """
    config = style_config if style_config is not None else load_style_config()
    # 文风 check + 任务级硬约束（max_chars / min_chars），见 task_check()
    check = task_check(task, style, style_config=config)

    scope = (_task_spec(task).get("style_scope")
             if str(task or "") in TASKS else None)
    if scope:
        text = _collect_text({field: (result or {}).get(field) for field in scope})
        check_words = False
    else:
        text = _collect_text(result or {})
        check_words = True
    words = _word_count(text)

    required_any = [str(item) for item in check.get("required_any") or []]
    required_all = [str(item) for item in check.get("required_all") or []]
    forbidden = [str(item) for item in check.get("forbidden") or []]
    min_words = check.get("min_words")
    max_words = check.get("max_words")
    # 字符口径（标点也算）：给「一段话控制在 120 字内」这类硬约束用
    min_chars = check.get("min_chars")
    max_chars = check.get("max_chars")
    chars = _char_count(text)

    hit_all = [item for item in required_all if item in text]
    hit_any = [item for item in required_any if item in text]
    miss_all = [item for item in required_all if item not in text]
    hit_forbidden = [item for item in forbidden if item in text]
    # 配了 required_any 却一个都没命中，才算「缺」
    any_missed = bool(required_any) and not hit_any

    issues: list[str] = []
    score = 100
    for item in miss_all:
        issues.append(f"缺少必需短语：{item}")
        score -= _PENALTY_REQUIRED_ALL
    if any_missed:
        issues.append("缺少开头句式：至少命中一个（" + " / ".join(required_any) + "）")
        score -= _PENALTY_REQUIRED_ANY
    for item in hit_forbidden:
        issues.append(f"出现违禁词：{item}")
        score -= _PENALTY_FORBIDDEN
    if check_words and max_chars and chars > int(max_chars):
        # 超字数一律不合格：自检不通过才会触发重写（用户要求「废话少」）
        issues.append(f"字数 {chars}，超过上限 {max_chars} 字（含标点）")
        score -= _PENALTY_WORDS
    elif check_words and min_chars and chars < int(min_chars):
        issues.append(f"字数 {chars}，低于下限 {min_chars} 字（含标点）")
        score -= _PENALTY_WORDS
    elif check_words and min_words and words < int(min_words):
        issues.append(f"字数 {words}，低于下限 {min_words}")
        score -= _PENALTY_WORDS
    elif check_words and max_words and words > int(max_words):
        issues.append(f"字数 {words}，超过上限 {max_words}")
        score -= _PENALTY_WORDS

    return {
        "ok": not issues,
        "score": max(0, min(100, score)),
        "hits": {"required_all": hit_all, "required_any": hit_any},
        "miss": {"required_all": miss_all, "required_any": any_missed,
                 "forbidden": hit_forbidden},
        "words": words,
        "chars": chars,
        "issues": issues,
    }


def _rewrite_note(check: dict) -> str:
    """自检结论 → 追加在原 prompt 末尾的重写说明。"""
    lines = ["【上一次生成不合格，请修正后重新生成】", "未满足的项："]
    lines += [f"- {issue}" for issue in check.get("issues") or []]
    lines.append("请严格按文风要求重写，其余内容保持不变。")
    return "\n".join(lines)
