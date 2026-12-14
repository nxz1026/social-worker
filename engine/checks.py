#!/usr/bin/env python3
"""归档核对：按模板「活动目录」的 15 项清单核对一个活动目录。

本模块作为轻量门面，负责核对报告拼装、人工审阅（reviews）读写合并与
Markdown 输出；清单规则与磁盘扫描实现见 engine.checks_scan。
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

import yaml

from . import ylock as _ylock
from .checks_scan import (  # noqa: F401  re-export
    ANY_FILE_EXT,
    CHECKLIST,
    CST,
    MEDIA_EXT,
    NA_MARK,
    OTHER_ITEM,
    SCAN_EXTS,
    SIGNED_EXT,
    STATUS_TEXT,
    _NAME_WORDS,
    _NUMBER_RE,
    _all_files_under,
    _content_stats,
    _entries,
    _files_under,
    _item_prefixes,
    _loose_find,
    _match,
    _match_signed_photo,
    _not_applicable,
    _prefixes,
    _rel,
    _rel_label,
    _visible_files_under,
    find_first_file,
)
from .ingest import read_activity_yaml


def check(dir_path: Path) -> dict:
    """核对一个活动目录，返回逐项结果 + 计数 + 是否完整。

    - 找到签字照片/PDF → ok
    - 只有未签字 docx → partial（待补，不算齐也不算完全缺）
    - 没找到 → missing
    - 序号在 activity.yaml 的 not_applicable 里，或命中的条目名含「不适用」→ na
    """
    act_dir = Path(dir_path)
    if not act_dir.is_dir():
        raise FileNotFoundError(f"活动目录不存在：{act_dir}")

    entries = _entries(act_dir)
    na_nos = _not_applicable(act_dir)
    items: list[dict] = []

    for item in CHECKLIST:
        found, detail, match_status = _match(item, entries, act_dir)
        marked = any(NA_MARK in p.name for p in entries
                     if any(p.name.startswith(pre) for pre in _prefixes(item)))
        if item["no"] in na_nos:
            status, detail = "na", "activity.yaml 标记不适用"
        elif marked:
            status, detail = "na", "文件名标注不适用"
        else:
            status = match_status
        entry = {"no": item["no"], "name": item["name"],
                 "status": status, "detail": detail}
        # 命中路径一并带出：自动整理要据此知道文件在哪、该搬去哪
        if found is not None:
            try:
                entry["path"] = found.relative_to(act_dir.resolve()).as_posix()
            except ValueError:
                entry["path"] = found.name
        items.append(entry)

    # 第 15 项没有命中规则，恒为不适用
    items.append({"no": OTHER_ITEM["no"], "name": OTHER_ITEM["name"],
                  "status": "na", "detail": "默认不适用"})

    ok_count = sum(1 for it in items if it["status"] == "ok")
    partial_count = sum(1 for it in items if it["status"] == "partial")
    missing_count = sum(1 for it in items if it["status"] == "missing")
    na_count = sum(1 for it in items if it["status"] == "na")
    return {
        "items": items,
        "ok_count": ok_count,
        "partial_count": partial_count,
        "missing_count": missing_count,
        "na_count": na_count,
        "complete": partial_count == 0 and missing_count == 0,
    }


def read_reviews(act_dir: Path) -> dict[str, dict]:
    """读 activity.yaml 的 reviews 字段，返回 {序号字符串: 记录}。缺失/格式错返回 {}。"""
    try:
        data = read_activity_yaml(act_dir)
    except ValueError:
        return {}
    raw = data.get("reviews")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, dict] = {}
    for key, value in raw.items():
        if isinstance(value, dict):
            out[str(key)] = value
    return out


def merge_review_status(result: dict, reviews: dict) -> dict:
    """把 reviews 合并进 check() 的返回。

    每个 item 增加：
      review: {"reviewed_by":..., "reviewed_at":..., "reviewed_note":...} | None
      signed: bool
    result 顶层增加：
      reviewed_count  —— 已核对项数
      signed_count    —— 已签字项数
      deliverable     —— ok+partial 覆盖全部「必需项」且全部必需项都已核对
    """
    items = list(result.get("items") or [])
    required: list[dict] = []
    reviewed_count = 0
    signed_count = 0
    for item in items:
        rec = reviews.get(str(item.get("no")))
        is_required = item.get("status") != "na"
        if is_required:
            required.append(item)
        if isinstance(rec, dict):
            item["review"] = {
                "reviewed_by": str(rec.get("reviewed_by") or ""),
                "reviewed_at": str(rec.get("reviewed_at") or ""),
                "reviewed_note": str(rec.get("reviewed_note") or ""),
            }
            reviewed_count += 1
            if rec.get("signed"):
                item["signed"] = True
                signed_count += 1
            else:
                item["signed"] = False
        else:
            item["review"] = None
            item["signed"] = False

    # 「签字确认即视为齐备」：用户手工签过字的 partial 项（只有未签字 docx、
    # 缺扫描件），在人工签字后不再卡着活动不完整 —— 但文件本身仍是待上传状态，
    # 单独标 pending_upload 让界面提醒补扫描件（2026-11-23 用户要求）。
    pending_upload = 0
    for it in required:
        # 文件没齐（missing）或只有未签字版（partial），只要人工签过字就归位：
        # 缺的文件本身是待上传状态，不该卡住活动完成度。
        if it.get("status") in ("partial", "missing") and it.get("signed"):
            it["pending_upload"] = True
            pending_upload += 1

    def _effective_status(it: dict) -> str:
        """签字确认过的 missing / partial 等同于 ok（用于完整性与交付判据）。"""
        if it.get("status") in ("partial", "missing") and it.get("signed"):
            return "ok"
        return str(it.get("status") or "")

    # 「可交付」= 所有必需项都齐备（含人工签字确认的）。
    # 原来还要求「每一项都有核对记录」，实测 45 个活动没有一个能满足
    # （最高 10/14）—— 社工不会对缺文件的项逐项点核对，那条要求让
    # deliverable 变成恒为 false 的死规则（2026-11-24 审计发现）。
    #
    # 判据必须与 complete 同源：都用 _effective_status。
    # 曾经这里写成 in ("ok","partial")，把未签字的 partial 也算齐备，
    # 于是出现 complete=False 却 deliverable=True 的自相矛盾。
    reviewed_required = sum(1 for it in required if it.get("review"))
    all_ok = all(_effective_status(it) == "ok" for it in required)
    deliverable = len(required) > 0 and all_ok

    # 物理计数保持 check() 的原值（文件到底在不在）。
    # 曾经把 ok_count/missing_count 直接改成「签字后的有效状态」，后果是
    # 一个物理缺 8 项的活动，因为签字就显示「齐 14 / 缺 0 / 完成」，
    # 对甲方交付判断是失真（2026-11-24 审计发现）。
    # 现在物理与有效分开：*_count 是物理事实，effective_* 才是叠加人工确认后的。
    eff_ok = sum(1 for it in items if _effective_status(it) in ("ok", "partial"))
    eff_partial = sum(1 for it in items
                      if it.get("status") == "partial" and not it.get("signed"))
    eff_missing = sum(1 for it in items
                      if it.get("status") == "missing" and not it.get("signed"))
    result["effective_ok_count"] = eff_ok
    result["effective_partial_count"] = eff_partial
    result["effective_missing_count"] = eff_missing
    # complete 仍按有效状态 —— 「签了字就算完成」是用户明确要的产品语义，
    # 但必须同时能看到 effective_missing_count，不能只剩一个被修饰过的数。
    result["complete"] = eff_partial == 0 and eff_missing == 0
    # 物理缺失但已签字的项数：界面上要能看到「这些其实是空着的」
    result["signed_absent_count"] = sum(
        1 for it in items
        if it.get("status") == "missing" and it.get("signed"))
    result["items"] = items
    result["reviewed_count"] = reviewed_count
    # 必需项的核对数：deliverable 用的就是这个口径，前端展示也用它，
    # 避免前后端两套算法打架（原来前端自己数必需项，会出现
    # 「已核对 13/14」与绿色「可交付」并存的矛盾）。
    result["reviewed_required_count"] = reviewed_required
    result["required_count"] = len(required)
    result["signed_count"] = signed_count
    result["deliverable"] = deliverable
    # 已签字确认但文件还没上传的项数（界面据此提示「待补扫描件」）
    result["pending_upload_count"] = pending_upload
    return result


def _resolve_scan(act_dir: Path, scan: str) -> Path:
    """校验 scan：活动目录内的图片文件，越界/不存在一律 ValueError。"""
    base = Path(act_dir).resolve()
    rel = str(scan or "").strip().replace("\\", "/")
    if not rel or rel.startswith("/") or any(seg == ".." for seg in rel.split("/")):
        raise ValueError(f"扫描件路径非法：{scan}")
    path = (base / rel).resolve()
    if base not in path.parents:
        raise ValueError(f"扫描件必须在活动目录内：{scan}")
    if not path.is_file():
        raise ValueError(f"扫描件不存在：{scan}")
    if path.suffix.lower() not in SCAN_EXTS:
        raise ValueError(
            f"扫描件只能是图片/PDF：{path.suffix.lower() or '无后缀'}")
    return path


def save_review(act_dir: Path, item_no: int, *,
                reviewed_by: str, note: str = "",
                signed: bool = False, scan: str = "",
                clear: bool = False) -> dict:
    """写/清 activity.yaml 的 reviews[序号]，原子写并保留其余字段。

    - item_no 必须在 CHECKLIST 里（含第 15 项），否则 ValueError
    - scan 传了就必须是活动目录内已存在的图片/PDF，否则 ValueError
    - signed=True 不要求 scan（人工点击确认，扫描件后补）
    - clear=True 删掉该序号的记录
    """
    from .ingest import ACTIVITY_YAML

    act = Path(act_dir)
    valid_nos = {item["no"] for item in CHECKLIST} | {OTHER_ITEM["no"]}
    try:
        no = int(item_no)
    except (TypeError, ValueError):
        raise ValueError(f"核对序号非法：{item_no}")
    if no not in valid_nos:
        raise ValueError(f"核对序号超出范围 1-{OTHER_ITEM['no']}：{no}")

    # scan 的校验在锁外先做（只读文件系统，不碰 yaml）
    scan_rel = ""
    if not clear and str(scan or "").strip():
        scan_rel = _resolve_scan(act, scan).relative_to(act.resolve()).as_posix()

    def _mutate(data: dict) -> dict:
        raw = data.get("reviews")
        reviews = {str(k): v for k, v in raw.items()
                   if isinstance(v, dict)} if isinstance(raw, dict) else {}
        if clear:
            reviews.pop(str(no), None)
        else:
            now = datetime.now(CST).isoformat(timespec="seconds")
            record = {
                "reviewed_by": str(reviewed_by or "").strip(),
                "reviewed_at": now,
                "reviewed_note": str(note or "").strip(),
                "signed": bool(signed),
            }
            if signed:
                record["signed_at"] = now
            if scan_rel:
                record["scan"] = scan_rel
            reviews[str(no)] = record
        if reviews:
            data["reviews"] = {k: reviews[k] for k in sorted(reviews, key=int)}
        else:
            data.pop("reviews", None)
        return data

    # 整个「读 yaml → 改 reviews → 写回」在活动锁内完成。
    # 原来无锁 + 固定 .tmp 名：并发写会让后写者整段覆盖 reviews（丢记录），
    # 或撞同一临时文件报 FileNotFoundError（审计 R-02，实测 8 线程只剩 3 条）。
    written = _ylock.update_yaml(act / ACTIVITY_YAML, _mutate, lock_dir=act)
    return (written.get("reviews") or {}).get(str(no), {})


def _cell(text: str) -> str:
    """表格单元格转义：竖线会把 Markdown 表格撑破。"""
    return str(text).replace("|", "\\|")


def to_markdown(result: dict) -> str:
    """核对结果转 Markdown：明细表 + 汇总行，方便直接贴进报告。"""
    lines = [
        "| 序号 | 材料 | 状态 | 说明 |",
        "|---|---|---|---|",
    ]
    for item in result["items"]:
        lines.append("| {} | {} | {} | {} |".format(
            item["no"], _cell(item["name"]),
            STATUS_TEXT.get(item["status"], item["status"]),
            _cell(item["detail"]),
        ))
    verdict = "完整" if result["complete"] else "未完整"
    lines.append("")
    lines.append(f"**汇总**：齐 {result['ok_count']} 项、"
                 f"待补 {result.get('partial_count', 0)} 项、"
                 f"缺 {result['missing_count']} 项、"
                 f"不适用 {result['na_count']} 项；{verdict}")
    return "\n".join(lines) + "\n"


def decide_missing_items(dir_path: Path, result: dict, *, min_confidence: float = 0.8) -> dict:
    """用决策模型对规则判为 missing 的条目做二次判定（是否属于不适用 na）。

    内置 3 层兜底：决策模型失效自动降级主 LLM JSON 模式 → 再失效保留纯规则结果不抛错。
    修改 status 后同步重算 missing_count / na_count / complete。
    """
    missing = [it for it in result.get("items", []) if it.get("status") == "missing"]
    if not missing:
        result.setdefault("decision_meta", {"source": "skipped_no_missing", "fallback": False})
        return result

    from .llm_client import decide

    act_meta: dict = {}
    act_yaml = Path(dir_path) / "activity.yaml"
    _META_KEYS = (
        "name", "type", "category", "date", "location", "budget", "participants", "target",
        "活动名称", "活动类型", "活动时间", "活动地点", "服务对象", "预计人数", "实际人数",
        "预算", "执行社工", "执行社工团队", "status", "code",
    )
    if act_yaml.is_file():
        try:
            loaded = yaml.safe_load(act_yaml.read_text(encoding="utf-8")) or {}
            if isinstance(loaded, dict):
                act_meta = {
                    k: loaded.get(k)
                    for k in _META_KEYS
                    if loaded.get(k) not in (None, "")
                }
        except Exception:
            act_meta = {}

    files = [f.name for f in _visible_files_under(Path(dir_path))]
    state = {
        "activity_dir": Path(dir_path).name,
        "activity_meta": act_meta,
        "existing_files": files[:40],
    }
    questions = {
        f"item_{it['no']}": {
            "type": "choice",
            "instructions": f"结合活动信息与已有文件，归档项「{it['no']:02d}-{it['name']}」是否可判定为不适用(na)？",
            "criteria": {
                "na": "该活动类型/预算/形式无需此项材料，可判定为不适用",
                "missing": "该活动需要此项材料，确实缺失",
            },
        }
        for it in missing
    }
    resp = decide(state, questions, allow_fallback=True)
    answers = resp.get("answers") or {}
    changed = False
    for it in missing:
        ans = answers.get(f"item_{it['no']}") or {}
        try:
            conf = float(ans.get("confidence") or 0)
        except (TypeError, ValueError):
            conf = 0.0
        if ans.get("choice") == "na" and conf >= min_confidence:
            it["status"] = "na"
            reason = str(ans.get("reason") or "").strip()
            suffix = f"：{reason}" if reason else ""
            it["detail"] = f"决策模型判定不适用（置信度 {conf:.2f}{suffix}）"
            changed = True

    if changed:
        items = result.get("items", [])
        result["ok_count"] = sum(1 for x in items if x.get("status") == "ok")
        result["partial_count"] = sum(1 for x in items if x.get("status") == "partial")
        result["missing_count"] = sum(1 for x in items if x.get("status") == "missing")
        result["na_count"] = sum(1 for x in items if x.get("status") == "na")
        result["complete"] = result["missing_count"] == 0 and result["partial_count"] == 0

    result["decision_meta"] = resp.get("_meta") or {"source": "unknown", "fallback": False}
    return result


def precheck_for_review(dir_path: Path, check_result: dict) -> dict:
    """提交督导审阅前的轻量 AI 预审门禁（3 层兜底：决策模型 → 主 LLM → 纯规则）。

    返回 {"verdict": "pass"|"warn", "issues": [...], "decision_meta": {...}}，绝不阻断提交。
    """
    items = check_result.get("items") or []
    missing = [f"{it['no']:02d}-{it['name']}" for it in items if it.get("status") == "missing"]
    partial = [f"{it['no']:02d}-{it['name']}" for it in items if it.get("status") == "partial"]

    rule_issues: list[str] = []
    if missing:
        rule_issues.append(f"仍有 {len(missing)} 项缺失：{'、'.join(missing[:6])}")
    if partial:
        rule_issues.append(f"仍有 {len(partial)} 项待补签字件：{'、'.join(partial[:6])}")

    from .llm_client import decide

    state = {
        "activity_dir": Path(dir_path).name,
        "ok_count": check_result.get("ok_count", 0),
        "partial_items": partial,
        "missing_items": missing,
        "existing_files": [f.name for f in _visible_files_under(Path(dir_path))][:40],
    }
    questions = {
        "ready_for_supervisor": {
            "type": "choice",
            "instructions": "结合活动 15 项核对现状与已有文件，当前材料是否具备提交督导审阅的条件？",
            "criteria": {
                "pass": "核心材料齐备或仅剩次要非必需项，适合提交督导审阅",
                "warn": "缺少关键材料（如计划书/简报/签到表/报销凭证等），建议补齐后再提交",
            },
        }
    }
    resp = decide(state, questions, allow_fallback=True)
    ans = (resp.get("answers") or {}).get("ready_for_supervisor") or {}
    choice = str(ans.get("choice") or "")
    reason = str(ans.get("reason") or "").strip()

    issues = list(rule_issues)
    if choice == "warn" and reason and reason not in issues:
        issues.append(f"AI 预审提示：{reason}")

    verdict = "warn" if (choice == "warn" or bool(rule_issues)) else "pass"
    return {
        "verdict": verdict,
        "issues": issues,
        "decision_meta": resp.get("_meta") or {"source": "rule_fallback", "fallback": True},
    }
