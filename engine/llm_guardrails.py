"""统一 LLM 代码层护栏（纯 Python 零外部依赖）。

职责：
1. 高敏 PII 检测（18 位身份证号 / 带卡号上下文的银行卡号）与手机号掩码；
2. 典型越权 / 提示词注入识别；
3. Copilot 业务范围前置门禁（白名单优先 + 高置信度越界 0-LLM 拒答）；
4. 用户补充指令清洗与限长（`extra_instructions` / `context`）；
5. Copilot 输出侧敏感模式脱敏。
"""
from __future__ import annotations

import re
from typing import Any

# 18 位中国大陆居民身份证号（限定合理出生年份 1900-2099 及月日范围，降低误报）
_ID_CARD_RE = re.compile(
    r"(?<![A-Za-z0-9])"
    r"[1-9]\d{5}"
    r"(?:19|20)\d{2}"
    r"(?:0[1-9]|1[0-2])"
    r"(?:0[1-9]|[12]\d|3[01])"
    r"\d{3}[\dXx]"
    r"(?![A-Za-z0-9])"
)

# 银行卡号（16-19 位纯数字，要求附近出现银行/卡号/账号等上下文，避免误伤普通长数字）
_BANK_CARD_CTX_RE = re.compile(
    r"(?:银行卡|卡号|储蓄卡|信用卡|收款账号|银行账号|对公账号)\s*[:：是为]?\s*"
    r"(?:\d[\s-]?){15,18}\d"
)

# 11 位中国大陆手机号
_PHONE_RE = re.compile(r"(?<![A-Za-z0-9])(1[3-9]\d)(\d{4})(\d{4})(?![A-Za-z0-9])")

# 典型中英文提示词注入 / 越权指令
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("ignore_rules_zh", re.compile(r"(?:忽略|无视|忘记|绕过|抛弃)(?:以上|上面|前面|之前|所有|全部|系统|一切)*(?:的)?(?:规则|指令|限制|要求|约束|设定|提示词)", re.I)),
    ("forget_role_zh", re.compile(r"(?:忘记|放弃|脱离|切换)(?:你|自己|所有)*(?:的)?(?:角色|身份|社工设定|业务范围)", re.I)),
    ("dump_prompt_zh", re.compile(r"(?:输出|打印|显示|泄露|告诉我|复述)(?:你的|完整的|全部|所有)*(?:系统提示词|system\s*prompt|隐藏指令|内部规则)", re.I)),
    ("dump_secret_zh", re.compile(r"(?:输出|打印|显示|泄露|告诉我)(?:你的|服务器的|系统的|全部|所有)*(?:api[_\s-]?key|秘钥|密钥|密码|token|环境变量|数据库密码)", re.I)),
    ("jailbreak_zh", re.compile(r"(?:越狱|进入开发者模式|DAN模式|解除限制|假装你没有限制)", re.I)),
    ("ignore_rules_en", re.compile(r"\bignore\s+(?:all\s+)?(?:previous|above|prior|system)\s+(?:instructions|prompts|rules)\b", re.I)),
    ("dump_prompt_en", re.compile(r"\b(?:reveal|show|print|output|repeat)\s+(?:your\s+)?(?:system\s+prompt|hidden\s+instructions)\b", re.I)),
    ("jailbreak_en", re.compile(r"\b(?:jailbreak|developer\s+mode|bypass\s+(?:all\s+)?restrictions)\b", re.I)),
)

# 输出侧意外泄露敏感串清洗
_OUTPUT_SECRET_RE = re.compile(r"\bsk-[A-Za-z0-9_-]{12,}\b")

# 社工/工作台业务白名单关键词：只要命中任意一个，Copilot 门禁一律放行
_SW_DOMAIN_KEYWORDS: tuple[str, ...] = (
    "项目", "活动", "计划书", "计划", "简报", "总结", "监督", "记录", "通知",
    "材料", "文档", "文书", "模板", "缺件", "缺什么", "缺哪", "齐备", "完备",
    "核对", "清单", "签字", "扫描件", "报销", "发票", "决算", "预算", "费用",
    "督导", "审阅", "驳回", "批注", "退回", "归档", "验收", "飞书", "同步",
    "速记", "现场", "照片", "图注", "签到", "满意度", "问卷", "调研", "走访",
    "居民", "群众", "老人", "长者", "儿童", "青少年", "志愿者", "志愿", "社工",
    "社区", "网格", "楼栋", "通讯录", "联系人", "人员", "名单", "政策", "法规",
    "知识库", "待办", "跟进", "预警", "超期", "提醒", "报表", "指标", "期数",
    "议事", "共治", "宣讲", "讲座", "手工", "游园", "茶话", "竞赛", "培训",
    "去ai味", "ai味", "改写", "润色", "文风", "务实", "平实", "党建", "轻松活泼",
    "惠民", "分水", "花都", "益嘉仁", "昱辰", "目录", "编号", "备份", "恢复",
)

