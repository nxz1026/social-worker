#!/usr/bin/env python3
"""v6 磁盘目录 + YAML → v7 PostgreSQL 单一真相源 + 内容寻址 Blob 池幂等迁移器。

用法：
    # 演练（只读扫描，不连库、不写 blobs/）
    PYTHONPATH=. python3 scripts/migrate_v6_to_v7.py --root /srv/social-work --dry-run

    # 正式导入（自动读取 DSN；重复运行完全幂等）
    PYTHONPATH=. python3 scripts/migrate_v6_to_v7.py --root /srv/social-work

    # 仅迁移指定项目
    PYTHONPATH=. python3 scripts/migrate_v6_to_v7.py --root /srv/social-work --projects A社区项目,B社区项目
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import db_helpers, field_notes as _field_notes, invoice as _invoice, suites
from engine.common import sha256_of
from engine.v7 import blob_store as _blobs
from engine.v7 import db as _db
from engine.v7 import repo as _repo

PROJECT_SUBDIRS = ("方案", "协议", "报告", "其他")
SKIP_FILENAMES = {
    "activity.yaml",
    "scores.json",
    "_photos.json",
    "_照片索引.jpg",
    ".DS_Store",
    "Thumbs.db",
    "field_notes.yaml",
    "_field_notes.yaml",
}
SKIP_DIRS = {".trash", "_llm", "_notes", "__pycache__", ".git", ".pytest_cache"}
SIGNED_EXTS = {".jpg", ".jpeg", ".png", ".pdf"}
_SEQ_TITLE_RE = re.compile(r"^(\d+)[-_.\s]*(.+)$")
_DATE_RE = re.compile(r"(\d{4})[-/.年](\d{1,2})[-/.月](\d{1,2})")


def _should_skip_file(path: Path, rel_parts: tuple[str, ...]) -> bool:
    if any(p in SKIP_DIRS or p.startswith(".") for p in rel_parts[:-1]):
        return True
    name = path.name
    if not name or name.startswith(".") or name.startswith("~$") or name.startswith("_"):
        return True
    if name in SKIP_FILENAMES:
        return True
    low = name.lower()
    if low.endswith(".tmp") or ".bak" in low:
        return True
    return False


def _load_yaml_safe(path: Path | None) -> dict[str, Any]:
    if path is None or not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _find_project_yaml(project_dir: Path) -> Path | None:
    same = project_dir / f"{project_dir.name}.yaml"
    if same.is_file():
        return same
    cands = sorted(project_dir.glob("*.yaml"))
    return cands[0] if cands else None


def _parse_period(raw: str) -> tuple[str, str]:
    hits = _DATE_RE.findall(str(raw or ""))
    if not hits:
        return "", ""
    fmt = [f"{int(y):04d}-{int(m):02d}-{int(d):02d}" for y, m, d in hits]
    return fmt[0], fmt[-1] if len(fmt) >= 2 else fmt[0]


def _to_number(val: Any, default: float = 0.0) -> float:
    if val is None or val == "":
        return default
    if isinstance(val, (int, float)):
        return float(val)
    m = re.search(r"([\d,]+(?:\.\d+)?)", str(val))
    if not m:
        return default
    try:
        return float(m.group(1).replace(",", ""))
    except ValueError:
        return default


def _to_int_opt(val: Any) -> int | None:
    if val is None or val == "":
        return None
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return int(val)
    m = re.search(r"(\d+)", str(val))
    return int(m.group(1)) if m else None


def _parse_seq_and_title(dirname: str, fallback_seq: int) -> tuple[int, str]:
    m = _SEQ_TITLE_RE.match(str(dirname or "").strip())
    if m:
        return int(m.group(1)), m.group(2).strip() or dirname
    return fallback_seq, str(dirname or "").strip()


def _infer_suite_id(
    proj_sec: dict[str, Any],
    raw: dict[str, Any],
    code_prefix: str,
    parties: dict[str, Any],
    dir_name: str,
) -> str:
    explicit = str(
        proj_sec.get("suite")
        or proj_sec.get("template_suite")
        or raw.get("suite")
        or ""
    ).strip()
    if explicit:
        return explicit

    all_s = suites.load_all_suites()
    # 1. 若明确写了独特的 code_prefix，优先匹配对应套系（仅当该 prefix 唯一对应一个套系）
    if code_prefix:
        prefix_matches = [
            name
            for name, cfg in all_s.items()
            if isinstance(cfg.get("org"), dict)
            and str(cfg["org"].get("code_prefix") or "").strip().upper() == code_prefix.upper()
        ]
        if len(prefix_matches) == 1:
            return prefix_matches[0]

    # 2. 按 parties 执行方全称或项目目录名匹配套系 brand / full_name
    exec_text = " ".join(
        str(v) for v in (parties.values() if isinstance(parties, dict) else [])
    ) + " " + dir_name
    for name, cfg in all_s.items():
        org = cfg.get("org") if isinstance(cfg.get("org"), dict) else {}
        full = str(org.get("full_name") or "").strip()
        brand = str(org.get("brand") or "").strip()
        if full and full in exec_text:
            return name
        if brand and brand in exec_text:
            return name

    return suites.DEFAULT_SUITE_NAME


def _parse_project_meta(project_dir: Path, warnings: list[str]) -> dict[str, Any]:
    ypath = _find_project_yaml(project_dir)
    raw = _load_yaml_safe(ypath)
    if ypath is None:
        warnings.append(f"项目 {project_dir.name} 缺少主数据 YAML，使用目录名占位")

    proj_sec = raw.get("project") if isinstance(raw.get("project"), dict) else {}
    staff_sec = raw.get("staff") if isinstance(raw.get("staff"), dict) else {}
    parties_sec = raw.get("parties") if isinstance(raw.get("parties"), dict) else {}
    code_rules = proj_sec.get("code_rules") if isinstance(proj_sec.get("code_rules"), dict) else {}
    code_sec = raw.get("coding") if isinstance(raw.get("coding"), dict) else {}
    if not code_sec and isinstance(raw.get("code"), dict):
        code_sec = raw.get("code")

    leader = staff_sec.get("leader")
    leader_name = leader.get("name", "") if isinstance(leader, dict) else str(leader or "")
    workers: list[str] = []
    for k, v in staff_sec.items():
        if k == "leader":
            continue
        w = v.get("name", "") if isinstance(v, dict) else str(v or "")
        if str(w).strip():
            workers.append(str(w).strip())

    # 兼容 period 为 {start, end} 字典（含 datetime.date）或字符串
    period_obj = proj_sec.get("period") if proj_sec.get("period") is not None else raw.get("period")
    if isinstance(period_obj, dict):
        p_start, _ = _parse_period(str(period_obj.get("start") or ""))
        p_end, _ = _parse_period(str(period_obj.get("end") or ""))
        period_raw = f"{p_start} 至 {p_end}" if (p_start or p_end) else ""
    else:
        period_raw = str(period_obj or "")
        p_start, p_end = _parse_period(period_raw)

    code_prefix = str(
        code_rules.get("prefix")
        or code_sec.get("prefix")
        or proj_sec.get("code_prefix")
        or raw.get("code_prefix")
        or ""
    ).strip()

    suite_id = _infer_suite_id(proj_sec, raw, code_prefix, parties_sec, project_dir.name)
    if not code_prefix:
        scfg = suites.load_suite(suite_id)
        if isinstance(scfg.get("org"), dict):
            code_prefix = str(scfg["org"].get("code_prefix") or "").strip()

    budget_obj = proj_sec.get("budget") if proj_sec.get("budget") is not None else raw.get("budget")
    if isinstance(budget_obj, dict):
        total_budget = _to_number(budget_obj.get("total") or budget_obj.get("总额"), 0.0)
    else:
        total_budget = _to_number(budget_obj, 0.0)

    indicators_raw = raw.get("indicators") if isinstance(raw.get("indicators"), list) else []
    indicators: list[dict[str, Any]] = []
    for idx, ind in enumerate(indicators_raw):
        if not isinstance(ind, dict):
            continue
        name = str(ind.get("name") or ind.get("指标") or ind.get("title") or "").strip()
        if not name:
            continue
        indicators.append(
            {
                "name": name,
                "unit_kind": "activity",
                "target_units": _to_int_opt(ind.get("count") or ind.get("期数") or ind.get("target_units")) or 1,
                "target_sessions": 1,
                "target_people": _to_int_opt(ind.get("people") or ind.get("人次") or ind.get("target_people")) or 0,
                "planned_budget": _to_number(ind.get("budget") or ind.get("预算"), 0.0),
                "sort_order": idx,
            }
        )

    funder = str(
        proj_sec.get("funder")
        or proj_sec.get("owner")
        or parties_sec.get("party_a")
        or parties_sec.get("client")
        or ""
    ).strip()

    return {
        "slug": project_dir.name,
        "name": str(proj_sec.get("name") or project_dir.name).strip(),
        "short_name": str(proj_sec.get("short") or "").strip(),
        "suite_id": suite_id,
        "community": str(proj_sec.get("community") or "").strip(),
        "funder": funder,
        "leader_name": str(leader_name).strip(),
        "worker_names": "、".join(workers),
        "code_prefix": code_prefix,
        "period_start": p_start,
        "period_end": p_end,
        "total_budget": total_budget,
        "indicators": indicators,
        "extra_meta": {"legacy_yaml": ypath.name if ypath else "", "period_raw": period_raw},
    }


def _match_project_deliverable(filename: str, proj_specs: list[dict[str, Any]]) -> str | None:
    for spec in proj_specs:
        key = str(spec.get("key") or "")
        kws = spec.get("keywords") or []
        if key and any(str(kw) in filename for kw in kws):
            return key
    return None


def _match_activity_file(
    rel_path: Path,
    act_specs: list[dict[str, Any]],
) -> tuple[str, str]:
    """把旧活动目录下的相对路径映射为 `(target_kind, key)`。

    返回：`("deliverable", key)` | `("signed", key)` | `("collection", key)`。
    """
    parts = rel_path.parts
    top = parts[0]
    name = rel_path.name
    ext = rel_path.suffix.lower()

    # 1. 子目录归类（10-物资 / 11-活动照片 / 12-发票 / 13-其他佐证）
    if len(parts) >= 2:
        for spec in act_specs:
            if spec.get("kind") != "asset_collection":
                continue
            pre = str(spec.get("prefix") or "")
            edir = str(spec.get("export_dir") or "")
            if (edir and top == edir) or (pre and top.startswith(pre)):
                return "collection", str(spec["key"])
        if top.startswith("10-"):
            return "collection", "photos_material"
        if top.startswith("11-"):
            return "collection", "photos_activity"
        if top.startswith("12-"):
            return "collection", "invoices"
        if top.startswith("13-"):
            return "collection", "extra_evidence"

    # 2. 按规范序号前缀精确匹配
    for spec in act_specs:
        if spec.get("kind") == "asset_collection":
            continue
        prefixes = spec.get("prefixes") or ([spec["prefix"]] if spec.get("prefix") else [])
        if any(name.startswith(str(p)) for p in prefixes):
            key = str(spec["key"])
            if spec.get("kind") == "signed_scan" and ext in SIGNED_EXTS:
                return "signed", key
            return "deliverable", key

    # 3. 按关键词宽松匹配
    for spec in act_specs:
        if spec.get("kind") == "asset_collection":
            continue
        kws = spec.get("keywords") or []
        if any(str(kw) in name for kw in kws):
            key = str(spec["key"])
            if spec.get("kind") == "signed_scan" and ext in SIGNED_EXTS:
                return "signed", key
            return "deliverable", key

    # 4. 兜底归入集合
    if ext in {".jpg", ".jpeg", ".png", ".bmp", ".webp", ".gif"}:
        return "collection", "photos_activity"
    return "collection", "extra_evidence"


def _extract_legacy_unit_facts(act_dir: Path, act_yaml: dict[str, Any]) -> dict[str, Any]:
    """合并 `activity.yaml`（并可选用旧 `activity_facts` 提取一次）固化到 `v7_unit_facts`。"""
    date_raw = str(act_yaml.get("活动时间") or act_yaml.get("date") or "")
    p_start, _ = _parse_period(date_raw)
    time_range = ""
    if " " in date_raw:
        time_range = date_raw.split(" ", 1)[1].strip()
    elif "-" in date_raw and ":" in date_raw:
        m = re.search(r"(\d{1,2}:\d{2}\s*[-~至]\s*\d{1,2}:\d{2})", date_raw)
        if m:
            time_range = m.group(1)

    facts: dict[str, Any] = {
        "occurred_date": p_start,
        "time_range": time_range,
        "location": str(act_yaml.get("活动地点") or "").strip(),
        "target_audience": str(act_yaml.get("服务对象") or "").strip(),
        "leader_name": str(act_yaml.get("项目负责人") or "").strip(),
        "worker_names": str(act_yaml.get("执行社工") or act_yaml.get("项目社工") or "").strip(),
        "expected_count": _to_int_opt(act_yaml.get("预计人数")),
        "actual_count": _to_int_opt(act_yaml.get("实际人数")),
        "volunteer_count": _to_int_opt(act_yaml.get("志愿者人数")),
        "questionnaire_count": _to_int_opt(act_yaml.get("问卷份数") or act_yaml.get("测评人数")),
        "satisfaction_score": _to_number(act_yaml.get("满意度得分"), 0.0) or None,
        "planned_budget": _to_number(act_yaml.get("预算金额") or act_yaml.get("预算"), 0.0) or None,
        "settled_amount": _to_number(act_yaml.get("决算金额"), 0.0) or None,
        "extra_facts": {"legacy_time_raw": date_raw} if date_raw else {},
    }

    # 迁移时刻允许用一次旧 activity_facts 兜底提取已有 docx 中的数字（dry-run 不调 soffice，保快）
    return facts


def _enrich_facts_from_docx_once(act_dir: Path, facts: dict[str, Any]) -> dict[str, Any]:
    """正式迁移时仅执行一次：调用旧 activity_facts 补全 activity.yaml 未填的关键数字。"""
    try:
        from engine import activity_facts as _af

        parsed = _af.collect_summary_facts(act_dir)
    except Exception:
        return facts
    if not isinstance(parsed, dict):
        return facts
    if not facts.get("location") and parsed.get("活动地点"):
        facts["location"] = str(parsed["活动地点"]).strip()
    if not facts.get("target_audience") and parsed.get("服务对象"):
        facts["target_audience"] = str(parsed["服务对象"]).strip()
    if facts.get("expected_count") is None and parsed.get("预计人数") is not None:
        facts["expected_count"] = _to_int_opt(parsed.get("预计人数"))
    if facts.get("actual_count") is None and parsed.get("实际人数") is not None:
        facts["actual_count"] = _to_int_opt(parsed.get("实际人数"))
    if facts.get("questionnaire_count") is None and parsed.get("问卷份数") is not None:
        facts["questionnaire_count"] = _to_int_opt(parsed.get("问卷份数"))
    if facts.get("satisfaction_score") is None and parsed.get("满意度得分") is not None:
        facts["satisfaction_score"] = _to_number(parsed.get("满意度得分"), 0.0) or None
    if facts.get("planned_budget") is None and parsed.get("预算金额") is not None:
        facts["planned_budget"] = _to_number(parsed.get("预算金额"), 0.0) or None
    if facts.get("settled_amount") is None and parsed.get("决算金额") is not None:
        facts["settled_amount"] = _to_number(parsed.get("决算金额"), 0.0) or None
    return facts


def _asset_exists_in_unit(conn: Any, unit_id: str | None, project_id: str, digest: str, orig_filename: str) -> dict[str, Any] | None:
    if unit_id is None:
        return _db.fetchone_dict(
            conn,
            "SELECT * FROM v7_assets WHERE project_id = %s AND unit_id IS NULL AND sha256 = %s AND orig_filename = %s",
            (project_id, digest, orig_filename),
        )
    return _db.fetchone_dict(
        conn,
        "SELECT * FROM v7_assets WHERE unit_id = %s AND sha256 = %s AND orig_filename = %s",
        (unit_id, digest, orig_filename),
    )


def _sync_person_activities(conn: Any, stats: dict[str, Any]) -> None:
    """若库内存在旧 `person_activities` 表，将关联记录幂等同步至 `v7_unit_participants`。"""
    try:
        if _db.is_sqlite(conn):
            chk = _db.fetchone_dict(
                conn, "SELECT name FROM sqlite_master WHERE type='table' AND name='person_activities'"
            )
            if not chk:
                return
        else:
            chk = _db.fetchone_dict(
                conn, "SELECT to_regclass('public.person_activities') AS tbl"
            )
            if not chk or not chk.get("tbl"):
                return
        rows = _db.fetchall_dict(conn, "SELECT person_id, project, activity_dir, role FROM person_activities")
    except Exception:
        return

    for row in rows:
        proj = _repo.get_project(conn, str(row.get("project") or ""))
        if not proj:
            continue
        unit = _repo.get_unit_by_legacy(conn, proj["id"], str(row.get("activity_dir") or ""))
        if not unit:
            continue
        _repo.upsert_participant(
            conn,
            unit["id"],
            int(row["person_id"]),
            role=str(row.get("role") or "participant"),
            attended=True,
            commit=False,
        )
        stats["participants_synced"] += 1
    conn.commit()


def migrate_v6_to_v7(
    root: Path | str,
    *,
    conn: Any = None,
    blobs_root: Path | str | None = None,
    dry_run: bool = False,
    project_filter: set[str] | None = None,
    enrich_docx_facts: bool = True,
) -> dict[str, Any]:
    """扫描并迁移 v6 项目目录至 v7 PG + Blob 池（`dry_run=True` 时绝不写库、不写盘）。"""
    root_path = Path(root)
    projects_dir = root_path / "projects"
    target_blobs = Path(blobs_root) if blobs_root is not None else (root_path / "blobs")
    warnings: list[str] = []
    seen_sha: set[str] = set()

    stats: dict[str, Any] = {
        "dry_run": bool(dry_run),
        "projects": 0,
        "units": 0,
        "total_files": 0,
        "unique_blobs": 0,
        "project_deliverables": 0,
        "unit_deliverables": 0,
        "notes_imported": 0,
        "expenses_imported": 0,
        "participants_synced": 0,
        "skipped_files": 0,
        "warnings": warnings,
        "per_project": [],
    }

    if not projects_dir.is_dir():
        warnings.append(f"项目根目录不存在：{projects_dir}")
        return stats

    proj_dirs = sorted(
        p for p in projects_dir.iterdir()
        if p.is_dir() and not p.name.startswith(".")
    )
    if project_filter:
        proj_dirs = [p for p in proj_dirs if p.name in project_filter]

    for pdir in proj_dirs:
        meta = _parse_project_meta(pdir, warnings)
        proj_specs = suites.suite_project_deliverables(meta["suite_id"])
        act_profile = suites.suite_unit_profile(meta["suite_id"], unit_kind="activity")
        act_specs = list(act_profile.get("deliverables") or [])
        wl = set(suites.suite_consumable_whitelist(meta["suite_id"]))

        p_stat = {
            "slug": meta["slug"],
            "suite_id": meta["suite_id"],
            "units": 0,
            "files": 0,
            "project_dlvs": 0,
            "unit_dlvs": 0,
            "notes": 0,
            "expenses": 0,
        }
        stats["projects"] += 1

        proj_rec: dict[str, Any] | None = None
        if not dry_run and conn is not None:
            proj_rec = _repo.get_project(conn, meta["slug"])
            if proj_rec is None:
                proj_rec = _repo.create_project(
                    conn,
                    slug=meta["slug"],
                    name=meta["name"],
                    short_name=meta["short_name"],
                    suite_id=meta["suite_id"],
                    community=meta["community"],
                    funder=meta["funder"],
                    leader_name=meta["leader_name"],
                    worker_names=meta["worker_names"],
                    code_prefix=meta["code_prefix"],
                    period_start=meta["period_start"],
                    period_end=meta["period_end"],
                    total_budget=meta["total_budget"],
                    extra_meta=meta["extra_meta"],
                )
            else:
                # 仅补齐基本元数据，不覆盖已人工更新字段
                patch = {k: meta[k] for k in ("short_name", "suite_id", "code_prefix", "period_start", "period_end") if not proj_rec.get(k) and meta.get(k)}
                if patch:
                    proj_rec = _repo.update_project(conn, proj_rec["id"], patch) or proj_rec
            if meta["indicators"] and not _repo.list_indicators(conn, proj_rec["id"]):
                _repo.replace_indicators(conn, proj_rec["id"], meta["indicators"])

        # 1. 项目四目录（方案 / 协议 / 报告 / 其他）
        for subdir in PROJECT_SUBDIRS:
            base = pdir / subdir
            if not base.is_dir():
                continue
            for fpath in sorted(p for p in base.rglob("*") if p.is_file()):
                rel = fpath.relative_to(base)
                if _should_skip_file(fpath, rel.parts):
                    stats["skipped_files"] += 1
                    continue
                digest = sha256_of(fpath)
                seen_sha.add(digest)
                stats["total_files"] += 1
                p_stat["files"] += 1
                matched_key = _match_project_deliverable(fpath.name, proj_specs)
                if matched_key:
                    stats["project_deliverables"] += 1
                    p_stat["project_dlvs"] += 1

                if not dry_run and conn is not None and proj_rec is not None:
                    asset = _asset_exists_in_unit(conn, None, proj_rec["id"], digest, fpath.name)
                    if asset is None:
                        asset = _blobs.put_blob(
                            conn,
                            fpath,
                            orig_filename=fpath.name,
                            project_id=proj_rec["id"],
                            unit_id=None,
                            extracted_meta={"export_dir": subdir, "legacy_rel": f"{subdir}/{rel.as_posix()}"},
                            blobs_root=target_blobs,
                        )
                    if matched_key:
                        _repo.upsert_deliverable(
                            conn,
                            project_id=proj_rec["id"],
                            unit_id=None,
                            deliverable_key=matched_key,
                            current_asset_id=asset["id"],
                            source="uploaded",
                        )

        # 2. 活动目录（<项目>/活动/<dirname>）
        act_root = pdir / "活动"
        if act_root.is_dir():
            act_dirs = sorted(
                d for d in act_root.iterdir()
                if d.is_dir() and not d.name.startswith(".") and d.name not in SKIP_DIRS
            )
            for idx, adir in enumerate(act_dirs, start=1):
                stats["units"] += 1
                p_stat["units"] += 1
                seq_no, title = _parse_seq_and_title(adir.name, idx)
                ayaml = _load_yaml_safe(adir / "activity.yaml")
                wf_raw = ayaml.get("workflow") if isinstance(ayaml.get("workflow"), dict) else {}
                wf_stage = str(wf_raw.get("stage") or "draft").strip() or "draft"
                if wf_stage not in ("draft", "submitted", "changes_requested", "approved"):
                    wf_stage = "draft"
                facts = _extract_legacy_unit_facts(adir, ayaml)
                if not dry_run and enrich_docx_facts:
                    facts = _enrich_facts_from_docx_once(adir, facts)

                unit_rec: dict[str, Any] | None = None
                if not dry_run and conn is not None and proj_rec is not None:
                    unit_rec = _repo.get_unit_by_legacy(conn, proj_rec["id"], adir.name)
                    if unit_rec is None:
                        unit_rec = _repo.create_unit(
                            conn,
                            project_id=proj_rec["id"],
                            title=title,
                            unit_kind="activity",
                            seq_no=seq_no,
                            code=str(ayaml.get("code") or "").strip(),
                            legacy_dirname=adir.name,
                            workflow_stage=wf_stage,
                            workflow_note=str(wf_raw.get("comment") or "").strip(),
                            workflow_by=str(wf_raw.get("updated_by") or "").strip(),
                            initial_facts=facts,
                        )

                # 现场速记（_notes/field_notes.yaml）
                notes_list: list[dict[str, Any]] = []
                try:
                    notes_list = _field_notes.read_field_notes(adir) or []
                except Exception as exc:
                    warnings.append(f"读取 field_notes 失败 {pdir.name}/{adir.name}：{exc}")
                existing_note_keys: set[tuple[str, str]] = set()
                if not dry_run and conn is not None and unit_rec is not None:
                    def _norm_ts(val: Any) -> str:
                        if val is None or val == "":
                            return ""
                        if hasattr(val, "isoformat"):
                            return str(val.isoformat())[:19]
                        return str(val).strip().replace(" ", "T")[:19]

                    existing_note_keys = {
                        (str(n.get("content") or "").strip(), _norm_ts(n.get("created_at")))
                        for n in _repo.list_unit_notes(conn, unit_rec["id"])
                    }
                    existing_note_contents = {
                        str(n.get("content") or "").strip()
                        for n in _repo.list_unit_notes(conn, unit_rec["id"])
                    }
                seen_dry_note_keys: set[tuple[str, str]] = set()
                for note in notes_list:
                    content = str(note.get("text") or "").strip()
                    if not content:
                        continue
                    ts = str(note.get("ts") or "").strip()
                    nts = ts.replace(" ", "T")[:19] if ts else ""
                    if (content, nts) in seen_dry_note_keys:
                        continue
                    seen_dry_note_keys.add((content, nts))
                    stats["notes_imported"] += 1
                    p_stat["notes"] += 1
                    if not dry_run and conn is not None and unit_rec is not None:
                        if (content, nts) not in existing_note_keys and content not in existing_note_contents:
                            _repo.add_unit_note(
                                conn,
                                unit_rec["id"],
                                content,
                                source=str(note.get("source") or "web"),
                                author=str(note.get("author") or ""),
                                created_at=ts or None,
                                commit=False,
                            )
                            existing_note_keys.add((content, nts))
                            existing_note_contents.add(content)

                # 发票解析 → v7_unit_expenses（dry-run 只做轻量文件名解析防拖慢）
                inv_items: list[dict[str, Any]] = []
                inv_dir = adir / "12-发票"
                if inv_dir.is_dir():
                    try:
                        if dry_run:
                            for ip in sorted(inv_dir.rglob("*")):
                                if not ip.is_file() or ip.name.startswith("."):
                                    continue
                                if ip.suffix.lower() not in (_invoice.PDF_EXTS | _invoice.IMAGE_EXTS):
                                    continue
                                named = _invoice._from_name(ip.stem)
                                if named:
                                    named["file"] = ip.relative_to(inv_dir).as_posix()
                                    inv_items.append(named)
                        else:
                            inv_items = _invoice.scan_invoices(adir)
                    except Exception as exc:
                        warnings.append(f"解析发票失败 {pdir.name}/{adir.name}：{exc}")

                inv_no_by_rel: dict[str, str] = {}
                existing_exp_keys: set[tuple[str, str, float]] = set()
                if not dry_run and conn is not None and unit_rec is not None:
                    existing_exp_keys = {
                        (str(e.get("invoice_no") or ""), str(e.get("item_name") or ""), float(e.get("amount") or 0.0))
                        for e in _repo.list_unit_expenses(conn, unit_rec["id"])
                    }

                # 扫描活动内全部非内部文件
                inv_asset_by_rel: dict[str, str] = {}
                for fpath in sorted(p for p in adir.rglob("*") if p.is_file()):
                    rel = fpath.relative_to(adir)
                    if _should_skip_file(fpath, rel.parts):
                        stats["skipped_files"] += 1
                        continue
                    digest = sha256_of(fpath)
                    seen_sha.add(digest)
                    stats["total_files"] += 1
                    p_stat["files"] += 1
                    tkind, tkey = _match_activity_file(rel, act_specs)
                    if tkind in ("deliverable", "signed"):
                        stats["unit_deliverables"] += 1
                        p_stat["unit_dlvs"] += 1

                    # 匹配发票号
                    inv_no = ""
                    if rel.parts[0].startswith("12-"):
                        named_inv = _invoice._from_name(fpath.stem)
                        inv_no = str(named_inv.get("invoice_no") or "")
                        if inv_no:
                            inv_no_by_rel[fpath.relative_to(inv_dir).as_posix() if inv_dir in fpath.parents else fpath.name] = inv_no

                    if not dry_run and conn is not None and proj_rec is not None and unit_rec is not None:
                        asset = _asset_exists_in_unit(conn, unit_rec["id"], proj_rec["id"], digest, fpath.name)
                        if asset is None:
                            emeta: dict[str, Any] = {"legacy_rel": rel.as_posix()}
                            if tkind == "collection":
                                emeta["collection_key"] = tkey
                            asset = _blobs.put_blob(
                                conn,
                                fpath,
                                orig_filename=fpath.name,
                                project_id=proj_rec["id"],
                                unit_id=unit_rec["id"],
                                invoice_no=inv_no,
                                extracted_meta=emeta,
                                blobs_root=target_blobs,
                            )
                        if rel.parts[0].startswith("12-") and inv_dir in fpath.parents:
                            inv_asset_by_rel[fpath.relative_to(inv_dir).as_posix()] = asset["id"]
                        if tkind == "deliverable":
                            _repo.upsert_deliverable(
                                conn,
                                project_id=proj_rec["id"],
                                unit_id=unit_rec["id"],
                                deliverable_key=tkey,
                                current_asset_id=asset["id"],
                                source="uploaded",
                                based_on_facts_rev=1,
                                commit=False,
                            )
                        elif tkind == "signed":
                            _repo.upsert_deliverable(
                                conn,
                                project_id=proj_rec["id"],
                                unit_id=unit_rec["id"],
                                deliverable_key=tkey,
                                signed_asset_id=asset["id"],
                                commit=False,
                            )

                # 写入支出明细行
                for e_idx, inv in enumerate(inv_items):
                    amt = inv.get("amount")
                    if amt is None:
                        continue
                    item_name = str(inv.get("item") or inv.get("merchant") or "未命名支出").strip()
                    inv_no = str(inv.get("invoice_no") or "").strip()
                    inv_date = str(inv.get("date") or "").strip()
                    is_cons = any(w in item_name for w in wl)
                    stats["expenses_imported"] += 1
                    p_stat["expenses"] += 1
                    if not dry_run and conn is not None and unit_rec is not None:
                        ek = (inv_no, item_name, float(amt))
                        if ek not in existing_exp_keys:
                            _repo.add_unit_expense(
                                conn,
                                unit_rec["id"],
                                item_name,
                                amount=float(amt),
                                unit_price=float(amt),
                                merchant=str(inv.get("merchant") or ""),
                                invoice_no=inv_no,
                                invoice_date=inv_date,
                                invoice_asset_id=inv_asset_by_rel.get(str(inv.get("file") or "")),
                                is_consumable=is_cons,
                                sort_order=e_idx,
                                commit=False,
                            )
                            existing_exp_keys.add(ek)

                if not dry_run and conn is not None:
                    conn.commit()

        stats["per_project"].append(p_stat)

    stats["unique_blobs"] = len(seen_sha)
    if not dry_run and conn is not None:
        _sync_person_activities(conn, stats)
    return stats


def _print_summary(stats: dict[str, Any]) -> None:
    mode = "演练 (--dry-run，未写库未落盘)" if stats["dry_run"] else "正式迁移"
    print(f"=== v6 → v7 迁移汇总 [{mode}] ===")
    print(f"项目数: {stats['projects']}")
    print(f"服务单元(活动)数: {stats['units']}")
    print(f"扫描文件总数: {stats['total_files']}（去重后 Blob 资产数: {stats['unique_blobs']}）")
    print(f"匹配项目级交付物: {stats['project_deliverables']}")
    print(f"匹配活动级交付物/签字件: {stats['unit_deliverables']}")
    print(f"导入现场速记: {stats['notes_imported']}")
    print(f"导入发票支出行: {stats['expenses_imported']}")
    print(f"同步人员参与关联: {stats['participants_synced']}")
    print(f"跳过内部/临时文件: {stats['skipped_files']}")
    if stats["per_project"]:
        print("\n项目明细:")
        for p in stats["per_project"]:
            print(
                f"  - {p['slug']} (套系={p['suite_id']}): "
                f"活动 {p['units']} / 文件 {p['files']} / 项目档案 {p['project_dlvs']} "
                f"/ 活动交付 {p['unit_dlvs']} / 速记 {p['notes']} / 发票 {p['expenses']}"
            )
    if stats["warnings"]:
        print(f"\n告警 ({len(stats['warnings'])}):")
        for w in stats["warnings"]:
            print(f"  ! {w}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="将 v6 磁盘目录 + YAML 幂等迁移至 v7 PG + Blob 池")
    parser.add_argument("--root", default="", help="数据根目录（默认 SOCIAL_WORK_ROOT 或 /srv/social-work）")
    parser.add_argument("--dsn", default="", help="PostgreSQL DSN（默认从环境变量或 <root>/.env 读取）")
    parser.add_argument("--dry-run", action="store_true", help="仅只读扫描并打印统计，不连库不写盘")
    parser.add_argument("--projects", default="", help="逗号分隔，仅迁移指定项目目录名")
    args = parser.parse_args(argv)

    import os

    root = Path(args.root or os.environ.get("SOCIAL_WORK_ROOT") or "/srv/social-work")
    filt = {x.strip() for x in str(args.projects).split(",") if x.strip()} or None

    if args.dry_run:
        stats = migrate_v6_to_v7(root, dry_run=True, project_filter=filt)
        _print_summary(stats)
        return 0

    dsn = args.dsn or db_helpers.load_dsn(root)
    if not dsn:
        print("错误：未指定 --dsn 且未找到 SOCIALWORK_DB_DSN", file=sys.stderr)
        return 2

    from api import db as api_db

    api_db.run_migrations(dsn)
    with api_db.get_conn(dsn) as conn:
        stats = migrate_v6_to_v7(root, conn=conn, blobs_root=root / "blobs", dry_run=False, project_filter=filt)
    _print_summary(stats)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
