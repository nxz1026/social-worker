#!/usr/bin/env bash
# 一键全绿测试护栏：自动启停隔离临时 PostgreSQL（端口 54331），
# 初始化基础表并执行 migrations/*.sql，然后跑 pytest。
#
# 用法：
#   ./scripts/run_tests.sh                      # 跑全量 tests/
#   ./scripts/run_tests.sh tests/test_people.py # 传任意 pytest 参数
set -euo pipefail

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PG_PORT="${SW_TEST_PG_PORT:-54331}"
PG_USER="sw"
PG_DB="swtest"
PG_DIR="$(mktemp -d /tmp/sw-test-pg-XXXXXX)"
PG_BIN="$(command -v initdb >/dev/null 2>&1 && dirname "$(command -v initdb)" || ls -d /usr/lib/postgresql/*/bin | sort -V | tail -n1)"

cleanup() {
    if [ -f "$PG_DIR/data/postmaster.pid" ]; then
        "$PG_BIN/pg_ctl" -D "$PG_DIR/data" -m fast stop >/dev/null 2>&1 || true
    fi
    rm -rf "$PG_DIR"
}
trap cleanup EXIT

"$PG_BIN/initdb" -D "$PG_DIR/data" -U "$PG_USER" --auth=trust -E UTF8 >/dev/null 2>&1
"$PG_BIN/pg_ctl" -D "$PG_DIR/data" \
    -o "-p $PG_PORT -k $PG_DIR -c listen_addresses=127.0.0.1" \
    -l "$PG_DIR/pg.log" start >/dev/null
"$PG_BIN/createdb" -h 127.0.0.1 -p "$PG_PORT" -U "$PG_USER" "$PG_DB"

export SW_TEST_PG_DSN="host=127.0.0.1 port=$PG_PORT user=$PG_USER dbname=$PG_DB"
export SOCIALWORK_DB_DSN="$SW_TEST_PG_DSN"

cd "$REPO"
python3 - <<'EOF'
import os
import psycopg
from api.db import run_migrations

dsn = os.environ["SOCIALWORK_DB_DSN"]
BASE_SCHEMA = """
CREATE TABLE IF NOT EXISTS users(
  id serial PRIMARY KEY,
  username text UNIQUE NOT NULL,
  password_hash text NOT NULL DEFAULT '',
  real_name text DEFAULT '',
  role text NOT NULL CHECK (role IN ('admin','editor','viewer')),
  enabled boolean DEFAULT true,
  created_at timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS user_projects(
  user_id int REFERENCES users(id) ON DELETE CASCADE,
  project text NOT NULL,
  access text NOT NULL DEFAULT 'write',
  PRIMARY KEY(user_id, project)
);
CREATE TABLE IF NOT EXISTS sessions(
  id serial PRIMARY KEY,
  user_id int REFERENCES users(id) ON DELETE CASCADE,
  token text UNIQUE NOT NULL,
  expires_at timestamptz NOT NULL,
  ip text, ua text,
  created_at timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS audit_log(
  id bigserial PRIMARY KEY,
  user_id int,
  action text NOT NULL,
  project text,
  target text,
  detail jsonb,
  ip text,
  ts timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS api_keys(
  id serial PRIMARY KEY,
  user_id int REFERENCES users(id) ON DELETE CASCADE,
  name text NOT NULL DEFAULT '',
  key_hash text NOT NULL DEFAULT '',
  key_prefix text NOT NULL DEFAULT '',
  scopes text[],
  expires_at timestamptz,
  revoked_at timestamptz,
  last_used_at timestamptz,
  created_at timestamptz DEFAULT now()
);
CREATE TABLE IF NOT EXISTS user_credentials(
  user_id int REFERENCES users(id) ON DELETE CASCADE,
  provider text NOT NULL,
  config_enc text NOT NULL,
  updated_at timestamptz DEFAULT now(),
  PRIMARY KEY(user_id, provider)
);
"""
with psycopg.connect(dsn) as conn:
    with conn.cursor() as cur:
        cur.execute(BASE_SCHEMA)
    conn.commit()
run_migrations(dsn)
EOF

if [ "$#" -eq 0 ]; then
    set -- tests
fi
python3 -m pytest "$@" -q -p no:cacheprovider
