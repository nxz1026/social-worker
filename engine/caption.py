#!/usr/bin/env python3
"""图注：程序挑图 + LLM 写注。

程序只按文件名挑图（哪张更像横幅 / 合影 / 发放现场），LLM 只拿到文件名与活动
事实，看不到图本身，所以 prompt 里明确要求「不确定就写通用描述，不许瞎猜细节」。

生成结果可以直接交给 engine.fill 填 {{图注_1}}~{{图注_8}}：

    captions = write_captions(pick_photos(act_dir), facts)
    fill.render_docx(模板, 输出, as_fill_data(captions))
"""
from __future__ import annotations

import re
from pathlib import Path

from . import llm

# 活动照片目录与物资照片目录
PHOTO_SUBDIR = "11-活动照片资料"
MATERIAL_PHOTO_SUBDIR = "10-物资照片资料"
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}

# 规范命中词：名字里带这些词的优先（顺序即优先级，全景 / 合影这类更适合做首图）
KEYWORDS = ("全景", "合影", "横幅", "签到", "议事", "发放", "展示", "特写")
# 微信默认名（微信图片_20261110131250_175_11.jpg）：没改过名，排在后面
WECHAT_PREFIX = "微信图片"


def _is_image(path: Path) -> bool:
    """只收常见图片格式，跳过隐藏文件。"""
    return (path.is_file() and not path.name.startswith(".")
            and path.suffix.lower() in IMAGE_EXTS)


def _rank(path: Path) -> tuple:
    """挑图排序键：命中词 > 非微信名 > 命中词先后 > 文件名。

    第一段 0/1 表示有没有规范命中词；第二段 0/1 表示是不是微信默认名。
    """
    name = path.name
    hits = [index for index, word in enumerate(KEYWORDS) if word in name]
    return (
        0 if hits else 1,
        1 if name.startswith(WECHAT_PREFIX) else 0,
        hits[0] if hits else len(KEYWORDS),
        name,
    )


def pick_photos(act_dir: Path, sub: str = PHOTO_SUBDIR,
                limit: int = 8) -> list[Path]:
    """挑图：规范命名的优先，微信默认名靠后，按文件名排序取前 limit 张。

    目录不存在或没有图片返回空列表；limit <= 0 时返回空列表。
    """
    folder = Path(act_dir) / sub
    if not folder.is_dir() or int(limit) <= 0:
        return []
    photos = [path for path in folder.rglob("*") if _is_image(path)]
    return sorted(photos, key=_rank)[:int(limit)]


def _build_prompt(photos: list[Path], facts: dict, style: str) -> str:
    """拼图注 prompt：活动事实 + 文件名清单 + 输出骨架。"""
    from . import llm_prompts
    org_name = llm_prompts.executer_org_name(facts)
    blocks = [
        "【角色】",
        f"你是{org_name}的项目社工，正在给活动简报配图注。",
        "你只能看到照片的文件名和活动事实，看不到照片本身。",
        "",
        "【活动事实】",
        llm._facts_text(facts) or "- （未提供）",
        "",
        "【照片清单】（按顺序编号，一条对应一张）",
    ]
    blocks += [f"{seq}. {path.name}" for seq, path in enumerate(photos, start=1)]
    if str(style or "").strip():
        blocks += ["", "【文风】", str(style).strip()]

    blocks += [
        "",
        "【写作要求】",
        "- 只根据文件名与上面的事实推断画面，不确定就写通用描述（如「活动现场」）",
        "- 不许瞎猜细节：不写没给出的人名、数字、店铺名、具体动作",
        "- 每条 4~10 个字，直接写画面内容，如「活动现场」「宣读比赛规则」「部分参赛队员合影」",
        "- 不要写「图N」编号、不要写句号，也不要把活动名称整段抄进图注",
        "",
        f"只输出 JSON，不要任何解释：{{\"图注\": [\"现场抽签\", …]}}，共 {len(photos)} 条。",
    ]
    return "\n".join(blocks)


def _fallback_caption(seq: int, facts: dict) -> str:
    """模型少给一条时的兜底：统一写「活动现场」，不编细节也不带编号。"""
    return "活动现场"


