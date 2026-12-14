"""全机构编号号池（api/code_pool.py）。

背景（2026-12-09 用户要求）：流水以前按「本项目当天 +1」算，两个项目同一天
办活动各发 1209001。改成全机构一个号池，流水按「立项年 + 活动月日」跨项目连续。

这里用一个假的 DB 连接（主键冲突按真实语义模拟）覆盖分配/占号/补登记逻辑；
真库连不上也能跑。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))
os.environ.setdefault("SOCIAL_WORK_ROOT", str(REPO))

from api import code_pool  # noqa: E402
from engine import coding, projects as _projects  # noqa: E402


class _Cur:
    def __init__(self, conn):
        self.conn = conn
        self._last = []
        self.rowcount = 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        s = " ".join(str(sql).split())
        self._last = []
        self.rowcount = 0
        if s.startswith("CREATE TABLE") or s.startswith("CREATE INDEX"):
            self.conn.created = True
            return
        if s.startswith("INSERT INTO activity_codes"):
            code, proj, act = params
            if code in self.conn.rows:          # 主键冲突：DO NOTHING
                return
            self.conn.rows[code] = (proj, act)
            self.rowcount = 1
            if "RETURNING" in s:
                self._last = [(code,)]
            return
        if s.startswith("SELECT code FROM activity_codes WHERE code LIKE"):
            pat = str(params[0])
            if pat.startswith("%") and pat.endswith("%"):
                needle = pat.strip("%")
                self._last = sorted((c,) for c in self.conn.rows if needle in c)
            else:
                head = pat.rstrip("%")
                self._last = sorted((c,) for c in self.conn.rows if c.startswith(head))
            return
        if s.startswith("DELETE FROM activity_codes"):
            self.rowcount = 1 if self.conn.rows.pop(str(params[0]), None) else 0
            return
        raise AssertionError(f"未预期的 SQL：{s}")

    def fetchone(self):
        return self._last[0] if self._last else None

    def fetchall(self):
        return list(self._last)


class _Conn:
    """只实现号池用到的 SQL：表结构、主键冲突、按前缀查、删除。"""

    def __init__(self, rows=None):
        self.rows = dict(rows or {})
        self.created = False

    def cursor(self):
        return _Cur(self)

    def commit(self):
        pass

    def rollback(self):
        pass


@pytest.fixture
def root(tmp_path, monkeypatch):
    """两个项目各一个活动，编号分别落在同一天。"""
    proj_root = tmp_path / "projects"
    for proj, dirname, code in [
        ("惠民社区保障资金项目", "15-志愿服务-第二期", "CDYJR2026006-C-1209001"),
        ("分水惠和（自主实施）", "01-耕读记-第一期", "CDYJR2026007-C-1209002"),
    ]:
        d = proj_root / proj / "活动" / dirname
        d.mkdir(parents=True)
        (d / "activity.yaml").write_text(f"code: {code}\n", encoding="utf-8")
    monkeypatch.setattr(_projects, "PROJECTS_ROOT", str(proj_root))
    return proj_root


def test_disk_codes_scans_all_projects(root):
    codes = sorted(c for c, _p, _a in code_pool.disk_codes())
    assert codes == ["CDYJR2026006-C-1209001", "CDYJR2026007-C-1209002"]


def test_sync_is_idempotent(root):
    conn = _Conn()
    assert code_pool.sync(conn) == 2
    assert code_pool.sync(conn) == 0
    assert len(conn.rows) == 2


def test_serial_is_shared_across_projects(root):
    """006 和 007 项目共用一条流水：下一个是 003，不是各回 001。"""
    conn = _Conn()
    assert code_pool.next_serial(conn, year=2026, act_month=12, act_day=9) == 3


def test_serial_ignores_other_days(root):
    conn = _Conn()
    assert code_pool.next_serial(conn, year=2026, act_month=12, act_day=10) == 1


def test_allocate_occupies_and_continues(root):
    conn = _Conn()
    first = code_pool.allocate(conn, project="新项目", activity="01-x", year=2026,
                               establish_month=7, act_month=12, act_day=9)
    second = code_pool.allocate(conn, project="新项目", activity="02-x", year=2026,
                                establish_month=7, act_month=12, act_day=9)
    assert first == "CDYJR2026007-C-1209003"
    assert second == "CDYJR2026007-C-1209004"
    assert code_pool.used_serials(conn, year=2026, act_month=12, act_day=9) == {1, 2, 3, 4}


def test_allocate_skips_serial_taken_by_other_writer(root):
    """号池里已被别人占了 003，分配要跳过它。"""
    conn = _Conn({"CDYJR2026006-C-1209003": ("别的项目", "x")})
    code = code_pool.allocate(conn, project="新项目", activity="01-x", year=2026,
                              establish_month=7, act_month=12, act_day=9)
    assert code == "CDYJR2026007-C-1209004"


def test_allocate_without_conn_uses_disk(root):
    code = code_pool.allocate(None, project="新项目", activity="01-x", year=2026,
                              establish_month=7, act_month=12, act_day=9)
    assert code == "CDYJR2026007-C-1209003"


def test_release_returns_number(root):
    conn = _Conn()
    code = code_pool.allocate(conn, project="新项目", activity="01-x", year=2026,
                              establish_month=7, act_month=12, act_day=9)
    code_pool.release(conn, code)
    assert code_pool.next_serial(conn, year=2026, act_month=12, act_day=9) == 3


def test_allocate_raises_when_day_is_full(root):
    conn = _Conn({coding.make_code(year=2026, establish_month=6, act_month=12,
                                   act_day=9, serial=n): ("x", "y")
                  for n in range(1, 1000)})
    with pytest.raises(ValueError):
        code_pool.allocate(conn, project="新项目", activity="01-x", year=2026,
                           establish_month=7, act_month=12, act_day=9)


def test_make_code_still_accepts_pool_serial(root):
    """编号格式没变：流水仍是 3 位。"""
    code = code_pool.allocate(None, project="p", activity="a", year=2026,
                              establish_month=5, act_month=12, act_day=9)
    assert code.startswith("CDYJR2026005-C-1209")
    assert coding.parse_code(code)["serial"] == 3


def test_serial_is_shared_across_prefixes(root):
    """益嘉仁(CDYJR)与昱辰(CDYC)前半部分不同，但当天流水共用同一个号池。"""
    conn = _Conn()
    c1 = code_pool.allocate(conn, project="益嘉仁项目", activity="01-a", year=2026,
                            establish_month=5, act_month=12, act_day=21, prefix="CDYJR")
    c2 = code_pool.allocate(conn, project="昱辰项目", activity="01-b", year=2026,
                            establish_month=8, act_month=12, act_day=21, prefix="CDYC")
    c3 = code_pool.allocate(conn, project="益嘉仁项目", activity="02-c", year=2026,
                            establish_month=5, act_month=12, act_day=21, prefix="CDYJR")
    assert c1 == "CDYJR2026005-C-1221001"
    assert c2 == "CDYC2026008-C-1221002"
    assert c3 == "CDYJR2026005-C-1221003"
    assert code_pool.next_serial(conn, year=2026, act_month=12, act_day=21, prefix="CDYC") == 4
    assert code_pool.next_serial(conn, year=2026, act_month=12, act_day=21, prefix="CDYJR") == 4
