"""活动资料事实解析公共模块（供满意度汇总、发票明细等引擎复用）。

从早期 CLI 脚本 gen_brief.py / gen_summary.py 抽离而来，避免 engine/ 反向依赖 scripts/。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from engine import markdown, projects

SUMMARY_FACT_KEYS = (
    "活动名称", "活动时间", "活动地点", "服务对象", "预计人数", "实际人数",
    "项目社工", "项目负责人", "项目名称", "问题现状", "需求来源", "回应思路",
    "活动目的", "活动目标", "环节", "预计困难", "决算金额", "预算金额",
    "满意度得分", "问卷份数", "照片数量",
)
SUMMARY_OPTIONAL_KEYS = ("满意度得分", "问卷份数", "照片数量")
PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".heic"}


def resolve_activity(raw: str) -> Path | None:
    """把命令行/简写参数解析成活动目录：绝对/相对路径，或「项目名/活动名」。"""
    path = Path(raw)
    if path.is_dir():
        return path

    root = Path(projects.PROJECTS_ROOT)
    parts = list(path.parts)
    candidates = [root / path]
    if len(parts) == 2:
        candidates.append(root / parts[0] / "活动" / parts[1])
    elif len(parts) == 3 and parts[1] == "活动":
        candidates.append(root / parts[0] / "活动" / parts[2])
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return None


def project_name(act_dir: Path) -> str:
    """活动目录 → 项目目录名（<项目>/活动/<活动> 的上两级）。"""
    return act_dir.parent.parent.name if act_dir.parent.name == "活动" else ""


def _first_docx(act_dir: Path, item_name: str) -> Path | None:
    from engine import checks as _checks
    return _checks.find_first_file(act_dir, item_name)


def _to_md(path: Path | None) -> str:
    if path is None:
        return ""
    try:
        return markdown.docx_to_md(path)
    except RuntimeError as exc:
        print(f"警告：{path.name} 转文本失败：{exc}", file=sys.stderr)
        return ""


def _grab(md: str, *labels: str) -> str:
    for label in labels:
        match = re.search(rf"^[ \t]*{re.escape(label)}[ \t]*[：:][ \t]*(.+)$", md, re.M)
        if match:
            return match.group(1).strip()
    return ""


def _line_after(md: str, title: str) -> str:
    lines = md.splitlines()
    for index, line in enumerate(lines):
        if line.strip() == title:
            for following in lines[index + 1:]:
                if following.strip():
                    return following.strip()
            return ""
    return ""


def _clean_item(text: str) -> str:
    return re.sub(r"[；;。]+$", "", text.strip()).strip()


def _parse_goals(md: str) -> list[str]:
    lines = md.splitlines()
    start = next((i for i, line in enumerate(lines) if line.strip() == "活动目标"), None)
    if start is None:
        return []
    goals: list[str] = []
    for line in lines[start + 1:]:
        text = line.strip()
        if not text:
            continue
        match = re.match(r"^[①-⑳]\s*(.+)$", text)
        if match:
            goals.append(_clean_item(match.group(1)))
        else:
            break
    return goals


def _parse_steps(md: str) -> list[str]:
    lines = md.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("| 阶段")), None)
    if start is None:
        return []
    steps: list[str] = []
    for line in lines[start + 1:]:
        if not line.startswith("|"):
            break
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 3 or all(set(cell) <= {"-", " "} for cell in cells):
            continue
        content = re.sub(r"<br\s*/?>", "", cells[2]).strip()
        if content:
            steps.append(_clean_item(content))
    return steps


def _parse_actual_count(md: str) -> int | None:
    match = re.search(r"\|\s*人\s*数\s*\|\s*(\d+)\s*人?\s*\|", md)
    return int(match.group(1)) if match else None


def _parse_total_amount(md: str) -> float | None:
    match = re.search(r"\|\s*合计\s*\|\s*([\d.]+)", md)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _project_title(pname: str) -> str:
    if not pname:
        return ""
    try:
        data = projects.load_project(pname)
    except (FileNotFoundError, ValueError):
        return pname
    project = data.get("project") if isinstance(data.get("project"), dict) else {}
    title = str(project.get("name") or "").strip()
    if len(title) >= 2 and title[0] == title[-1] and title[0] in "\"'":
        title = title[1:-1]
    return title or pname


def _cn_date(text: str) -> str:
    match = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})\s*(.*)$", str(text).strip())
    if not match:
        return str(text).strip()
    year, month, day, suffix = match.groups()
    return f"{int(year)}年{int(month)}月{int(day)}日{suffix.strip()}"


def _parse_person(md: str, label: str) -> str:
    match = re.search(rf"{re.escape(label)}[：:][ \t]*([^\s：:（(]+)", md)
    return match.group(1).strip() if match else ""


def _parse_difficulties(md: str) -> list[str]:
    lines = md.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("| 预计困难")), None)
    if start is None:
        return []
    items: list[str] = []
    for line in lines[start + 1:]:
        if not line.startswith("|"):
            break
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if not cells or all(set(cell) <= {"-", " "} for cell in cells):
            continue
        text = _clean_item(re.sub(r"^\d+\s*[.、]\s*", "", cells[0]).strip())
        if text:
            items.append(text)
    return items


def _parse_score(md: str) -> float | None:
    match = re.search(r"\|\s*平均得分\s*\|\s*([\d.]+)", md)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _parse_questionnaires(md: str) -> int | None:
    match = re.search(r"\|\s*回收问卷份数\s*\|\s*(\d+)", md)
    return int(match.group(1)) if match else None


def _count_photos(act_dir: Path) -> int | None:
    folder = act_dir / "11-活动照片资料"
    if not folder.is_dir():
        return None
    return sum(1 for p in folder.rglob("*") if p.is_file() and p.suffix.lower() in PHOTO_SUFFIXES)


def build_summary_facts(act_dir: Path) -> dict:
    """活动目录 → summary facts（供满意度汇总等模块复用）。"""
    plan_md = _to_md(_first_docx(act_dir, "活动计划"))
    report_md = _to_md(_first_docx(act_dir, "总结报告"))
    budget_md = _to_md(_first_docx(act_dir, "决算表"))
    survey_md = _to_md(_first_docx(act_dir, "满意度测评汇总表"))

    expected = _grab(plan_md, "预计参与人数", "预计人数", "参与人数")
    goals = _parse_goals(plan_md)
    facts = {
        "活动名称": _grab(plan_md, "活动名称"),
        "活动时间": _cn_date(_grab(plan_md, "活动时间")),
        "活动地点": _grab(plan_md, "活动地点"),
        "服务对象": _grab(plan_md, "服务对象"),
        "预计人数": int(expected) if expected.isdigit() else expected,
        "实际人数": _parse_actual_count(report_md),
        "项目社工": _parse_person(plan_md, "项目社工"),
        "项目负责人": _parse_person(plan_md, "项目负责人"),
        "项目名称": _project_title(project_name(act_dir)),
        "问题现状": _grab(plan_md, "问题现状"),
        "需求来源": _grab(plan_md, "需求来源"),
        "回应思路": _grab(plan_md, "回应思路"),
        "活动目的": _line_after(plan_md, "活动目的"),
        "活动目标": "；".join(goals),
        "环节": _parse_steps(plan_md),
        "预计困难": _parse_difficulties(plan_md),
        "决算金额": _parse_total_amount(budget_md),
        "预算金额": _parse_total_amount(plan_md),
        "满意度得分": _parse_score(survey_md),
        "问卷份数": _parse_questionnaires(survey_md),
        "照片数量": _count_photos(act_dir),
    }
    return {key: facts[key] for key in SUMMARY_FACT_KEYS}
