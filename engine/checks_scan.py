#!/usr/bin/env python3
"""归档核对规则与磁盘扫描：清单常量、文件/目录匹配、内容校验。"""
from __future__ import annotations

import re
from datetime import timedelta, timezone
from pathlib import Path

from .ingest import read_activity_yaml

CHECKLIST = [
    {"no": 1, "name": "活动计划", "prefix": "01-", "kind": "file"},
    {"no": 2, "name": "活动通知", "prefix": "02-", "kind": "file"},
    {"no": 3, "name": "签到表",   "prefix": "03-", "kind": "signed_photo"},
    # 满意度测评要等满意度调查 PDF 上传后再统计填分，空表是正常的中间态，
    # 但不能算齐备 —— 走 file_with_numbers（至少 1 个数值单元格才算统计过）
    {"no": 4, "name": "满意度测评汇总表", "prefix": "05-", "kind": "file_with_numbers"},
    {"no": 5, "name": "总结报告", "prefix": "06-", "kind": "file"},
    {"no": 6, "name": "简报",     "prefix": "07-", "kind": "file"},
    # 决算表必须有真实金额与数量：测试时自动生成但没填数据的副本会残留
    # {{物品名称_1}} 占位符，这种不能算齐备（2026-11-24 实测踩到）
    {"no": 7, "name": "决算表",   "prefix": "08-", "kind": "file_with_numbers"},
    {"no": 8, "name": "监督记录表", "prefix": "09-", "kind": "signed_photo"},
    {"no": 9, "name": "报销单",   "prefixes": ["09-", "21-"], "kind": "xlsx"},
    {"no": 10, "name": "物资照片", "prefix": "10-", "kind": "dir_with_media"},
    {"no": 11, "name": "活动照片", "prefix": "11-", "kind": "dir_with_media"},
    {"no": 12, "name": "发票照片", "prefix": "12-", "kind": "dir_with_file"},
    {"no": 13, "name": "其他佐证", "prefix": "13-", "kind": "dir_nonempty"},
    {"no": 14, "name": "满意度测评表", "prefix": "04-", "kind": "signed_photo"},
]

# 第 15 项「其他」：没有命中规则，恒为不适用
OTHER_ITEM = {"no": 15, "name": "其他"}

# 清单项 → 可能的文件名词根。带序号前缀是规范写法（01-计划书.docx），
# 但 Web 界面按模板原名生成的是「计划书.docx」，真实活动目录里两种并存，
# 且前缀后还可能带活动名（01-20261105xx活动计划书.docx）。
# 所以查找顺序是：先按 前缀+关键词 精确找，再退到「无前缀的关键词」。
# 注意：键必须与 CHECKLIST 的 name 完全一致，否则 _loose_find 查不到词根
# （2026-11-24 实测：缺「签到表」，导致误传位置的签到表被判 missing）。
_NAME_WORDS = {
    "活动计划": ("计划书", "活动计划"),
    "活动通知": ("活动通知", "通知"),
    "签到表": ("签到表", "签到"),
    "满意度测评汇总表": ("满意度测评汇总表", "满意度"),
    "总结报告": ("总结报告",),
    "简报": ("简报",),
    "决算表": ("决算表",),
    "监督记录表": ("监督记录", "监督"),
    "报销单": ("报销单",),
    # 「物资照片」要的是实物照片。原来词根写 ("物资","物品","领取表")，
    # 结果 25-物资领取表.docx、23-劳务领取表.docx 都被认成「物资照片齐备」——
    # 那是文档不是照片（2026-11-24 审计 #7）。只保留能指向照片/图片的词。
    "物资照片": ("物资照片", "物资实物", "物资图"),
    "活动照片": ("照片", "图片"),
    "发票照片": ("发票",),
    "其他佐证": ("佐证", "证明", "资质"),
    "满意度测评表": ("满意度",),
    # 项目级资料用（不在 15 项内，但 loose_find 可能被复用）
    "物资领取表": ("物资领取",),
    "劳务领取表": ("劳务领取",),
}