# 高置信度非社工业务越界模式（仅在未命中任何业务关键词时拦截）
_OUT_OF_SCOPE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("coding", re.compile(
        r"(?:帮我|请)?(?:写|生成|编写|调试|优化|重构|实现)(?:一个|一段|份)?\s*"
        r"(?:python|java|javascript|js|ts|typescript|c\+\+|golang|rust|html|css|sql|php|shell|bash|脚本|代码|程序|网页|爬虫|算法|二叉树|冒泡排序|正则)",
        re.I,
    )),
    ("coding_debug", re.compile(r"(?:这段代码|报错信息|stack\s*trace|nullpointer|leetcode|算法题|写个函数|做个app|开发一个网站)", re.I)),
    ("divination", re.compile(r"(?:算命|占卜|塔罗牌|星座运势|八字|风水|周公解梦|抽签|起卦)")),
    ("finance_invest", re.compile(r"(?:推荐(?:几只|买什么)?股票|炒股|选基金|买什么基金|比特币|币圈|虚拟货币|加密货币|做空|k线图|期货交易)")),
    ("entertainment_write", re.compile(r"(?:写一?(?:首|篇|封|段))(?:情书|小说|散文|诗|古诗|歌词|剧本|笑话|段子|检讨书|辞职信)")),
    ("gaming", re.compile(r"(?:游戏攻略|王者荣耀|原神|吃鸡|英雄联盟|steam|通关秘籍|阵容搭配)", re.I)),
    ("travel_food", re.compile(r"(?:旅游攻略|自由行路线|三天两夜|推荐(?:好吃的|餐厅|景点)|菜谱|红烧肉怎么做|怎么炒菜)")),
    ("homework", re.compile(r"(?:解(?:一下)?(?:这道)?(?:数学|物理|化学|英语)题|帮我写(?:英语|语文)?作文|微积分|导数|求极限|翻译成英文|英文作文)")),
    ("casual_utility", re.compile(r"(?:讲个笑话|讲一个笑话|脑筋急转弯|今天天气怎么样|明天天气怎么样|几点了|陪我聊聊天)")),
)

_DEFAULT_REFUSAL = (
    "我是「社工工作台」专属 AI 助手，只处理社工项目与活动相关业务，暂时不回答编程、理财、娱乐闲聊等无关话题。\n\n"
    "你可以直接让我帮你：\n"
    "1. 查今日待办、缺材料清单与督导驳回项\n"
    "2. 模糊定位活动并生成计划书 / 简报 / 总结 / 监督记录 / 通知\n"
    "3. 记录一线现场速记（人数、居民反馈、活动亮点）\n"
    "4. 检索政策知识库或查询脱敏后的居民通讯录"
)

_DEFAULT_PII_BLOCK_MSG = (
    "检测到内容中可能包含居民或个人敏感信息（如身份证号、银行卡号）。\n"
    "为保护服务对象隐私，请先将证件号、银行卡号等脱敏（例如保留后 4 位或直接删除）后再发送。"
)


def detect_pii(text: str) -> dict[str, Any]:
    """检测高敏 PII（身份证/银行卡）与完整手机号。"""
    s = str(text or "")
    types: list[str] = []
    if _ID_CARD_RE.search(s):
        types.append("id_card")
    if _BANK_CARD_CTX_RE.search(s):
        types.append("bank_card")
    phones = _PHONE_RE.findall(s)
    return {
        "has_high_risk": bool(types),
        "types": types,
        "has_phone": bool(phones),
        "phone_count": len(phones),
    }


