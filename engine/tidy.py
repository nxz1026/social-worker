"""活动目录自动整理：把放错位置 / 命名不规范的材料归位并改名。

判定完全复用 engine.checks 的核对结果，不另起一套规则——
「核对认为应该在哪」就是「整理该搬到哪」。

规则：
1. 根目录 + 规范名（`03-签到表.pdf`）→ 不动
2. 有文件名但对不上序号前缀 → 改名到根目录规范名
3. 放在子目录里（如在 11-活动照片资料/ 里放签到表.pdf）→ 移到根目录并改名
4. 目标名已被占用 → 不覆盖，生成带后缀的新名并提示

只搬/改名，**不动内容**。所有动作先出方案，用户确认后执行。
"""
from __future__ import annotations

import shutil
from pathlib import Path

from . import checks


def _target_name(item: dict, src: Path) -> str:
    """规范文件名：`<首个序号前缀><清单项名><原扩展名>`。

    保留扩展名；不保留原文件名里的活动名等内容（那部分在根目录已由
    序号+项名表达，再加反而乱）。
    """
    prefixes = checks._item_prefixes(item)
    head = prefixes[0] if prefixes else ""
    return f"{head}{item['name']}{src.suffix.lower()}"


# 15 项清单之外的补充编号（报销单 21-、领取表 23~26 等），已规范，不动
_EXTRA_SEQ = {"21-", "22-", "23-", "24-", "25-", "26-", "27-"}


_SET_EXTS = {".jpg", ".jpeg", ".png", ".pdf"}


def _is_part_of_set(src: Path, threshold: int = 2) -> bool:
    """文件是否属于「同目录下有多份同类扫描件」的成套件。

    扫描件（签到表多页、问卷多份）成套归档才有意义，单拆一份出去等于破坏
    原始顺序。判定：同目录下同扩展名的文件 >= threshold 份。
    """
    if src.suffix.lower() not in _SET_EXTS:
        return False
    try:
        peers = [f for f in src.parent.iterdir()
                 if f.is_file() and f.suffix.lower() == src.suffix.lower()
                 and not f.name.startswith(".")]
    except OSError:
        return False
    return len(peers) >= threshold


def _has_valid_ext_seq(src: Path) -> bool:
    """文件名是否已带清单外的合法补充编号。"""
    return any(src.name.startswith(seq) for seq in _EXTRA_SEQ)


def _is_canonical(path: Path, act_dir: Path, item: dict) -> bool:
    """是否已经在规范位置。

    两种都算规范，不该搬：
    1. 在活动根目录且文件名带该项序号（03-签到表.pdf）
    2. 在**该项自己的编号目录**里（03-签到表/…jpg）—— 扫描件多页时放目录里
       是正常做法，文件不需要再带序号
    """
    try:
        rel = path.relative_to(act_dir.resolve())
    except ValueError:
        return False
    prefixes = checks._item_prefixes(item)
    if len(rel.parts) == 1:
        return any(rel.name.startswith(p) for p in prefixes)
    # 在「<序号><项名>/」目录内
    return len(rel.parts) >= 2 and any(rel.parts[0].startswith(p) for p in prefixes)


_DOC_EXTS = {".docx", ".pdf", ".doc"}
_PROTECTED_IMG_PREFIXES = ("03-", "04-", "09-")
_PROTECTED_IMG_KEYWORDS = ("签到", "满意度", "问卷", "监督")
_NOTICE_SCREENSHOT_KEYWORDS = ("截图", "图片", "照片", "海报", "宣传", "微信", "群", "招募", "朋友圈")
_INVOICE_IMG_KEYWORDS = ("发票", "票据", "收据", "电子票", "付款截图", "转账截图", "支付凭证")
_MATERIAL_IMG_KEYWORDS = (
    "物资", "物料", "横幅", "背心", "手套", "礼品", "奖品",
    "采购", "提示卡", "宣传单", "易拉宝", "展板", "条幅", "实物",
)
_EVIDENCE_IMG_KEYWORDS = (
    "通知", "截图", "微信", "群", "海报", "宣传", "招募", "公告",
    "佐证", "证明", "资质", "名册", "报名", "电话记录", "朋友圈", "推文", "kt板",
)