MEDIA_EXT = {".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp"}
# 签字件只认拍照 / 扫描常见格式；gif/webp 不作为签字依据
SIGNED_EXT = {".jpg", ".jpeg", ".png", ".pdf"}
ANY_FILE_EXT = MEDIA_EXT | {".pdf", ".docx", ".xlsx", ".doc", ".txt", ".md", ".7z", ".zip"}

# 文件名 / 目录名里出现这个词，视为该项不适用
NA_MARK = "不适用"

STATUS_TEXT = {"ok": "齐", "partial": "待补", "missing": "缺", "na": "不适用"}

# 核对记录时间统一用东八区（与 activity.yaml 的 imported_at 一致）
CST = timezone(timedelta(hours=8))

# activity.yaml 里签字扫描件允许的后缀（与 SIGNED_EXT 对齐）
SCAN_EXTS = SIGNED_EXT | MEDIA_EXT

_NUMBER_RE = re.compile(r"[\d,]+(?:\.\d+)?")


def _item_prefixes(item: dict) -> tuple[str, ...]:
    """清单项的文件名序号前缀（可能多个，也可能是空）。"""
    pre = item.get("prefixes")
    if pre:
        return tuple(str(x) for x in pre)
    one = item.get("prefix")
    return (str(one),) if one else ()


def find_first_file(act_dir: Path, item_name: str,
                    exts: tuple[str, ...] = (".docx",)) -> Path | None:
    """活动目录里按清单项找第一个文件，兼容三种真实命名。

    1. `01-计划书-xx.docx`（规范：序号前缀 + 关键词 + 活动名）
    2. `01-20261105xx活动计划书.docx`（前缀 + 日期活动名 + 关键词）
    3. `计划书.docx`（Web 按模板原名生成，无前缀）

    找不到返回 None。多个命中取字典序第一个（与原有行为一致）。
    """
    act = Path(act_dir)
    if not act.is_dir():
        return None
    item = next((it for it in CHECKLIST if it.get("name") == item_name), None)
    if item is None:
        return None
    words = _NAME_WORDS.get(item_name, (item_name,))
    prefixes = _item_prefixes(item)

    def _pick(patterns: list[str]) -> Path | None:
        hits: list[Path] = []
        for pat in patterns:
            for ext in exts:
                hits.extend(act.glob(f"{pat}*{ext}" if pat.endswith("-") else f"{pat}*{ext}"))
        hits = sorted({p for p in hits if p.is_file()})
        return hits[0] if hits else None

    # 1) 前缀 + 关键词（01-计划书*、06-总结报告*、08-决算表*）
    for pre in prefixes:
        for w in words:
            hit = _pick([f"{pre}{w}"])
            if hit:
                return hit
    # 2) 前缀 + 任意（01-20261105xx活动计划书 —— 关键词在前缀之后）
    for pre in prefixes:
        hit = _pick([pre])
        if hit:
            return hit
    # 3) 无前缀（计划书.docx）
    for w in words:
        hit = _pick([w])
        if hit:
            return hit
    return None


def _prefixes(item: dict) -> list[str]:
    """一项可能有多个编号（报销单 09-/21-）。"""
    return list(item.get("prefixes") or [item["prefix"]])


def _entries(dir_path: Path) -> list[Path]:
    """活动目录下的一级条目，跳过隐藏文件，按名字排序保证结果稳定。"""
    return sorted(
        (p for p in dir_path.iterdir() if not p.name.startswith(".")),
        key=lambda p: p.name,
    )


def _files_under(directory: Path, exts: set[str]) -> list[Path]:
    """递归取目录下指定后缀的文件；后缀比较不区分大小写。"""
    return [p for p in directory.rglob("*")
            if p.is_file() and p.suffix.lower() in exts]


def _all_files_under(directory: Path) -> list[Path]:
    """递归取目录下所有文件（判断「非空」用，不限后缀）。"""
    return [p for p in directory.rglob("*") if p.is_file()]


