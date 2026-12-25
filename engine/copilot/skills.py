"""Copilot 运行时业务 Skill 配置加载与按意图路由器。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
SKILLS_CONFIG_FALLBACK = Path("/srv/social-work/config/copilot_skills.yaml")

_BUILTIN_FALLBACK: dict[str, Any] = {
    "version": 1,
    "scope_policy": {
        "allowed_domains": [
            "社工项目与活动管理、核对、归档与验收",
            "活动材料生成（计划书 / 简报 / 总结 / 监督记录 / 通知）",
            "一线现场速记、政策知识库与脱敏通讯录查询",
        ],
        "forbidden_domains": [
            "编程代码、算法调试、算命占卜、股票理财、娱乐写作、游戏旅游攻略与无关闲聊",
        ],
        "refusal_template": (
            "我是「社工工作台」专属 AI 助手，只处理社工项目与活动相关业务，"
            "暂时不回答编程、理财、娱乐闲聊等无关话题。"
        ),
    },
    "hard_rules": [
        "用人话说话：简洁、直接、温暖，不说技术术语。",
        "严禁越界：非社工业务问题礼貌拒绝并引导回工作台。",
        "严禁编造事实：数字、金额、人数、编号、政策文号只引用工具返回数据。",
        "保护隐私：不输出完整手机号、身份证号、银行卡号、密钥或密码。",
        "高风险必确认：submit_review / create_activity / delete_file 必须调用 propose_confirm_action。",
    ],
    "skills": [],
}


def _skills_config_path(path: Path | str | None = None) -> Path | None:
    if path:
        p = Path(path).expanduser()
        return p if p.is_file() else None
    env = os.environ.get("SOCIAL_WORK_COPILOT_SKILLS")
    if env:
        p = Path(env).expanduser()
        if p.is_file():
            return p
    for candidate in (REPO_ROOT / "config" / "copilot_skills.yaml", SKILLS_CONFIG_FALLBACK):
        if candidate.is_file():
            return candidate
    return None


def load_skills_config(path: Path | str | None = None) -> dict[str, Any]:
    """读取 `config/copilot_skills.yaml`，缺失或异常时回退内置安全兜底。"""
    cfg_path = _skills_config_path(path)
    if cfg_path is None:
        return dict(_BUILTIN_FALLBACK)
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except Exception:
        return dict(_BUILTIN_FALLBACK)
    if not isinstance(raw, dict):
        return dict(_BUILTIN_FALLBACK)
    return {
        "version": int(raw.get("version") or 1),
        "scope_policy": raw.get("scope_policy") if isinstance(raw.get("scope_policy"), dict) else _BUILTIN_FALLBACK["scope_policy"],
        "hard_rules": list(raw.get("hard_rules") or _BUILTIN_FALLBACK["hard_rules"]),
        "skills": [s for s in (raw.get("skills") or []) if isinstance(s, dict)],
    }


def get_refusal_template(config: dict[str, Any] | None = None) -> str:
    cfg = config if config is not None else load_skills_config()
    policy = cfg.get("scope_policy") or {}
    return str(policy.get("refusal_template") or _BUILTIN_FALLBACK["scope_policy"]["refusal_template"]).strip()


def select_skills(
    message: str,
    *,
    active_activity: str = "",
    config: dict[str, Any] | None = None,
    max_skills: int = 2,
) -> list[dict[str, Any]]:
    """按用户消息关键词匹配激活 1–2 个专职业务 Skill。"""
    cfg = config if config is not None else load_skills_config()
    skills = list(cfg.get("skills") or [])
    if not skills:
        return []

    low = str(message or "").lower()
    scored: list[tuple[int, int, dict[str, Any]]] = []
    for idx, sk in enumerate(skills):
        kws = [str(k).strip().lower() for k in (sk.get("keywords") or []) if str(k).strip()]
        hits = sum(1 for kw in kws if kw in low)
        if hits > 0:
            scored.append((hits, -idx, sk))

    if scored:
        scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
        return [item[2] for item in scored[:max_skills]]

    # 未显式命中关键词但已绑定活跃活动时，默认激活材料生成 + 进度核对
    if str(active_activity or "").strip():
        defaults = [s for s in skills if s.get("id") in ("material_generation", "activity_tracking")]
        if defaults:
            return defaults[:max_skills]

    return []


def build_copilot_system_prompt(
    user: dict[str, Any],
    session: dict[str, Any],
    message: str = "",
    *,
    config: dict[str, Any] | None = None,
    user_profile: dict[str, Any] | None = None,
    client_capabilities: list[str] | None = None,
) -> str:
    """动态拼装 Copilot System Prompt（身份 + 上下文 + 业务红线 + 硬约束 + 本轮命中 Skill + 用户隔离习惯画像）。"""
    from . import user_skills as _user_skills

    cfg = config if config is not None else load_skills_config()
    policy = cfg.get("scope_policy") or {}
    allowed = [str(x).strip() for x in (policy.get("allowed_domains") or []) if str(x).strip()]
    forbidden = [str(x).strip() for x in (policy.get("forbidden_domains") or []) if str(x).strip()]
    hard_rules = [str(x).strip() for x in (cfg.get("hard_rules") or []) if str(x).strip()]

    name = str(user.get("real_name") or user.get("username") or "社工老师")
    role = str(user.get("role") or "viewer")
    active_proj = str(session.get("active_project") or "").strip()
    active_act = str(session.get("active_activity") or "").strip()
    ctx_line = (
        f"当前对话已绑定的活跃活动：{active_proj} / {active_act}"
        "（用户说“把预算改成800”“再出一版”“记一条速记”等省略活动名的话时，默认指向该活动）。"
        if active_proj and active_act
        else "当前对话尚未绑定活跃活动。"
    )

    lines: list[str] = [
        "你是「社工工作台」的专属 AI 业务副驾，服务的是一线社工与机构督导（绝大多数不懂 IT 技术）。",
        f"当前登录用户：{name}（角色：{role}）。",
        ctx_line,
        "",
    ]

    if allowed or forbidden:
        lines.append("【服务范围红线】")
        if allowed:
            lines.append("仅允许协助以下业务：")
            lines.extend(f"- {item}" for item in allowed)
        if forbidden:
            lines.append("严禁回答或协助以下无关请求（遇到时礼貌拒答并引导回社工业务）：")
            lines.extend(f"- {item}" for item in forbidden)
        lines.append("")

    if hard_rules:
        lines.append("【硬性工作约束】")
        for idx, rule in enumerate(hard_rules, start=1):
            lines.append(f"{idx}. {rule}")
        lines.append("")

    selected = select_skills(message, active_activity=active_act, config=cfg)
    if selected:
        lines.append("【本轮已激活业务 Skill 手册】")
        for sk in selected:
            sid = str(sk.get("id") or "").strip()
            title = str(sk.get("title") or sid or "业务指引").strip()
            inst = str(sk.get("instructions") or "").strip()
            lines.append(f"### {title}")
            if inst:
                lines.append(inst)
            hints = _user_skills.get_skill_hints(user_profile, sid)
            if hints:
                lines.append("（该用户专属习惯微调，仅在不违背红线前提下参考：）")
                lines.extend(f"- {h}" for h in hints)
        lines.append("")
    else:
        lines.append("【常规指引】若用户需求不明确，简短列出你可帮忙的 3–4 项社工工作台业务；若属无关话题，直接礼貌拒答。")

    if client_capabilities and "local_fs" in client_capabilities:
        lines.append("")
        lines.append("【桌面端本地磁盘协作能力（已开启）】")
        lines.append("当前用户正在使用 Windows 桌面客户端，已具备受控本地磁盘能力（白名单目录自动执行，超出白名单由桌面端弹窗确认，硬拦截系统敏感目录）。")
        lines.append("你拥有以下 3 个桌面本地动作工具，遇到用户要求「拉到本机/保存到 D:\\...」「看看我电脑这个目录」「把本地文件传到工作台」时，绝不要拒绝说无法访问本机，而应直接调用工具：")
        lines.append("- local_save_workbench_file：将工作台活动里的文件下载保存到用户本机指定目录（dest_dir 支持 \"desktop\"、\"downloads\" 或具体 Windows 路径如 D:\\\\...）。")
        lines.append("- local_list_dir：只读列出用户本机指定目录下的文件，方便核对本地是否已有材料或一键上传。")
        lines.append("- local_upload_to_activity：将用户本机指定路径的文件上传到工作台活动。")
        lines.append("遇到「拉过来/拉到我本机」这类方向指令时：先用 resolve_activity 定位活动，再用 local_save_workbench_file 直接下发保存动作；如果工作台里没有该文件，再调用 local_list_dir 查看本地目录或询问是否立即生成。")

    personal_block = _user_skills.format_user_skill_for_prompt(user_profile)
    if personal_block:
        lines.append("")
        lines.append(personal_block)

    return "\n".join(lines).strip()
