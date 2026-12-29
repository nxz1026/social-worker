"""PostgreSQL 连接池与编号 SQL 迁移机制（零额外第三方依赖）。

- 连接池：基于线程安全 LIFO 队列按 DSN 复用 psycopg 连接，归还前自动回滚未提交事务
  并剔除已关闭/损坏连接；测试环境若 monkeypatch 了 psycopg.connect 或使用非 PG DSN，
  自动绕过池直连，保证既有单元测试零破坏。
- 编号 SQL 迁移：读取仓库根目录 `migrations/*.sql`（按文件名排序），在 PG 咨询锁保护下
  幂等执行并登记至 `schema_migrations` 表。
"""
from __future__ import annotations

import contextlib
import logging
import queue
import threading
from pathlib import Path
from typing import Iterator

import psycopg

log = logging.getLogger("socialwork.db")

_ORIG_CONNECT = psycopg.connect
_POOL_LOCK = threading.Lock()
_POOLS: dict[str, queue.LifoQueue] = {}
_SEMS: dict[str, threading.BoundedSemaphore] = {}
_DEFAULT_MAX_SIZE = 16
_MIGRATION_LOCK_KEY = 73829104

_REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MIGRATIONS_DIR = _REPO_ROOT / "migrations"


def is_postgres_dsn(dsn: str | None) -> bool:
    """判断 DSN 是否指向 PostgreSQL（排除 sqlite:// 与空值）。"""
    raw = str(dsn or "").strip()
    if not raw:
        return False
    low = raw.lower()
    if low.startswith("sqlite:") or low == ":memory:":
        return False
    return (
        low.startswith("postgres://")
        or low.startswith("postgresql://")
        or "dbname=" in low
        or "host=" in low
    )


def _is_healthy(conn) -> bool:
    """检查 psycopg 连接是否仍然可用。"""
    if conn is None:
        return False
    if getattr(conn, "closed", False) or getattr(conn, "broken", False):
        return False
    return True


def _conn_ping_ok(conn) -> bool:
    """探测连接是否真正可用；执行 SELECT 1 后立即 rollback，避免借出即 IDLE IN TRANSACTION。"""
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        conn.rollback()
        return True
    except Exception:
        return False


def _clean_for_reuse(conn) -> bool:
    """归还连接前清理未提交事务；若连接已损坏返回 False。"""
    if not _is_healthy(conn):
        return False
    try:
        info = getattr(conn, "info", None)
        status = getattr(info, "transaction_status", None)
        # psycopg.pq.TransactionStatus.IDLE == 0；非 IDLE 时强制回滚，避免污染下一次请求
        if status is not None and int(status) != 0:
            conn.rollback()
    except Exception:
        return False
    return _is_healthy(conn)


def _pool_for(dsn: str, max_size: int = _DEFAULT_MAX_SIZE) -> tuple[queue.LifoQueue, threading.BoundedSemaphore]:
    with _POOL_LOCK:
        pool = _POOLS.get(dsn)
        sem = _SEMS.get(dsn)
        if pool is None or sem is None:
            pool = queue.LifoQueue(maxsize=max_size)
            sem = threading.BoundedSemaphore(value=max_size)
            _POOLS[dsn] = pool
            _SEMS[dsn] = sem
        return pool, sem


def checkout_conn(dsn: str):
    """从连接池借出一条可用连接（限制最大活跃连接数防打爆 PG max_connections）。"""
    if psycopg.connect is not _ORIG_CONNECT:
        return psycopg.connect(dsn)
    pool, sem = _pool_for(dsn)
    if not sem.acquire(timeout=15):
        raise RuntimeError("数据库连接池已满，请稍后重试")
    try:
        while True:
            try:
                conn = pool.get_nowait()
            except queue.Empty:
                break
            if _is_healthy(conn) and _conn_ping_ok(conn):
                return conn
            try:
                conn.close()
            except Exception:
                pass
        return psycopg.connect(dsn)
    except Exception:
        sem.release()
        raise


def return_conn(dsn: str, conn) -> None:
    """将连接归还连接池；损坏或池满时安全关闭。"""
    if conn is None:
        return
    if psycopg.connect is not _ORIG_CONNECT:
        try:
            conn.close()
        except Exception:
            pass
        return
    pool, sem = _pool_for(dsn)
    try:
        if _clean_for_reuse(conn):
            try:
                pool.put_nowait(conn)
                return
            except queue.Full:
                pass
        try:
            conn.close()
        except Exception:
            pass
    finally:
        try:
            sem.release()
        except ValueError:
            pass


@contextlib.contextmanager
def get_conn(dsn: str) -> Iterator:
    """上下文管理器：从池借用连接并在退出时归还。"""
    conn = checkout_conn(dsn)
    try:
        yield conn
    except Exception:
        try:
            if _is_healthy(conn):
                conn.rollback()
        except Exception:
            pass
        raise
    finally:
        return_conn(dsn, conn)


def close_pools() -> None:
    """关闭并清空所有缓存连接（应用退出或测试清理时调用）。"""
    with _POOL_LOCK:
        pools = list(_POOLS.values())
        _POOLS.clear()
    for pool in pools:
        while True:
            try:
                conn = pool.get_nowait()
            except queue.Empty:
                break
            try:
                conn.close()
            except Exception:
                pass


def run_migrations(
    dsn: str,
    migrations_dir: Path | str | None = None,
) -> list[str]:
    """按文件名顺序幂等执行未应用的 `migrations/*.sql`。

    仅在 PostgreSQL DSN 下执行；返回本次新应用的迁移文件名列表。
    """
    if not is_postgres_dsn(dsn):
        return []
    mdir = Path(migrations_dir) if migrations_dir is not None else DEFAULT_MIGRATIONS_DIR
    if not mdir.is_dir():
        return []
    files = sorted(p for p in mdir.glob("*.sql") if p.is_file())
    if not files:
        return []

    applied_now: list[str] = []
    # 使用独立非池化连接承载会话级 pg_advisory_lock，确保异常回滚后强制 close，绝不将持锁连接归还连接池
    conn = psycopg.connect(dsn, connect_timeout=10)
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_lock(%s)", (_MIGRATION_LOCK_KEY,))
        conn.commit()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS schema_migrations (
                        version TEXT PRIMARY KEY,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                    """
                )
                cur.execute("SELECT version FROM schema_migrations")
                done = {row[0] for row in cur.fetchall()}
            conn.commit()

            for path in files:
                ver = path.name
                if ver in done:
                    continue
                sql = path.read_text(encoding="utf-8").strip()
                with conn.cursor() as cur:
                    if sql:
                        cur.execute(sql)
                    cur.execute(
                        "INSERT INTO schema_migrations (version) VALUES (%s) "
                        "ON CONFLICT (version) DO NOTHING",
                        (ver,),
                    )
                conn.commit()
                applied_now.append(ver)
                log.info("已应用数据库迁移：%s", ver)
        finally:
            try:
                conn.rollback()
            except Exception:
                pass
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT pg_advisory_unlock(%s)", (_MIGRATION_LOCK_KEY,))
                conn.commit()
            except Exception as exc:
                log.warning("释放迁移咨询锁失败：%s", exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    return applied_now