def _visible_files_under(directory: Path) -> list[Path]:
    """递归取目录下所有文件，跳过 .trash 等隐藏目录里的内容。"""
    out: list[Path] = []
    for path in directory.rglob("*"):
        if not path.is_file():
            continue
        rel_parts = path.relative_to(directory).parts
        if any(part.startswith(".") for part in rel_parts):
            continue
        out.append(path)
    return out


def _rel(path: Path, act_dir: Path) -> str:
    """报告里用相对活动目录的路径，便于直接定位。"""
    try:
        return path.relative_to(act_dir).as_posix()
    except ValueError:
        return path.name


def _rel_label(path: Path, act_dir: Path) -> str:
    """相对活动目录的路径标签，用于「位置不规范」提示。"""
    try:
        return path.relative_to(act_dir.resolve()).as_posix()
    except ValueError:
        return path.name


def _loose_find(item: dict, act_dir: Path,
                kinds: tuple[str, ...]) -> list[Path]:
    """规范位置没找到时的兜底：全目录按关键词找，不限位置。

    用户会把材料传到别的目录里（实测 2026-11-24：签到表.pdf 和
    物品领取表.pdf 都被放进 11-活动照片资料/），按「根目录+序号前缀」
    硬判就会误报缺失。这里放宽到「只要在活动目录里、名对得上就算」，
    但结果带「位置不规范」标记，提醒归档结构该整理。
    """
    words = _NAME_WORDS.get(item["name"], ())
    if not words:
        return []
    # .md 不是原始材料（旧版由 docx 转出的 Obsidian 骨架，2026-12-04 已停用），绝不能当凭证
    skip = {".md", ".markdown"}
    item_name = str(item["name"])
    out: list[Path] = []
    for path in _visible_files_under(act_dir):
        suffix = path.suffix.lower()
        if suffix not in kinds or suffix in skip:
            continue
        # 「序号-项名.docx」这种是有人把模板另存了一份，不是实拍材料。
        # 只拦这种格式，不能拦「签到表.pdf」——那是真扫描件。
        if path.stem.startswith(tuple(_item_prefixes(item))) \
                and item_name in path.stem:
            continue
        if any(w in path.name for w in words):
            out.append(path)
    # 原始材料优先：去掉 .md 后可能剩下多个，按「非 .md > .md」排序
    return out


def _match_signed_photo(item: dict, act_dir: Path,
                        entries: list[Path]) -> tuple[Path | None, str, str]:
    """签字类材料：照片/PDF 算齐，只有未签字 docx 算待补（partial）。

    第 14 项（满意度测评表）规则不同：04- 目录外的 docx 不算；
    照片/PDF 只要文件名含「满意度」或位于 04- 目录下即可。
    其余（03- 签到表、09- 监督记录表）按前缀取目录或文件。
    """
    signed: list[Path] = []
    unsigned: list[Path] = []

    if item["no"] == 14:
        files = _visible_files_under(act_dir)
        for path in files:
            name_ok = "满意度" in path.name
            dir_ok = any(part.startswith("04-")
                         for part in path.relative_to(act_dir).parts[:-1])
            if not (name_ok or dir_ok):
                continue
            suffix = path.suffix.lower()
            if suffix in SIGNED_EXT:
                signed.append(path)
            elif suffix == ".docx":
                unsigned.append(path)
    else:
        prefixes = _prefixes(item)
        for hit in entries:
            if not any(hit.name.startswith(pre) for pre in prefixes):
                continue
            if hit.is_dir():
                for path in _visible_files_under(hit):
                    suffix = path.suffix.lower()
                    if suffix in SIGNED_EXT:
                        signed.append(path)
                    elif suffix == ".docx":
                        unsigned.append(path)
            elif hit.is_file():
                suffix = hit.suffix.lower()
                if suffix in SIGNED_EXT:
                    signed.append(hit)
                elif suffix == ".docx":
                    unsigned.append(hit)

    if signed:
        return signed[0], f"命中签字扫描件 {_rel(signed[0], act_dir)}", "ok"

    if unsigned:
        name = _rel(unsigned[0], act_dir)
        if item["no"] == 8:
            return None, f"仅有未签字 docx：{name}，缺签字扫描件", "partial"
        return None, f"有 {name}，缺签字扫描件", "partial"

    # 规范位置没找到：放宽到全目录按关键词找（用户常把扫描件误传进别的目录）
    loose_signed = _loose_find(item, act_dir, SIGNED_EXT)
    if loose_signed:
        return (loose_signed[0],
                f"命中 {_rel_label(loose_signed[0], act_dir)}"
                f"（位置不规范，建议改名 {_prefixes(item)[0]}{item['name']}）", "ok")

    if item["no"] == 14:
        return None, "未找到含「满意度」的签字照片/PDF", "missing"
    return None, f"未找到 {'/'.join(_prefixes(item))} 开头的签字照片/PDF", "missing"


