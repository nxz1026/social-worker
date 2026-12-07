"""轻量数据库辅助：DSN 解析与项目权限查询。

供 scripts/ 等离线工具复用，避免引入 FastAPI 运行时依赖。
"""
from __future__ import annotations

import os
from pathlib import Path


def load_dsn(root: str | Path) -> str:
    """取 PG 连接串：环境变量 > <root>/.env.service > <root>/.env。"""
    dsn = os.environ.get("SOCIALWORK_DB_DSN", "").strip()
    if dsn:
        return dsn
    for name in (".env.service", ".env"):
        p = Path(root) / name
        try:
            for line in p.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("SOCIALWORK_DB_DSN="):
                    return line.split("=", 1)[1].strip()
        except OSError:
            continue
    return ""


def list_write_projects(root: str | Path) -> set[str]:
    """返回至少有一个账号具备 access='write' 的项目名集合。"""
    dsn = load_dsn(root)
    if not dsn:
        raise RuntimeError("未配置 SOCIALWORK_DB_DSN，无法校验项目写权限")
    import psycopg
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT DISTINCT project FROM user_projects WHERE access = 'write'")
        return {str(row[0]) for row in cur.fetchall()}
