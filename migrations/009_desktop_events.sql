-- 009_desktop_events.sql
-- 桌面客户端实时事件队列（飞书采集回流 / 督导审阅通知），幂等 DDL。

CREATE TABLE IF NOT EXISTS desktop_events (
    id           bigserial PRIMARY KEY,
    user_id      int NOT NULL,
    kind         text NOT NULL,
    title        text NOT NULL,
    body         text NOT NULL DEFAULT '',
    route        text NOT NULL DEFAULT '',
    payload      jsonb NOT NULL DEFAULT '{}'::jsonb,
    delivered_at timestamptz,
    created_at   timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_desktop_events_user_pending
    ON desktop_events (user_id, delivered_at, created_at ASC);