def _content_stats(path: Path) -> tuple[int, int]:
    """返回 (残留占位符数, 纯数字单元格数)。读不了返回 (-1, -1)。

    用于「文件存在不等于内容填了」的场景：决算表残留 {{物品名称_1}} 说明
    是空模板副本；满意度测评全空说明还没统计。
    """
    suffix = path.suffix.lower()
    try:
        if suffix == ".docx":
            from docx import Document
            doc = Document(str(path))
            placeholder = numbers = 0
            for table in doc.tables:
                for row in table.rows:
                    for cell in row.cells:
                        text = cell.text.strip()
                        if "{{" in text:
                            placeholder += 1
                        elif _NUMBER_RE.fullmatch(text):
                            numbers += 1
            for para in doc.paragraphs:
                if "{{" in para.text:
                    placeholder += 1
            return placeholder, numbers
        if suffix == ".xlsx":
            import openpyxl
            wb = openpyxl.load_workbook(str(path), data_only=True)
            placeholder = numbers = 0
            for ws in wb.worksheets:
                for row in ws.iter_rows():
                    for cell in row:
                        val = cell.value
                        if isinstance(val, str):
                            if "{{" in val:
                                placeholder += 1
                            elif _NUMBER_RE.fullmatch(val.strip()):
                                numbers += 1
                        elif isinstance(val, (int, float)):
                            numbers += 1
            wb.close()
            return placeholder, numbers
    except Exception:
        return -1, -1
    return -1, -1


