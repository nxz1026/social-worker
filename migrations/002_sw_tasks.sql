-- 002: 异步后台任务持久化表（替代本地 sw_tasks.sqlite3）
CREATE TABLE IF NOT EXISTS sw_tasks (
    task_id TEXT PRIMARY KEY,
    owner_user_id INTEGER,
    status TEXT NOT NULL,
    stage TEXT NOT NULL DEFAULT '',
    percent INTEGER NOT NULL DEFAULT 0,
    result_json TEXT,
    error TEXT,
    timeout_seconds DOUBLE PRECISION NOT NULL DEFAULT 300,
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_sw_tasks_created_at ON sw_tasks (created_at);
CREATE INDEX IF NOT EXISTS idx_sw_tasks_status ON sw_tasks (status);