def _resolve_item_dir(act_dir: Path, item: dict) -> str:
    """优先复用活动内已存在的同前缀子目录（如 10-物资照片资料/），不存在则回退规范名。"""
    prefixes = checks._item_prefixes(item)
    if not prefixes:
        return item["name"]
    act_path = Path(act_dir)
    if act_path.is_dir():
        for entry in sorted(act_path.iterdir(), key=lambda x: x.name):
            if not entry.is_dir() or entry.name.startswith(".") or entry.name.startswith("_"):
                continue
            if any(entry.name.startswith(pre) for pre in prefixes):
                return entry.name
    return f"{prefixes[0]}{item['name']}"


def _unique_target_rel(act_dir: Path, folder_name: str, filename: str, taken: set[str]) -> str:
    """为搬入子目录的文件避让重名冲突，必要时追加 -2/-3 后缀。"""
    rel = f"{folder_name}/{filename}"
    if rel not in taken and not (act_dir / rel).exists():
        return rel
    p = Path(filename)
    stem, suffix = p.stem, p.suffix
    n = 2
    while True:
        cand = f"{folder_name}/{stem}-{n}{suffix}"
        if cand not in taken and not (act_dir / cand).exists():
            return cand
        n += 1


def _collect_loose_into_dir(act_dir: Path, item: dict) -> list[dict]:
    """把根目录里以该项序号前缀开头的散落文件，归到对应编号目录下。

    只针对目录类项（kind 以 dir_ 开头）。返回 actions 列表。
    文件名保持原样搬进目录，不改名 —— 用户上传时已经带了序号。
    """
    kind = str(item.get("kind") or "")
    if not kind.startswith("dir_"):
        return []
    prefixes = checks._item_prefixes(item)
    if not prefixes:
        return []
    folder_name = _resolve_item_dir(act_dir, item)
    folder = Path(act_dir) / folder_name
    if folder.exists() and not folder.is_dir():
        return []
    out: list[dict] = []
    for path in sorted(Path(act_dir).iterdir()):
        if not path.is_file() or path.name.startswith(".") or path.name.startswith("_"):
            continue
        if path.suffix.lower() in (".md", ".markdown"):
            continue
        if not any(path.name.startswith(p) for p in prefixes):
            continue
        if path.suffix.lower() not in checks.ANY_FILE_EXT:
            continue
        out.append({
            "item": item["no"], "item_name": item["name"],
            "from": path.name,
            "to": f"{folder_name}/{path.name}",
            "kind": "file_into_dir",
            "reason": f"散在活动根目录，应归到 {folder_name}/",
        })
    return out


def classify_upload_subdir(act_dir: Path, filename: str) -> str:
    """为单文件上传判定目标子目录（优先复用已有编号目录；非图片或签字/补充编号主件返回空串留根目录）。"""
    path = Path(filename)
    if path.suffix.lower() not in checks.MEDIA_EXT:
        return ""
    name = path.name
    if name.startswith(".") or name.startswith("_"):
        return ""
    low = name.lower()
    if _has_valid_ext_seq(path):
        return ""
    if name.startswith(_PROTECTED_IMG_PREFIXES) or any(kw in low for kw in _PROTECTED_IMG_KEYWORDS):
        return ""

    act_path = Path(act_dir)
    has_notice_doc = act_path.is_dir() and any(
        p.is_file() and p.name.startswith("02-") and p.suffix.lower() in _DOC_EXTS
        for p in act_path.iterdir()
    )
    if name.startswith("02-") and not has_notice_doc and not any(kw in low for kw in _NOTICE_SCREENSHOT_KEYWORDS):
        return ""

    target_no: int | None = None
    if any(kw in low for kw in _INVOICE_IMG_KEYWORDS):
        target_no = 12
    elif any(kw in low for kw in _MATERIAL_IMG_KEYWORDS):
        target_no = 10
    elif name.startswith("02-") or any(kw in low for kw in _EVIDENCE_IMG_KEYWORDS):
        target_no = 13
    elif not (len(name) >= 3 and name[:2].isdigit() and name[2] == "-"):
        target_no = 11

    if target_no is None:
        return ""
    item = next((it for it in checks.CHECKLIST if it["no"] == target_no), None)
    if item is None:
        return ""
    folder_name = _resolve_item_dir(act_path, item)
    folder = act_path / folder_name
    if folder.exists() and not folder.is_dir():
        return ""
    return folder_name


