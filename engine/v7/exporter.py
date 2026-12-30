"""v7 实时标准迎检目录树物化与 ZIP 导出器。

彻底告别在服务器磁盘常驻维护中文编号文件夹：
- 按 `suite.yaml` v2 的 `project_deliverables` 与 `unit_profiles` 契约，
  将 PG + 内容寻址 Blob 池中的交付物与集合资产实时拼装成标准目录树。
- 支持：`export_unit_zip`、`export_project_zip`、`materialize_unit_dir`。
"""
from __future__ import annotations

import re
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any

from engine import suites
from engine.common import atomic_write_bytes
from . import blob_store as _blobs
from . import catalog as _catalog
from . import db as _db
from . import repo as _repo

_BAD_PATH_CHARS = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _safe_segment(text: str, fallback: str = "未命名") -> str:
    cleaned = _BAD_PATH_CHARS.sub("_", str(text or "").strip())
    cleaned = cleaned.strip(". ")
    return cleaned or fallback


def _unique_rel_path(rel_path: str, taken: set[str]) -> str:
    norm = rel_path.replace("\\", "/").lstrip("/")
    if norm not in taken:
        taken.add(norm)
        return norm
    p = Path(norm)
    parent = "" if str(p.parent) == "." else f"{p.parent.as_posix()}/"
    n = 2
    while True:
        cand = f"{parent}{p.stem}-{n}{p.suffix}"
        if cand not in taken:
            taken.add(cand)
            return cand
        n += 1


def _render_deliverable_filename(dlv_spec: dict[str, Any], orig_filename: str, *, signed: bool = False) -> str:
    ext = Path(str(orig_filename or "")).suffix.lower() or ".docx"
    pattern = str(dlv_spec.get("export_pattern") or "").strip()
    if pattern:
        fname = pattern.replace("{ext}", ext)
        if signed:
            p = Path(fname)
            return f"{p.stem}-签字件{p.suffix}"
        return fname
    prefix = str(dlv_spec.get("prefix") or "")
    name = str(dlv_spec.get("name") or dlv_spec.get("key") or "材料")
    tag = "-签字件" if signed else ""
    return f"{prefix}{name}{tag}{ext}"


def _unit_export_folder_name(unit: dict[str, Any]) -> str:
    kind = str(unit.get("unit_kind") or "activity")
    seq = int(unit.get("seq_no") or 1)
    title = _safe_segment(str(unit.get("title") or unit.get("id") or "活动"))
    if kind == "group_session" and unit.get("session_no"):
        return f"{seq:02d}-{title}-第{int(unit['session_no'])}节"
    return f"{seq:02d}-{title}"


def _load_unit_assets(conn: Any, unit_id: str) -> dict[str, dict[str, Any]]:
    rows = _db.fetchall_dict(conn, "SELECT * FROM v7_assets WHERE unit_id = %s ORDER BY created_at, id", (unit_id,))
    out: dict[str, dict[str, Any]] = {}
    for r in rows:
        r["extracted_meta"] = _db.json_loads(r.get("extracted_meta"), {})
        out[r["id"]] = r
    return out