def _match(item: dict, entries: list[Path],
           act_dir: Path) -> tuple[Path | None, str, str]:
    """按 kind 判定一项是否命中，返回 (命中的路径, 说明, 状态)。

    命中的路径为 None 表示没找到；状态是 ok / partial / missing，
    说明文字直接进报告的「说明」列。na 由 check() 统一覆盖。
    """
    prefixes = _prefixes(item)
    kind = item.get("kind")
    hits = [p for p in entries if any(p.name.startswith(pre) for pre in prefixes)]

    if kind == "signed_photo":
        return _match_signed_photo(item, act_dir, entries)

    if kind == "file":
        def _file_rank(p: Path) -> tuple[int, str]:
            ext = p.suffix.lower()
            if ext in (".docx", ".pdf", ".doc", ".xlsx", ".xls"):
                return (0, p.name)
            if ext in (".md", ".markdown"):
                return (2, p.name)
            return (1, p.name)

        found = sorted((p for p in hits if p.is_file()), key=_file_rank)
        if found:
            return found[0], f"命中 {found[0].name}", "ok"
        loose = _loose_find(item, act_dir, ANY_FILE_EXT)
        if loose:
            return (loose[0], f"命中 {_rel_label(loose[0], act_dir)}"
                              f"（位置不规范，建议放活动根目录）", "ok")
        return None, f"未找到 {'/'.join(prefixes)} 开头的文件", "missing"

    if kind == "file_with_numbers":
        # 文件在，但要看内容填没填 —— 只认根目录命中优先，其次宽松兜底
        candidates = [p for p in hits if p.is_file()]
        if not candidates:
            candidates = _loose_find(item, act_dir, ANY_FILE_EXT)
        if not candidates:
            return None, f"未找到 {'/'.join(prefixes)} 开头的文件", "missing"
        target = candidates[0]
        placeholder, numbers = _content_stats(target)
        if placeholder < 0:
            return target, f"命中 {target.name}（无法解析内容，按已填处理）", "ok"
        if placeholder > 0:
            return (target,
                    f"{target.name} 仍是空模板（残留 {placeholder} 个占位符，需填数据）",
                    "partial")
        if numbers == 0:
            return (target,
                    f"{target.name} 还没有数值内容（待填/待统计）", "partial")
        return target, f"命中 {target.name}（{numbers} 项数据）", "ok"

    if kind in ("xlsx", "docx"):
        suffix = "." + kind
        found = [p for p in hits if p.is_file() and p.suffix.lower() == suffix]
        if found:
            return found[0], f"命中 {found[0].name}", "ok"
        loose = _loose_find(item, act_dir, (suffix,))
        if loose:
            return (loose[0], f"命中 {_rel_label(loose[0], act_dir)}"
                              f"（位置不规范，建议放活动根目录）", "ok")
        return None, f"未找到 {'/'.join(prefixes)} 开头的 {suffix} 文件", "missing"

    if kind == "dir_or_file":
        if hits:
            first = hits[0]
            name = first.name + ("/" if first.is_dir() else "")
            return first, f"命中 {name}", "ok"
        return None, f"未找到 {'/'.join(prefixes)} 开头的目录或文件", "missing"

    # 以下三种都要求是目录
    dirs = [p for p in hits if p.is_dir()]
    if not dirs:
        # 兜底：用户可能没建 10-/12-/13- 目录，而是把材料散放在别处
        # （2026-11-24：物品领取表.pdf 被放进 11-活动照片资料/）
        # 照片类只认图片扩展名，否则「物资领取表.docx」会被认成「物资照片」。
        kind_exts = (MEDIA_EXT if kind == "dir_with_media" else ANY_FILE_EXT)
        loose = _loose_find(item, act_dir, kind_exts)
        if loose:
            return (loose[0], f"命中 {_rel_label(loose[0], act_dir)}"
                              f"（未建 {prefixes[0]} 目录，建议按项建目录归档）", "ok")
        return None, f"未找到 {'/'.join(prefixes)} 开头的目录", "missing"

    if kind == "dir_with_media":
        for directory in dirs:
            media = _files_under(directory, MEDIA_EXT)
            if media:
                return directory, f"命中 {directory.name}/（{len(media)} 个图片）", "ok"
        return None, f"{dirs[0].name}/ 里没有图片", "missing"

    if kind == "dir_with_file":
        for directory in dirs:
            files = _files_under(directory, ANY_FILE_EXT)
            if files:
                return directory, f"命中 {directory.name}/（{len(files)} 个文件）", "ok"
        return None, f"{dirs[0].name}/ 里没有 pdf 或图片", "missing"

    if kind == "dir_nonempty":
        for directory in dirs:
            files = _all_files_under(directory)
            if files:
                return directory, f"命中 {directory.name}/（{len(files)} 个文件）", "ok"
        return None, f"{dirs[0].name}/ 是空目录", "missing"

    raise ValueError(f"未知的核对类型：{kind}")


def _not_applicable(act_dir: Path) -> set[int]:
    """读 activity.yaml 的 not_applicable，返回序号集合；读不了按空集处理。"""
    try:
        data = read_activity_yaml(act_dir)
    except ValueError:
        # yaml 坏了不该阻断核对，按「没有标记」继续
        return set()
    raw = data.get("not_applicable")
    if not isinstance(raw, (list, tuple)):
        return set()
    out: set[int] = set()
    for value in raw:
        try:
            out.add(int(value))
        except (TypeError, ValueError):
            continue
    return out