def _classify_loose_images(
    act_dir: Path,
    already_planned: set[str],
    taken: set[str],
) -> list[dict]:
    """将活动根目录散落的图片按语义归类到对应编号目录（发票/物资/其他佐证/活动照片）。"""
    item_map = {it["no"]: it for it in checks.CHECKLIST}
    has_notice_doc = any(
        p.is_file()
        and p.name.startswith("02-")
        and p.suffix.lower() in _DOC_EXTS
        for p in act_dir.iterdir()
    )

    actions: list[dict] = []
    for path in sorted(act_dir.iterdir(), key=lambda x: x.name):
        if not path.is_file() or path.name.startswith(".") or path.name.startswith("_"):
            continue
        if path.name in already_planned:
            continue
        if path.suffix.lower() not in checks.MEDIA_EXT:
            continue

        name = path.name
        low = name.lower()

        # 保护 1：带补充编号前缀的图片（如 25-物资领取表（签字）.jpg）
        if _has_valid_ext_seq(path):
            continue
        # 保护 2：签字类主件图片（03-/04-/09- 或含签到/满意度/问卷/监督）
        if name.startswith(_PROTECTED_IMG_PREFIXES) or any(kw in low for kw in _PROTECTED_IMG_KEYWORDS):
            continue
        # 保护 3：02- 开头但根目录无任何通知文档且不含截图/宣传词时，视为唯一通知主件保留
        if name.startswith("02-") and not has_notice_doc and not any(kw in low for kw in _NOTICE_SCREENSHOT_KEYWORDS):
            continue

        target_no: int | None = None
        reason = ""
        if any(kw in low for kw in _INVOICE_IMG_KEYWORDS):
            target_no = 12
            reason = "散落发票/票据图片，归入"
        elif any(kw in low for kw in _MATERIAL_IMG_KEYWORDS):
            target_no = 10
            reason = "散落物资/物料照片，归入"
        elif name.startswith("02-") or any(kw in low for kw in _EVIDENCE_IMG_KEYWORDS):
            target_no = 13
            reason = "散落通知截图/宣传海报/佐证图片，归入"
        elif not (len(name) >= 3 and name[:2].isdigit() and name[2] == "-"):
            target_no = 11
            reason = "散落活动现场照片，归入"

        if target_no is None or target_no not in item_map:
            continue
        item = item_map[target_no]
        folder_name = _resolve_item_dir(act_dir, item)
        folder = act_dir / folder_name
        if folder.exists() and not folder.is_dir():
            continue
        dst_rel = _unique_target_rel(act_dir, folder_name, name, taken)
        taken.add(dst_rel)
        already_planned.add(name)
        actions.append({
            "item": item["no"],
            "item_name": item["name"],
            "from": name,
            "to": dst_rel,
            "kind": "file_into_dir",
            "reason": f"{reason} {folder_name}/",
        })
    return actions


