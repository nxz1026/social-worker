-- 003: 飞书现场轻入口——账号绑定与现场采集会话表
CREATE TABLE IF NOT EXISTS user_feishu_bindings (
    open_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    tenant_key TEXT NOT NULL DEFAULT '',
    bound_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_user_feishu_bindings_user_id
    ON user_feishu_bindings (user_id);

CREATE TABLE IF NOT EXISTS feishu_field_sessions (
    open_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    project TEXT NOT NULL,
    activity TEXT NOT NULL,
    mode TEXT NOT NULL DEFAULT 'normal',
    card_message_id TEXT NOT NULL DEFAULT '',
    photo_count INTEGER NOT NULL DEFAULT 0,
    note_count INTEGER NOT NULL DEFAULT 0,
    expires_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);
