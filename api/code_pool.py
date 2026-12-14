"""全机构统一的活动编号号池（数据库表 activity_codes）。

为什么要有这张表（2026-12-09 用户要求）：
编号流水以前按「本项目当天已有编号 +1」算，各项目各自从 001 起。
结果是同一天两个项目都发 `...-C-1209001`——完整编号因立项月不同而不重复，
但「当天第几场」这个含义在跨项目时被重复使用（分水惠和与惠民保障资金
12 月 9 日各自 1209001 就是这么来的）。用户要求：**全部项目统一一个号池**，
可以落到数据库。

规则：同一个「立项年 + 活动月日」内，流水号全机构连续递增，
与项目签约月（establish_month）无关。表里存全部已发编号，code 是主键，
分配时 INSERT 占位，撞主键就流水 +1 重试——并发建活动也不会撞。

磁盘 `活动/*/activity.yaml` 里的 code 仍是引用来源，表只是账本：
每次分配前把磁盘上出现、表里没有的编号幂等补登记（sync()），
所以手工改 yaml、从备份恢复、老项目都能自愈，不需要人工维护这张表。
"""
from __future__ import annotations

import logging
from pathlib import Path

import yaml

from engine import coding as _coding
from engine import projects as _projects

log = logging.getLogger("social-work.code_pool")

_DDL = """
CREATE TABLE IF NOT EXISTS activity_codes (
    code       TEXT PRIMARY KEY,
    project    TEXT NOT NULL,
    activity   TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
)
"""


def ensure_table(conn) -> None:
    """建表（幂等）。所有读写号池的入口都先调它，部署不需要单独跑迁移。"""
    with conn.cursor() as cur:
        cur.execute(_DDL)
        cur.execute(
            "CREATE INDEX IF NOT EXISTS idx_activity_codes_project "
            "ON activity_codes(project)")
    conn.commit()


def disk_codes() -> list[tuple[str, str, str]]:
    """扫全部项目磁盘上的编号：[(code, project, activity_dir)]。"""
    root = Path(_projects.PROJECTS_ROOT)
    out: list[tuple[str, str, str]] = []
    if not root.is_dir():
        return out
    for proj in sorted(root.iterdir()):
        if not proj.is_dir() or proj.name.startswith("."):
            continue
        act_root = proj / "活动"
        if not act_root.is_dir():
            continue
        for d in sorted(act_root.iterdir()):
            if not d.is_dir() or d.name.startswith("."):
                continue
            yaml_path = d / "activity.yaml"
            if not yaml_path.is_file():
                continue
            try:
                data = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
            except Exception:
                continue
            code = str(data.get("code") or "").strip()
            if code:
                out.append((code, proj.name, d.name))
    return out


def sync(conn, rows: list[tuple[str, str, str]] | None = None) -> int:
    """把磁盘上已有、表里没有的编号补登记进来，返回新增条数。"""
    if conn is None:
        return 0
    rows = disk_codes() if rows is None else rows
    if not rows:
        return 0
    added = 0
    with conn.cursor() as cur:
        for code, proj, act in rows:
            cur.execute(
                "INSERT INTO activity_codes(code, project, activity) VALUES(%s, %s, %s) "
                "ON CONFLICT (code) DO NOTHING", (code, proj, act))
            if cur.rowcount:
                added += cur.rowcount
    conn.commit()
    return added


def _same_day(parsed: dict, year: int, act_month: int, act_day: int) -> bool:
    return (parsed.get("act_day") is not None
            and parsed.get("year") == year
            and parsed.get("act_month") == act_month
            and parsed.get("act_day") == act_day)


def used_serials(conn, *, year: int, act_month: int, act_day: int,
                 prefix: str = _coding.ORG_PREFIX,
                 rows: list[tuple[str, str, str]] | None = None) -> set[int]:
    """当天已用的流水号（同机构前缀内跨项目，不含 establish_month 维度）。"""
    org_prefix = _coding.normalize_prefix(prefix)
    codes: list[str] = []
    if conn is not None:
        ensure_table(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT code FROM activity_codes WHERE code LIKE %s",
                        (f"{org_prefix}{year}%",))
            codes = [r[0] for r in cur.fetchall()]
    else:
        codes = [c for c, _p, _a in (rows if rows is not None else disk_codes())]
    used: set[int] = set()
    for code in codes:
        try:
            parsed = _coding.parse_code(code)
        except ValueError:
            continue
        if parsed.get("prefix") != org_prefix:
            continue
        if _same_day(parsed, year, act_month, act_day):
            used.add(parsed["serial"])
    return used


def next_serial(conn, *, year: int, act_month: int, act_day: int,
                prefix: str = _coding.ORG_PREFIX,
                rows: list[tuple[str, str, str]] | None = None) -> int:
    """下一个可用流水（只算不占号，预览用）。

    先把磁盘上已有编号补登记进号池，否则预览看到的流水和真正分配的不一致
    （预览说 001、分配给 003）。
    """
    if conn is not None:
        ensure_table(conn)
        sync(conn, rows)
    used = used_serials(conn, year=year, act_month=act_month, act_day=act_day,
                        prefix=prefix, rows=rows)
    serial = 1
    while serial in used:
        serial += 1
    return serial


def allocate(conn, *, project: str, activity: str, year: int,
             establish_month: int, act_month: int, act_day: int,
             prefix: str = _coding.ORG_PREFIX,
             rows: list[tuple[str, str, str]] | None = None) -> str:
    """分配并占号，返回完整编号。

    conn 为 None（单元测试直调端点）时退回「只算磁盘、不占号」的老行为：
    仍能生成编号，只是没有并发保护。

    当天已用 > 999 场会抛 ValueError——编号格式只有 3 位流水，不能扩。
    """
    org_prefix = _coding.normalize_prefix(prefix)
    if conn is None:
        serial = next_serial(None, year=year, act_month=act_month,
                             act_day=act_day, prefix=org_prefix, rows=rows)
        return _coding.make_code(year=year, establish_month=establish_month,
                                 act_month=act_month, act_day=act_day,
                                 serial=serial, prefix=org_prefix)

    ensure_table(conn)
    sync(conn, rows)
    used = used_serials(conn, year=year, act_month=act_month, act_day=act_day,
                        prefix=org_prefix)
    serial = 1
    with conn.cursor() as cur:
        while serial <= 999:
            if serial in used:
                serial += 1
                continue
            code = _coding.make_code(year=year, establish_month=establish_month,
                                     act_month=act_month, act_day=act_day,
                                     serial=serial, prefix=org_prefix)
            cur.execute(
                "INSERT INTO activity_codes(code, project, activity) VALUES(%s, %s, %s) "
                "ON CONFLICT (code) DO NOTHING RETURNING code",
                (code, project, activity))
            if cur.fetchone():
                conn.commit()
                return code
            serial += 1          # 被别人抢先占用（并发），试下一个
    conn.rollback()
    raise ValueError(f"{act_month:02d} 月 {act_day:02d} 日的流水号已用满 999 个，"
                     f"无法再分配编号")


def release(conn, code: str) -> None:
    """撤销占号：活动目录没建成时把号码还回去。"""
    if conn is None:
        return
    ensure_table(conn)
    with conn.cursor() as cur:
        cur.execute("DELETE FROM activity_codes WHERE code = %s", (code,))
    conn.commit()