def plan(act_dir: Path) -> dict:
    """给一个活动目录出整理方案。

    返回 {"actions": [...], "skipped": [...]}：
      actions 每项 {item, item_name, from, to, reason}
      from/to 都是相对活动目录的 posix 路径
    """
    act_dir = Path(act_dir).resolve()
    result = checks.check(act_dir)
    actions: list[dict] = []
    skipped: list[dict] = []
    taken: set[str] = set()

    for got in result["items"]:
        item = next((c for c in checks.CHECKLIST if c["no"] == got["no"]), None)
        if item is None:
            continue
        # 目录类项：无论判定是 ok 还是 missing，根目录里散着的同序号前缀文件
        # 都该收进目录（实测：已存在 13-其他佐证/ 时又传了新的 13-xxx.pdf，
        #  核对判 ok，但散文件躺在根目录里没人管）
        loose = _collect_loose_into_dir(act_dir, item)
        if loose:
            actions.extend(loose)
        rel = got.get("path")
        if not rel:
            continue
        src = (act_dir / rel)
        if got["status"] not in ("ok", "partial"):
            continue
        if src.is_dir():
            # 目录类：只处理「名字不符合 序号 开头」的目录，不搬内容
            prefixes = checks._item_prefixes(item)
            if src.parent == act_dir and any(src.name.startswith(p) for p in prefixes):
                continue
            dst_name = _target_name(item, src)
            actions.append({
                "item": item["no"], "item_name": item["name"],
                "from": rel, "to": dst_name, "kind": "dir",
                "reason": f"目录名不是 {prefixes[0] if prefixes else ''} 开头",
            })
            continue
        if _is_canonical(src, act_dir, item):
            continue
        # 已经带「清单范围之外」的规范序号（21-报销单、25-物资领取表…）就别动：
        # 它们是补充编号，本身就是对的。只整理真正没编号或编号不匹配的。
        if _has_valid_ext_seq(src):
            skipped.append({"item": item["no"], "from": rel,
                            "reason": f"已带补充编号 {src.name[:3]}，保持原样"})
            continue
        # 成套件不拆：文件在别的目录里，且该目录还有同类扫描件时，
        # 单独搬一份出去会把整套拆散（实测 04-满意度调查表资料/ 有 10 份问卷，
        # 原逻辑只搬第 7 份到根目录，其余 9 份留在原地）。
        if src.parent != act_dir and _is_part_of_set(src):
            skipped.append({"item": item["no"], "from": rel,
                            "reason": "成套扫描件的一部分，整体保持原样"})
            continue
        # 根目录散落图片若仅被目录类项（10/11/12/13）的宽松关键词命中，
        # 统一交给 _classify_loose_images 按语义归入对应文件夹，避免被改名留在根目录
        if (
            src.parent == act_dir
            and src.suffix.lower() in checks.MEDIA_EXT
            and str(item.get("kind") or "").startswith("dir_")
        ):
            continue
        dst_name = _target_name(item, src)
        if dst_name in taken or (act_dir / dst_name).exists():
            stem, suffix = dst_name.rsplit(".", 1) if "." in dst_name else (dst_name, "")
            n = 2
            while f"{stem}-{n}.{suffix}" in taken or (act_dir / f"{stem}-{n}.{suffix}").exists():
                n += 1
            dst_name = f"{stem}-{n}.{suffix}" if suffix else f"{stem}-{n}"
            reason = "目标名已被占用，改用带序号的新名"
        else:
            reason = ("在子目录里" if src.parent != act_dir
                      else "缺序号前缀")
        taken.add(dst_name)
        actions.append({
            "item": item["no"], "item_name": item["name"],
            "from": rel, "to": dst_name, "kind": "file", "reason": reason,
        })

    # 散落图片智能归类（如 02-活动通知-截图*.jpg → 13-其他佐证/，复用已有同前缀目录）
    already_planned = {a["from"] for a in actions}
    taken.update(a["to"] for a in actions)
    actions.extend(_classify_loose_images(act_dir, already_planned, taken))

    # 同名 .md 骨架跟着搬/改名
    for act in actions:
        src = act_dir / act["from"]
        md = src.with_suffix(".md")
        if act["kind"] == "file" and md.is_file() and md.parent == src.parent:
            md_to = str(Path(act["to"]).with_suffix(".md"))
            if not (act_dir / md_to).exists():
                act["md_from"] = md.relative_to(act_dir).as_posix()
                act["md_to"] = md_to

    return {"actions": actions, "skipped": skipped, "dir": act_dir.name}


def apply(act_dir: Path, actions: list[dict]) -> dict:
    """执行方案。逐条搬，失败即停并回报已完成的部分（不做回滚，
    因为 mv 是原子的、且都在活动目录内）。"""
    act_dir = Path(act_dir).resolve()
    done: list[dict] = []
    errors: list[dict] = []
    for act in actions:
        if not isinstance(act, dict) or not isinstance(act.get("from"), str) or not isinstance(act.get("to"), str):
            raise ValueError(f"非法整理动作：{act!r}（必须是含 from/to 字符串的对象）")
        src = act_dir / act["from"]
        dst = act_dir / act["to"]
        try:
            if src.is_dir():
                if dst.exists():
                    raise FileExistsError(f"目标已存在：{act['to']}")
                shutil.move(str(src), str(dst))
            else:
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    raise FileExistsError(f"目标已存在：{act['to']}")
                shutil.move(str(src), str(dst))
            if act.get("md_from"):
                md_src = act_dir / act["md_from"]
                md_dst = act_dir / act["md_to"]
                if md_src.is_file() and not md_dst.exists():
                    shutil.move(str(md_src), str(md_dst))
            done.append(act)
        except Exception as exc:                      # noqa: BLE001
            errors.append({"from": act.get("from"), "error": str(exc)})
    return {"moved": len(done), "errors": errors, "actions": done}
