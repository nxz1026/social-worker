-- 007_copilot_sessions.sql
-- 垂直业务 Copilot（Chat-First）：会话、消息历史与高风险待确认动作表。
-- 全部 DDL 幂等，可反复执行。

CREATE TABLE IF NOT EXISTS copilot_sessions (
    id              text PRIMARY KEY,
    user_id         int NOT NULL,
    title           text NOT NULL DEFAULT '',
    active_project  text NOT NULL DEFAULT '',
    active_activity text NOT NULL DEFAULT '',
    context         jsonb NOT NULL DEFAULT '{}'::jsonb,
    created_at      timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_copilot_sessions_user_updated
    ON copilot_sessions (user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS copilot_messages (
    id         bigserial PRIMARY KEY,
    session_id text NOT NULL REFERENCES copilot_sessions(id) ON DELETE CASCADE,
    role       text NOT NULL,
    content    text NOT NULL DEFAULT '',
    cards      jsonb NOT NULL DEFAULT '[]'::jsonb,
    tool_calls jsonb NOT NULL DEFAULT '[]'::jsonb,
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_copilot_messages_session_id
    ON copilot_messages (session_id, id ASC);

CREATE TABLE IF NOT EXISTS copilot_pending_actions (
    id          text PRIMARY KEY,
    session_id  text NOT NULL REFERENCES copilot_sessions(id) ON DELETE CASCADE,
    user_id     int NOT NULL,
    action_type text NOT NULL,
    summary     text NOT NULL DEFAULT '',
    payload     jsonb NOT NULL DEFAULT '{}'::jsonb,
    status      text NOT NULL DEFAULT 'pending',
    result      jsonb,
    created_at  timestamptz NOT NULL DEFAULT now(),
    resolved_at timestamptz
);

CREATE INDEX IF NOT EXISTS idx_copilot_pending_user_status
    ON copilot_pending_actions (user_id, status, created_at DESC);
