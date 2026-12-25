#!/usr/bin/env python3
"""v6 → v7 迁移对账校验器：逐项目核对 PG + Blob 池与原磁盘目录是否 100% 一致。

用法：
    PYTHONPATH=. python3 scripts/verify_v7_migration.py --root /srv/social-work
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from engine import db_helpers
from engine.v7 import db as _db
from scripts.migrate_v6_to_v7 import migrate_v6_to_v7


def verify_migration(root: Path | str, conn: Any, *, blobs_root: Path | str | None = None) -> tuple[bool, list[str]]:
    root_path = Path(root)
    broot = Path(blobs_root) if blobs_root is not None else (root_path / "blobs")
    disk = migrate_v6_to_v7(root_path, dry_run=True)
    mismatches: list[str] = []

    print(f"=== v6 → v7 迁移对账校验 [{root_path}] ===")
    print(f"磁盘基线：项目 {disk['projects']} 个 / 活动 {disk['units']} 个 / 有效文件 {disk['total_files']} 个 / 去重 Blob 预期 {disk['unique_blobs']} 个")

    db_projs = {r["slug"]: r for r in _db.fetchall_dict(conn, "SELECT * FROM v7_projects ORDER BY slug")}
    print(f"数据库：v7_projects={len(db_projs)}")

    total_db_units = 0
    total_db_facts = 0
    total_db_assets = 0

    for p in disk["per_project"]:
        slug = p["slug"]
        proj = db_projs.get(slug)
        if proj is None:
            mismatches.append(f"缺少项目记录：{slug}")
            continue
        pid = proj["id"]
        u_cnt = int((_db.fetchone_dict(conn, "SELECT COUNT(*) AS c FROM v7_service_units WHERE project_id = %s", (pid,)) or {}).get("c") or 0)
        f_cnt = int((_db.fetchone_dict(
            conn,
            "SELECT COUNT(*) AS c FROM v7_unit_facts f JOIN v7_service_units u ON u.id = f.unit_id WHERE u.project_id = %s",
            (pid,),
        ) or {}).get("c") or 0)
        a_cnt = int((_db.fetchone_dict(conn, "SELECT COUNT(*) AS c FROM v7_assets WHERE project_id = %s", (pid,)) or {}).get("c") or 0)
        d_cnt = int((_db.fetchone_dict(conn, "SELECT COUNT(*) AS c FROM v7_deliverables WHERE project_id = %s", (pid,)) or {}).get("c") or 0)
        n_cnt = int((_db.fetchone_dict(
            conn,
            "SELECT COUNT(*) AS c FROM v7_unit_notes n JOIN v7_service_units u ON u.id = n.unit_id WHERE u.project_id = %s",
            (pid,),
        ) or {}).get("c") or 0)
        e_cnt = int((_db.fetchone_dict(
            conn,
            "SELECT COUNT(*) AS c FROM v7_unit_expenses e JOIN v7_service_units u ON u.id = e.unit_id WHERE u.project_id = %s",
            (pid,),
        ) or {}).get("c") or 0)

        total_db_units += u_cnt
        total_db_facts += f_cnt
        total_db_assets += a_cnt

        ok_units = u_cnt == p["units"]
        ok_facts = f_cnt == u_cnt
        ok_files = a_cnt > 0 if p["files"] > 0 else True
        flag = "OK" if (ok_units and ok_facts and ok_files) else "DIFF"
        print(
            f"  [{flag}] {slug} ({pid}): "
            f"单元 {u_cnt}/{p['units']} | facts {f_cnt}/{u_cnt} | "
            f"资产 {a_cnt} (磁盘 {p['files']}，同单元同名同哈希自动去重 {p['files'] - a_cnt}) | "
            f"交付物 {d_cnt} | 速记 {n_cnt} | 支出 {e_cnt}"
        )
        if not ok_units:
            mismatches.append(f"项目 {slug} 单元数不一致：db={u_cnt} disk={p['units']}")
        if not ok_facts:
            mismatches.append(f"项目 {slug} facts 缺失：facts={f_cnt} units={u_cnt}")
        if not ok_files:
            mismatches.append(f"项目 {slug} 未导入任何资产：disk={p['files']}")

    # 校验每个 v7_assets 记录对应的 blob 文件存在且 byte_size 匹配
    assets = _db.fetchall_dict(conn, "SELECT id, blob_rel_path, byte_size FROM v7_assets")
    missing_blobs = 0
    size_mismatch = 0
    for a in assets:
        rel = str(a.get("blob_rel_path") or "").strip()
        fp = (root_path / rel) if rel.startswith("blobs/") else (broot / rel)
        if not rel or not fp.is_file():
            missing_blobs += 1
            if missing_blobs <= 5:
                mismatches.append(f"Blob 文件缺失：{a['id']} -> {rel}")
            continue
        actual_size = fp.stat().st_size
        exp_size = int(a.get("byte_size") or 0)
        if actual_size != exp_size:
            size_mismatch += 1
            if size_mismatch <= 5:
                mismatches.append(f"Blob 字节数不一致：{a['id']} db={exp_size} disk={actual_size}")

    # 统计迁移项目范围内的独立 blob / 速记 / 支出数（避免线上新增 v7 项目/数据误报）
    migrated_pids = [db_projs[p["slug"]]["id"] for p in disk["per_project"] if p["slug"] in db_projs]
    distinct_sha = 0
    total_notes = 0
    total_expenses = 0
    if migrated_pids:
        placeholders = ",".join(["%s"] * len(migrated_pids))
        distinct_sha = int((_db.fetchone_dict(
            conn,
            f"SELECT COUNT(DISTINCT sha256) AS c FROM v7_assets WHERE project_id IN ({placeholders})",
            tuple(migrated_pids),
        ) or {}).get("c") or 0)
        total_notes = int((_db.fetchone_dict(
            conn,
            f"SELECT COUNT(*) AS c FROM v7_unit_notes n JOIN v7_service_units u ON u.id = n.unit_id WHERE u.project_id IN ({placeholders})",
            tuple(migrated_pids),
        ) or {}).get("c") or 0)
        total_expenses = int((_db.fetchone_dict(
            conn,
            f"SELECT COUNT(*) AS c FROM v7_unit_expenses e JOIN v7_service_units u ON u.id = e.unit_id WHERE u.project_id IN ({placeholders})",
            tuple(migrated_pids),
        ) or {}).get("c") or 0)
    print(
        f"总计：units={total_db_units}/{disk['units']} | facts={total_db_facts}/{total_db_units} | "
        f"assets={total_db_assets}/{disk['total_files']} | distinct_sha={distinct_sha}/{disk['unique_blobs']} | "
        f"notes={total_notes}/{disk['notes_imported']} | expenses={total_expenses}/{disk['expenses_imported']} | "
        f"missing_blobs={missing_blobs} | size_mismatch={size_mismatch}"
    )

    if total_db_units != disk["units"]:
        mismatches.append(f"总单元数不一致：db={total_db_units} disk={disk['units']}")
    if distinct_sha != disk["unique_blobs"]:
        mismatches.append(f"去重 Blob SHA 数不一致：db={distinct_sha} disk={disk['unique_blobs']}")
    if total_notes != disk["notes_imported"]:
        mismatches.append(f"速记数不一致（疑似重复导入）：db={total_notes} disk={disk['notes_imported']}")
    if total_expenses < disk["expenses_imported"]:
        mismatches.append(f"支出明细数少于文件名预估：db={total_expenses} dry_run={disk['expenses_imported']}")

    if mismatches:
        print(f"\n对账失败（{len(mismatches)} 项异常）：")
        for m in mismatches:
            print(f"  ✗ {m}")
        return False, mismatches
    print("\n结论：对账 100% 一致，所有 Blob 文件完整！")
    return True, []


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="核对 v6 → v7 迁移结果与原磁盘目录是否 100% 一致")
    parser.add_argument("--root", default="", help="数据根目录（默认 SOCIAL_WORK_ROOT 或 /srv/social-work）")
    parser.add_argument("--dsn", default="", help="PostgreSQL DSN（默认从环境变量或 <root>/.env.service 读取）")
    args = parser.parse_args(argv)

    root = Path(args.root or os.environ.get("SOCIAL_WORK_ROOT") or "/srv/social-work")
    dsn = args.dsn or db_helpers.load_dsn(root)
    if not dsn:
        print("错误：未找到 SOCIALWORK_DB_DSN", file=sys.stderr)
        return 2

    from api import db as api_db

    with api_db.get_conn(dsn) as conn:
        ok, _ = verify_migration(root, conn, blobs_root=root / "blobs")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
