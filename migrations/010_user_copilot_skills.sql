-- 用户隔离 Copilot Skill 画像与自进化审计事件表（幂等，可重复执行）

CREATE TABLE IF NOT EXISTS user_copilot_skills (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 1,
    profile JSONB NOT NULL DEFAULT '{}'::jsonb,
    evolution_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    turn_count INTEGER NOT NULL DEFAULT 0,
    last_evolved_at TIMESTAMPTZ,
    last_llm_evolved_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS user_copilot_skill_events (
    id BIGSERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    source TEXT NOT NULL,
    summary TEXT NOT NULL,
    diff JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_user_copilot_skill_events_uid_time
    ON user_copilot_skill_events (user_id, created_at DESC);