def write_captions(photos: list[Path], facts: dict, *,
                   style: str = "") -> list[dict]:
    """调 LLM 为每张图写图注，返回 [{"file": 文件名, "caption": "活动现场"}]。

    LLM 拿不到图片，只拿文件名与 facts；返回条数不足时用通用描述补齐，
    保证调用方按序号填 {{图注_N}} 时不会缺行。
    图注只写短语（4~10 字），不带「图N」编号——编号由版面顺序体现。
    """
    photos = [Path(path) for path in photos]
    if not photos:
        return []

    content = llm._chat(_build_prompt(photos, facts, style))
    data = llm._parse_json(content)
    raw = data.get("图注")
    if not isinstance(raw, list):
        raise llm.LLMError(f"图注输出不是数组：{content[:300]}")

    from . import llm_prompts
    expected_org = llm_prompts.executer_org_name(facts)
    out: list[dict] = []
    for seq, path in enumerate(photos, start=1):
        text = str(raw[seq - 1]).strip() if seq - 1 < len(raw) else ""
        # 模型可能仍自带「图1：」，先去掉，避免图注里冒出编号
        text = re.sub(r"^图\s*\d+\s*[.、:：]?\s*", "", text)
        text = text.rstrip("。.． ")
        caption = text or _fallback_caption(seq, facts)
        caption, _ = llm_prompts.sanitize_org_names(caption, expected_org)
        out.append({"file": path.name, "caption": caption})
    return out


def as_fill_data(captions: list[dict]) -> dict:
    """图注列表 → 填充数据：{"图注": ["活动现场", …]}，对应模板 {{图注_1}}…"""
    return {"图注": [item.get("caption", "") for item in captions]}


# --------------------------------------------------------------------------
# 插图：照片 → 模板占位符 key
# --------------------------------------------------------------------------
# 活动照片区可用两套占位符名，优先级按顺序：简报用 图注_N，监督记录用 活动图片_N
ACTIVITY_IMAGE_PREFIXES = ("图注", "活动图片", "活动图注")
# 物资照片区：简报物资图片用 物资图注_N，其他模板可能写 物资图片_N
MATERIAL_IMAGE_PREFIXES = ("物资图注", "物资图片")


def _keys_for(prefixes: tuple[str, ...], placeholders) -> list[str]:
    """从模板占位符里挑出某类图位，按序号从小到大排。"""
    picked: list[tuple[str, int]] = []
    for raw in placeholders:
        name = str(raw).strip().strip("{}").strip()
        for prefix in prefixes:
            match = re.fullmatch(rf"{prefix}_(?P<seq>\d+)", name)
            if match:
                picked.append((prefix, int(match.group("seq")), name))
                break
    picked.sort(key=lambda item: (item[0], item[1]))
    return [item[2] for item in picked]


def build_image_map(template, activity_photos: list[Path],
                    material_photos: list[Path] | None = None) -> dict:
    """把照片按顺序对到模板占位符：活动照 → 图注_N / 活动图片_N，物资照 → 物资图注_N。

    只映射模板里真实存在的占位符，多出来的照片丢弃（不硬塞到没有图位的地方）。
    返回 {占位符名: 图片路径}，可直接传给 engine.fill.render(images=...)。
    """
    from . import fill as _fill

    names = [raw.strip("{}").strip() for raw in _fill.scan_placeholders(Path(template))]
    activity_keys = _keys_for(ACTIVITY_IMAGE_PREFIXES, names)
    material_keys = _keys_for(MATERIAL_IMAGE_PREFIXES, names)

    images: dict[str, Path] = {}
    for key, photo in zip(activity_keys, [Path(p) for p in activity_photos or []]):
        images[key] = photo
    for key, photo in zip(material_keys, [Path(p) for p in material_photos or []]):
        images[key] = photo
    return images


def pick_material_photos(act_dir: Path, sub: str | None = None,
                         limit: int = 3) -> list[Path]:
    """物资照：优先读取 10-物资照片资料 目录，不足时再从 11-活动照片资料 按关键词补足。"""
    lim = int(limit)
    if lim <= 0:
        return []
    words = ("物资", "水果", "手套", "劳保", "物料", "奖品", "慰问", "实物", "横幅", "矿泉水", "签字笔")
    picked: list[Path] = []
    seen: set[Path] = set()

    # 1. 优先读专用目录 10-物资照片资料（除非调用方显式指定了其他 sub）
    if sub is None:
        mat_dir = Path(act_dir) / MATERIAL_PHOTO_SUBDIR
        if mat_dir.is_dir():
            mat_all = [p for p in mat_dir.rglob("*") if _is_image(p)]
            mat_kw = [p for p in mat_all if any(w in p.name for w in words)]
            mat_other = [p for p in mat_all if p not in set(mat_kw)]
            for p in sorted(mat_kw, key=_rank) + sorted(mat_other, key=_rank):
                if p not in seen:
                    seen.add(p)
                    picked.append(p)
                    if len(picked) >= lim:
                        return picked

    # 2. 兜底/补足：从指定目录或 11-活动照片资料 按物资关键词筛选
    fallback_dir = Path(act_dir) / (sub if sub is not None else PHOTO_SUBDIR)
    if fallback_dir.is_dir():
        kw_photos = [
            p for p in fallback_dir.rglob("*")
            if _is_image(p) and any(w in p.name for w in words) and p not in seen
        ]
        for p in sorted(kw_photos, key=_rank):
            picked.append(p)
            if len(picked) >= lim:
                break
    return picked[:lim]