def build_unit_export_plan(
    conn: Any,
    unit_id: str,
    *,
    suite_cfg: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """生成单个服务单元的标准导出映射清单（`[{rel_path, asset_id, blob_rel_path, ...}]`）。"""
    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    proj = _repo.get_project(conn, unit["project_id"])
    suite_name = (suite_cfg or {}).get("name") if isinstance(suite_cfg, dict) else (proj or {}).get("suite_id") or "default"
    profile = suites.suite_unit_profile(str(suite_name), unit_kind=str(unit.get("unit_kind") or "activity"))
    specs = list(profile.get("deliverables") or [])
    spec_by_key = {str(s["key"]): s for s in specs if s.get("key")}

    deliverables = _repo.list_deliverables(conn, unit["project_id"], unit_id=unit_id)
    dlv_by_key = {str(d["deliverable_key"]): d for d in deliverables}
    assets_by_id = _load_unit_assets(conn, unit_id)

    plan: list[dict[str, Any]] = []
    taken: set[str] = set()
    used_asset_ids: set[str] = set()

    # 1. 显式绑定的交付物主文件与签字件
    for spec in specs:
        key = str(spec.get("key") or "")
        if not key or spec.get("kind") == "asset_collection":
            continue
        dlv = dlv_by_key.get(key)
        if not dlv:
            continue

        cur_aid = dlv.get("current_asset_id")
        if cur_aid:
            asset = assets_by_id.get(cur_aid) or _blobs.get_asset(conn, cur_aid)
            if asset:
                fname = _render_deliverable_filename(spec, str(asset.get("orig_filename") or ""))
                rel = _unique_rel_path(_safe_segment(fname), taken)
                plan.append(
                    {
                        "rel_path": rel,
                        "asset_id": asset["id"],
                        "blob_rel_path": asset["blob_rel_path"],
                        "orig_filename": asset["orig_filename"],
                        "deliverable_key": key,
                        "role": "primary",
                    }
                )
                used_asset_ids.add(asset["id"])

        sig_aid = dlv.get("signed_asset_id")
        if sig_aid and sig_aid != cur_aid:
            asset = assets_by_id.get(sig_aid) or _blobs.get_asset(conn, sig_aid)
            if asset:
                fname = _render_deliverable_filename(
                    spec, str(asset.get("orig_filename") or ""), signed=True
                )
                rel = _unique_rel_path(_safe_segment(fname), taken)
                plan.append(
                    {
                        "rel_path": rel,
                        "asset_id": asset["id"],
                        "blob_rel_path": asset["blob_rel_path"],
                        "orig_filename": asset["orig_filename"],
                        "deliverable_key": key,
                        "role": "signed",
                    }
                )
                used_asset_ids.add(asset["id"])

    # 2. 集合型目录资产（10-物资 / 11-活动照片 / 12-发票 / 13-其他佐证）
    collection_dirs: dict[str, str] = {}
    for spec in specs:
        if spec.get("kind") == "asset_collection" and spec.get("key"):
            collection_dirs[str(spec["key"])] = str(spec.get("export_dir") or f"{spec.get('prefix', '')}{spec.get('name', spec['key'])}")

    # 排除历史旧版交付物、已忽略/待确认收件箱废片（防止旧稿污染正式迎检 ZIP）
    excluded_asset_ids: set[str] = set()
    for d in deliverables:
        for hid in (d.get("history_asset_ids") or []):
            if hid:
                excluded_asset_ids.add(str(hid))
    inbox_rows = _db.fetchall_dict(
        conn,
        "SELECT asset_id FROM v7_inbox_items WHERE unit_id = %s AND asset_id IS NOT NULL AND status IN ('pending', 'dismissed')",
        (unit_id,),
    )
    for ir in inbox_rows:
        if ir.get("asset_id"):
            excluded_asset_ids.add(str(ir["asset_id"]))

    for asset in assets_by_id.values():
        if asset["id"] in used_asset_ids or asset["id"] in excluded_asset_ids:
            continue
        meta = asset.get("extracted_meta") or {}
        # 非当前绑定的交付物/签字件历史残留不兜底塞进 13-其他佐证/
        if meta.get("deliverable_key") or meta.get("signed_for"):
            continue
        ckey = str(meta.get("collection_key") or "").strip()
        if not ckey:
            # 兜底规则：发票号非空进 invoices；普通照片进 photos_activity；其余进 extra_evidence
            if str(asset.get("invoice_no") or "").strip():
                ckey = "invoices"
            elif asset.get("media_kind") == "photo":
                ckey = "photos_activity"
            else:
                ckey = "extra_evidence"
        # 若集合不在当前 profile（如 group_session 未列 extra_evidence），退回任意匹配的导出目录或原目录名
        export_dir = collection_dirs.get(ckey)
        if not export_dir:
            if ckey in spec_by_key:
                export_dir = str(spec_by_key[ckey].get("export_dir") or "")
            elif ckey == "photos_material":
                export_dir = "10-物资照片资料"
            elif ckey == "photos_activity":
                export_dir = "11-活动照片资料"
            elif ckey == "invoices":
                export_dir = "12-发票"
            else:
                export_dir = "13-其他佐证"
        safe_name = _safe_segment(str(asset.get("orig_filename") or asset["id"]))
        rel = _unique_rel_path(f"{_safe_segment(export_dir)}/{safe_name}", taken)
        plan.append(
            {
                "rel_path": rel,
                "asset_id": asset["id"],
                "blob_rel_path": asset["blob_rel_path"],
                "orig_filename": asset["orig_filename"],
                "deliverable_key": ckey,
                "role": "collection",
            }
        )

    return plan


def _write_blob_to_zip(zf: zipfile.ZipFile, arcname: str, rel_path: str, blobs_root: Path | str | None) -> None:
    abs_path = _blobs.blob_abs_path(rel_path, blobs_root=blobs_root)
    if abs_path.is_file():
        zf.write(abs_path, arcname=arcname)
    else:
        zf.writestr(arcname, _blobs.read_blob(rel_path, blobs_root=blobs_root))


def _unit_needs_auto_catalog(
    conn: Any,
    unit: dict[str, Any],
    plan: list[dict[str, Any]],
) -> bool:
    """检查单元导出包是否需要即时生成并附带 `活动目录.docx`（不覆盖已保存/精修的定稿，跳过 na 与 case）。"""
    if any(e.get("deliverable_key") == _catalog.CATALOG_DELIVERABLE_KEY and e.get("role") == "primary" for e in plan):
        return False
    na_set = {str(x).strip() for x in (unit.get("na_deliverables") or []) if str(x).strip()}
    if _catalog.CATALOG_DELIVERABLE_KEY in na_set:
        return False
    proj = _repo.get_project(conn, unit["project_id"]) or {}
    suite_name = str(proj.get("suite_id") or suites.DEFAULT_SUITE_NAME)
    profile = suites.suite_unit_profile(suite_name, unit_kind=str(unit.get("unit_kind") or "activity"))
    return any(str(s.get("key") or "") == _catalog.CATALOG_DELIVERABLE_KEY for s in (profile.get("deliverables") or []))


def export_unit_zip(
    conn: Any,
    unit_id: str,
    target: Path | str | BytesIO,
    *,
    blobs_root: Path | str | None = None,
    include_catalog: bool = True,
) -> dict[str, Any]:
    """将单个服务单元打包为标准中文编号目录 ZIP（流式写入磁盘目标，原子落盘）。"""
    import os
    import tempfile

    unit = _repo.get_unit(conn, unit_id)
    if unit is None:
        raise FileNotFoundError(f"服务单元不存在：{unit_id}")
    root_name = _unit_export_folder_name(unit)
    plan = build_unit_export_plan(conn, unit_id)
    auto_catalog_bytes: bytes | None = None
    if include_catalog and _unit_needs_auto_catalog(conn, unit, plan):
        auto_catalog_bytes, _ctx = _catalog.render_unit_catalog_docx(conn, unit_id)

    files_list = ([_catalog.CATALOG_FILENAME] if auto_catalog_bytes is not None else []) + [e["rel_path"] for e in plan]

    if isinstance(target, (Path, str)):
        dst = Path(target)
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".sw-zip-", suffix=".zip", dir=str(dst.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                if auto_catalog_bytes is not None:
                    zf.writestr(f"{root_name}/{_catalog.CATALOG_FILENAME}", auto_catalog_bytes)
                for entry in plan:
                    _write_blob_to_zip(zf, f"{root_name}/{entry['rel_path']}", entry["blob_rel_path"], blobs_root)
            os.replace(tmp_path, dst)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    else:
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if auto_catalog_bytes is not None:
                zf.writestr(f"{root_name}/{_catalog.CATALOG_FILENAME}", auto_catalog_bytes)
            for entry in plan:
                _write_blob_to_zip(zf, f"{root_name}/{entry['rel_path']}", entry["blob_rel_path"], blobs_root)
    return {
        "unit_id": unit_id,
        "root_name": root_name,
        "file_count": len(files_list),
        "files": files_list,
    }


def _render_self_eval_markdown(
    project: dict[str, Any],
    proj_specs: list[dict[str, Any]],
    proj_dlvs: dict[str, dict[str, Any]],
    unit_summaries: list[dict[str, Any]],
) -> str:
    proj_ok = sum(1 for s in proj_specs if s.get("key") in proj_dlvs)
    lines = [
        f"# {project.get('name') or project.get('slug')} · 材料完备度自评报告",
        "",
        f"- 项目编号前缀：{project.get('code_prefix') or '—'}",
        f"- 执行周期：{project.get('period_start') or '—'} 至 {project.get('period_end') or '—'}",
        f"- 项目级档案：{proj_ok}/{len(proj_specs)} 项已归档",
        f"- 服务单元总数：{len(unit_summaries)} 项",
        "",
        "## 一、项目级档案",
        "",
        "| 序号 | 档案名称 | 导出目录 | 状态 |",
        "| --- | --- | --- | --- |",
    ]
    for spec in proj_specs:
        k = str(spec.get("key") or "")
        st = "已归档" if k in proj_dlvs else "缺失"
        lines.append(f"| {spec.get('seq', '')} | {spec.get('name', k)} | {spec.get('export_dir', '其他')} | {st} |")

    lines += [
        "",
        "## 二、服务单元归档概览",
        "",
        "| 序号 | 类型 | 标题 | 编号 | 审阅状态 | 导出文件数 |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for u in unit_summaries:
        lines.append(
            f"| {u['seq_no']:02d} | {u['unit_kind']} | {u['title']} | {u['code'] or '—'} "
            f"| {u['workflow_stage']} | {u['file_count']} |"
        )
    lines.append("")
    return "\n".join(lines)


def export_project_zip(
    conn: Any,
    project_id: str,
    target: Path | str | BytesIO,
    *,
    blobs_root: Path | str | None = None,
    date_start: str | None = None,
    date_end: str | None = None,
    unit_ids: list[str] | None = None,
    include_catalog: bool = True,
) -> dict[str, Any]:
    """将整项目按 `方案/协议/报告/其他` + `活动/<seq>-<title>/` 实时物化为验收 ZIP，含自评报告。"""
    proj = _repo.get_project(conn, project_id)
    if proj is None:
        raise FileNotFoundError(f"项目不存在：{project_id}")
    pid = proj["id"]
    suite_name = str(proj.get("suite_id") or "default")
    proj_specs = suites.suite_project_deliverables(suite_name)
    spec_by_key = {str(s["key"]): s for s in proj_specs if s.get("key")}

    proj_dlvs = _repo.list_deliverables(conn, pid, project_level_only=True)
    proj_dlv_by_key = {str(d["deliverable_key"]): d for d in proj_dlvs}

    taken: set[str] = set()
    written_files: list[str] = []
    unit_summaries: list[dict[str, Any]] = []

    import os
    import tempfile

    def _fill_project_zip(zf: zipfile.ZipFile) -> None:
        # 1. 项目级四目录文件
        for dlv in proj_dlvs:
            aid = dlv.get("current_asset_id")
            if not aid:
                continue
            asset = _blobs.get_asset(conn, aid)
            if not asset:
                continue
            spec = spec_by_key.get(str(dlv["deliverable_key"]), {})
            meta = asset.get("extracted_meta") or {}
            subdir = str(meta.get("export_dir") or spec.get("export_dir") or "其他")
            fname = _safe_segment(str(asset.get("orig_filename") or f"{dlv['deliverable_key']}.bin"))
            rel = _unique_rel_path(f"{_safe_segment(subdir)}/{fname}", taken)
            _write_blob_to_zip(zf, rel, asset["blob_rel_path"], blobs_root)
            written_files.append(rel)

        # 2. 服务单元（支持按起止日期或勾选 unit_ids 导出阶段验收包）
        units = _repo.list_units(conn, pid)
        uid_filter = {str(x).strip() for x in unit_ids if str(x).strip()} if unit_ids else None
        ds = str(date_start or "").strip()
        de = str(date_end or "").strip()
        if uid_filter is not None or ds or de:
            filtered: list[dict[str, Any]] = []
            for u in units:
                if uid_filter is not None and u["id"] not in uid_filter:
                    continue
                if ds or de:
                    uf = _repo.get_unit_facts(conn, u["id"]) or {}
                    occ = str(uf.get("occurred_date") or "").strip()
                    if not occ:
                        continue
                    if ds and occ < ds:
                        continue
                    if de and occ > de:
                        continue
                filtered.append(u)
            units = filtered
        used_folders: set[str] = set()
        for u in units:
            base_folder = _unit_export_folder_name(u)
            folder = base_folder
            seq = 2
            while folder in used_folders:
                folder = f"{base_folder}({seq})"
                seq += 1
            used_folders.add(folder)
            plan = build_unit_export_plan(conn, u["id"])
            unit_file_count = len(plan)
            if include_catalog and _unit_needs_auto_catalog(conn, u, plan):
                cat_bytes, _ctx = _catalog.render_unit_catalog_docx(conn, u["id"])
                rel = _unique_rel_path(f"活动/{folder}/{_catalog.CATALOG_FILENAME}", taken)
                zf.writestr(rel, cat_bytes)
                written_files.append(rel)
                unit_file_count += 1
            for entry in plan:
                rel = _unique_rel_path(f"活动/{folder}/{entry['rel_path']}", taken)
                _write_blob_to_zip(zf, rel, entry["blob_rel_path"], blobs_root)
                written_files.append(rel)
            unit_summaries.append(
                {
                    "unit_id": u["id"],
                    "seq_no": int(u.get("seq_no") or 1),
                    "unit_kind": str(u.get("unit_kind") or "activity"),
                    "title": str(u.get("title") or ""),
                    "code": str(u.get("code") or ""),
                    "workflow_stage": str(u.get("workflow_stage") or "draft"),
                    "file_count": unit_file_count,
                }
            )

        # 3. 自动生成 00-项目材料完备度自评报告.md
        report_md = _render_self_eval_markdown(proj, proj_specs, proj_dlv_by_key, unit_summaries)
        zf.writestr("00-项目材料完备度自评报告.md", report_md.encode("utf-8"))
        written_files.append("00-项目材料完备度自评报告.md")

    if isinstance(target, (Path, str)):
        dst = Path(target)
        dst.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(prefix=".sw-pzip-", suffix=".zip", dir=str(dst.parent))
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                _fill_project_zip(zf)
            os.replace(tmp_path, dst)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
    else:
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            _fill_project_zip(zf)

    return {
        "project_id": pid,
        "file_count": len(written_files),
        "unit_count": len(unit_summaries),
        "project_deliverable_count": len(proj_dlv_by_key),
        "files": written_files,
    }
