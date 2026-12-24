-- 008_client_telemetry.sql
-- 桌面客户端自动日志上报与安全白名单远程调试指令表（幂等 DDL）。

CREATE TABLE IF NOT EXISTS client_logs (
    id          bigserial PRIMARY KEY,
    user_id     int,
    client_id   text NOT NULL,
    app_version text NOT NULL DEFAULT '',
    os_info     text NOT NULL DEFAULT '',
    level       text NOT NULL DEFAULT 'info',
    category    text NOT NULL DEFAULT 'general',
    message     text NOT NULL DEFAULT '',
    detail      jsonb NOT NULL DEFAULT '{}'::jsonb,
    ts          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_client_logs_client_ts
    ON client_logs (client_id, ts DESC);

CREATE INDEX IF NOT EXISTS idx_client_logs_level_ts
    ON client_logs (level, ts DESC);

CREATE TABLE IF NOT EXISTS client_debug_commands (
    id           text PRIMARY KEY,
    client_id    text NOT NULL,
    command      text NOT NULL,
    payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
    status       text NOT NULL DEFAULT 'pending',
    result       jsonb,
    created_at   timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz
);

CREATE INDEX IF NOT EXISTS idx_client_debug_client_status
    ON client_debug_commands (client_id, status, created_at ASC);
