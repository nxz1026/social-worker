-- 004: LLM 质量与成本账本表
CREATE TABLE IF NOT EXISTS llm_metrics (
    id BIGSERIAL PRIMARY KEY,
    task TEXT NOT NULL,
    model_id TEXT NOT NULL DEFAULT '',
    project TEXT NOT NULL DEFAULT '',
    activity TEXT NOT NULL DEFAULT '',
    duration_ms INTEGER NOT NULL DEFAULT 0,
    retries INTEGER NOT NULL DEFAULT 0,
    self_check_score INTEGER,
    fallback_used BOOLEAN NOT NULL DEFAULT FALSE,
    status TEXT NOT NULL DEFAULT 'ok',
    error TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_llm_metrics_created_at ON llm_metrics (created_at);
CREATE INDEX IF NOT EXISTS idx_llm_metrics_task ON llm_metrics (task);
