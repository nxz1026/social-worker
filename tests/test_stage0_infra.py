"""Stage 0 地基加固单元测试：PG 连接池、编号 SQL 迁移、sw_tasks 孤儿回收/进度/超时、deploy.sh。"""
from __future__ import annotations

import subprocess
import time
from pathlib import Path

from api import db as db_mod
from api.shared import sw_tasks


class _FakeInfo:
    def __init__(self, status: int = 0):
        self.transaction_status = status


class _FakeCursor:
    def __init__(self, conn: "_FakeConn"):
        self.conn = conn
        self._rows = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql: str, params=None):
        s = " ".join(sql.split())
        self.conn.executed.append((s, params))
        if "SELECT version FROM schema_migrations" in s:
            self._rows = [(v,) for v in sorted(self.conn.applied)]
        elif s == "SELECT 1":
            self._rows = [(1,)]
        elif "INSERT INTO schema_migrations" in s and params:
            self.conn.applied.add(params[0])
        else:
            self._rows = []

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return list(self._rows)


class _FakeConn:
    def __init__(self, applied: set[str] | None = None):
        self.closed = False
        self.broken = False
        self.info = _FakeInfo(0)
        self.rollbacks = 0
        self.commits = 0
        self.executed: list[tuple[str, object]] = []
        self.applied = applied if applied is not None else set()

    def cursor(self):
        return _FakeCursor(self)

    def rollback(self):
        self.rollbacks += 1
        self.info.transaction_status = 0

    def commit(self):
        self.commits += 1

    def close(self):
        self.closed = True


def test_is_postgres_dsn():
    assert db_mod.is_postgres_dsn("postgresql://u:p@localhost/db")
    assert db_mod.is_postgres_dsn("postgres://u:p@127.0.0.1:5432/sw")
    assert db_mod.is_postgres_dsn("host=127.0.0.1 dbname=socialwork user=admin")
    assert not db_mod.is_postgres_dsn("sqlite:///:memory:")
    assert not db_mod.is_postgres_dsn(":memory:")
    assert not db_mod.is_postgres_dsn("")
    assert not db_mod.is_postgres_dsn(None)


def test_pool_reuse_rollback_and_eviction(monkeypatch):
    created: list[_FakeConn] = []

    def fake_connect(_dsn):
        c = _FakeConn()
        created.append(c)
        return c

    db_mod.close_pools()
    monkeypatch.setattr(db_mod.psycopg, "connect", fake_connect)
    monkeypatch.setattr(db_mod, "_ORIG_CONNECT", fake_connect)

    dsn = "postgresql://test/pool"
    with db_mod.get_conn(dsn) as c1:
        c1.info.transaction_status = 2  # INTRANS
    assert c1.rollbacks == 1
    assert not c1.closed

    # 第二次借出应复用 c1
    with db_mod.get_conn(dsn) as c2:
        assert c2 is c1
        c2.broken = True  # 模拟连接损坏
    assert c2.closed  # 归还时被剔除并关闭

    # 第三次借出应新建连接
    with db_mod.get_conn(dsn) as c3:
        assert c3 is not c1
    assert len(created) == 2

    db_mod.close_pools()
    assert c3.closed


def test_run_migrations_idempotent(tmp_path: Path, monkeypatch):
    (tmp_path / "001_init.sql").write_text("CREATE TABLE t1 (id int);", encoding="utf-8")
    (tmp_path / "002_idx.sql").write_text("CREATE INDEX i1 ON t1(id);", encoding="utf-8")

    applied: set[str] = set()
    conns: list[_FakeConn] = []

    def fake_connect(_dsn):
        c = _FakeConn(applied=applied)
        conns.append(c)
        return c

    monkeypatch.setattr(db_mod.psycopg, "connect", fake_connect)

    # 非 PG DSN 直接跳过
    assert db_mod.run_migrations("sqlite:///:memory:", tmp_path) == []

    # 首次执行：按序应用 001、002
    first = db_mod.run_migrations("postgresql://test/mig", tmp_path)
    assert first == ["001_init.sql", "002_idx.sql"]
    assert applied == {"001_init.sql", "002_idx.sql"}

    # 二次执行：幂等，不再重复应用
    second = db_mod.run_migrations("postgresql://test/mig", tmp_path)
    assert second == []


def test_sw_tasks_progress_orphan_recovery_and_timeout(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "tasks.sqlite3"
    monkeypatch.setenv("SOCIALWORK_TASKS_DB", str(db_file))

    # 1. 手工插入一条模拟重启前遗留的 running 孤儿任务，以及一条已完成任务
    now = time.time()
    sw_tasks._insert_task("orphan01", 1, 300.0, now - 60)
    sw_tasks._mark_running("orphan01", now - 50)
    sw_tasks._insert_task("done0001", 1, 300.0, now - 60)
    sw_tasks._mark_done("done0001", '{"ok": true}', now - 40)

    recovered = sw_tasks.recover_orphaned_tasks()
    assert recovered == 1
    orphan = sw_tasks.get_task("orphan01")
    assert orphan is not None
    assert orphan["status"] == "failed"
    assert "重启" in (orphan["error"] or "")
    done = sw_tasks.get_task("done0001")
    assert done is not None and done["status"] == "done"

    # 2. 进度更新
    sw_tasks._insert_task("prog0001", 2, 300.0, now)
    sw_tasks._mark_running("prog0001", now)
    sw_tasks.update_task_progress("prog0001", "正在调用模型", 55)
    prog = sw_tasks.get_task("prog0001")
    assert prog is not None
    assert prog["stage"] == "正在调用模型"
    assert prog["percent"] == 55

    # 3. 超时自动收敛为 failed
    sw_tasks._insert_task("slow0001", 2, 1.0, now - 10)
    sw_tasks._mark_running("slow0001", now - 10)
    slow = sw_tasks.get_task("slow0001")
    assert slow is not None
    assert slow["status"] == "failed"
    assert "超时" in (slow["error"] or "")


def test_deploy_script_hardening():
    repo = Path(__file__).resolve().parent.parent
    deploy = repo / "deploy.sh"
    text = deploy.read_text(encoding="utf-8")
    assert "migrations" in text
    assert "rollback_prod" in text
    assert "-maxdepth 1" not in text
    res = subprocess.run(["bash", "-n", str(deploy)], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
