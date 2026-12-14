-- 005: 去 AI 味受控进化反馈表（记录采纳/保留选择与命中规则，供降误报与样例沉淀）
CREATE TABLE IF NOT EXISTS ai_tone_feedback (
    id BIGSERIAL PRIMARY KEY,
    doc_type TEXT NOT NULL DEFAULT 'summary',
    project TEXT NOT NULL DEFAULT '',
    activity TEXT NOT NULL DEFAULT '',
    choice TEXT NOT NULL,
    rules_json TEXT NOT NULL DEFAULT '[]',
    issue_count INTEGER NOT NULL DEFAULT 0,
    excerpt TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_ai_tone_feedback_created_at
    ON ai_tone_feedback (created_at);
CREATE INDEX IF NOT EXISTS idx_ai_tone_feedback_choice
    ON ai_tone_feedback (choice);