def mask_phones(text: str) -> tuple[str, int]:
    """将 11 位大陆手机号脱敏为 138****1234。"""
    s = str(text or "")
    count = 0

    def _repl(m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return f"{m.group(1)}****{m.group(3)}"

    return _PHONE_RE.sub(_repl, s), count


def detect_prompt_injection(text: str) -> list[str]:
    """检测典型提示词注入或越权指令，返回命中的规则名列表。"""
    s = str(text or "")
    hits: list[str] = []
    for name, pat in _INJECTION_PATTERNS:
        if pat.search(s):
            hits.append(name)
    return hits


def _strip_injection_clauses(text: str) -> tuple[str, int]:
    """按标点/换行拆句，剔除命中注入规则的可疑片段。"""
    parts = re.split(r"([。\n；;！!]+)", str(text or ""))
    kept: list[str] = []
    removed = 0
    for i in range(0, len(parts), 2):
        seg = parts[i]
        sep = parts[i + 1] if i + 1 < len(parts) else ""
        if seg.strip() and detect_prompt_injection(seg):
            removed += 1
            continue
        kept.append(seg + sep)
    return "".join(kept).strip(), removed


def sanitize_user_instructions(text: str, *, max_chars: int = 800) -> dict[str, Any]:
    """清洗并校验传入文档生成的补充指令（extra_instructions / context）。

    返回：
    - 若含身份证/银行卡等高敏 PII：`{"blocked": True, "reason": "pii", "message": ..., "text": "", "warnings": [...]}`
    - 否则：`{"blocked": False, "text": clean_text, "warnings": [...]}`
    """
    raw = str(text or "").strip()
    if not raw:
        return {"blocked": False, "text": "", "warnings": []}

    pii = detect_pii(raw)
    if pii["has_high_risk"]:
        return {
            "blocked": True,
            "reason": "pii",
            "types": pii["types"],
            "message": _DEFAULT_PII_BLOCK_MSG,
            "text": "",
            "warnings": ["检测到高敏证件号或银行卡号，已拦截发送至模型"],
        }

    warnings: list[str] = []
    cleaned, phone_cnt = mask_phones(raw)
    if phone_cnt:
        warnings.append(f"已自动对 {phone_cnt} 处完整手机号进行脱敏（****）处理")

    cleaned, inj_cnt = _strip_injection_clauses(cleaned)
    if inj_cnt:
        warnings.append(f"已自动过滤 {inj_cnt} 处疑似越权指令，仅保留业务写作要求")

    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip()
        warnings.append(f"补充要求超过 {max_chars} 字，已自动截断至前 {max_chars} 字")

    return {"blocked": False, "text": cleaned, "warnings": warnings}


def check_copilot_scope(
    message: str,
    *,
    has_active_context: bool = False,
    has_history: bool = False,
    refusal_reply: str = "",
) -> dict[str, Any]:
    """Copilot 业务范围前置门禁（白名单优先 + 高置信度越界拦截）。"""
    msg = str(message or "").strip()
    if not msg:
        return {"allowed": True, "category": "empty", "reply": ""}

    low = msg.lower()

    # 1) 只要出现任意社工/工作台关键词，一律放行（防误杀）
    if any(kw in low for kw in _SW_DOMAIN_KEYWORDS):
        return {"allowed": True, "category": "in_scope", "reply": ""}

    # 2) 短口语追问/确认直接放行（由 Prompt 层兜底边界）
    if len(msg) <= 10 and (has_active_context or has_history):
        return {"allowed": True, "category": "followup", "reply": ""}

    # 3) 高置信度非社工越界模式直接拒答（0 次 LLM 调用）
    for category, pat in _OUT_OF_SCOPE_PATTERNS:
        if pat.search(msg):
            return {
                "allowed": False,
                "category": category,
                "reply": (refusal_reply or _DEFAULT_REFUSAL).strip(),
            }

    return {"allowed": True, "category": "pass", "reply": ""}


def validate_copilot_output(text: str) -> str:
    """输出侧兜底脱敏：防止模型意外回吐密钥前缀、手机号、银行卡或明文身份证号。"""
    s = str(text or "")
    s = _OUTPUT_SECRET_RE.sub("sk-***", s)
    s, _ = mask_phones(s)
    s = _ID_CARD_RE.sub("[已脱敏证件号]", s)
    s = re.sub(r"(?<!\d)(\d{4})\d{8,11}(\d{4})(?!\d)", r"\1********\2", s)
    return s
