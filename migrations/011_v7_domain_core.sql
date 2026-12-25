-- 011: v7 核心领域模型（项目 / 别名 / 预算活账本 / 量化指标 / 多态服务单元 / 唯一结构化事实）
-- 主键统一使用带前缀 TEXT ID（如 prj_/bgt_/ind_/unt_），兼容 PG 与单测 SQLite。

-- 1. 项目主表（取代 <项目>/<项目>.yaml）
CREATE TABLE IF NOT EXISTS v7_projects (
    id              TEXT PRIMARY KEY,
    slug            TEXT UNIQUE NOT NULL,
    name            TEXT NOT NULL,
    short_name      TEXT NOT NULL DEFAULT '',
    suite_id        TEXT NOT NULL DEFAULT 'default',
    community       TEXT NOT NULL DEFAULT '',
    funder          TEXT NOT NULL DEFAULT '',
    leader_name     TEXT NOT NULL DEFAULT '',
    worker_names    TEXT NOT NULL DEFAULT '',
    code_prefix     TEXT NOT NULL DEFAULT '',
    period_start    TEXT NOT NULL DEFAULT '',
    period_end      TEXT NOT NULL DEFAULT '',
    total_budget    NUMERIC(12, 2) NOT NULL DEFAULT 0,
    status          TEXT NOT NULL DEFAULT 'active',
    extra_meta      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- 旧中文项目名兼容重命名别名映射（改项目名不断旧链接与 user_projects）
CREATE TABLE IF NOT EXISTS v7_project_aliases (
    alias_name      TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES v7_projects(id) ON DELETE CASCADE
);

-- 2. 项目预算科目活账本
CREATE TABLE IF NOT EXISTS v7_project_budget_lines (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES v7_projects(id) ON DELETE CASCADE,
    category        TEXT NOT NULL,
    planned_amount  NUMERIC(12, 2) NOT NULL DEFAULT 0,
    notes           TEXT NOT NULL DEFAULT '',
    sort_order      INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_v7_budget_proj ON v7_project_budget_lines(project_id);

-- 3. 项目量化服务指标
CREATE TABLE IF NOT EXISTS v7_project_indicators (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES v7_projects(id) ON DELETE CASCADE,
    name            TEXT NOT NULL,
    unit_kind       TEXT NOT NULL DEFAULT 'activity',
    target_units    INT NOT NULL DEFAULT 1,
    target_sessions INT NOT NULL DEFAULT 1,
    target_people   INT NOT NULL DEFAULT 0,
    planned_budget  NUMERIC(12, 2) NOT NULL DEFAULT 0,
    sort_order      INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_v7_ind_proj ON v7_project_indicators(project_id);

-- 4. 统一服务单元表（单场活动 / 小组父容器 / 小组分节 / 专业个案）
CREATE TABLE IF NOT EXISTS v7_service_units (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES v7_projects(id) ON DELETE CASCADE,
    indicator_id    TEXT REFERENCES v7_project_indicators(id) ON DELETE SET NULL,
    parent_unit_id  TEXT REFERENCES v7_service_units(id) ON DELETE CASCADE,
    unit_kind       TEXT NOT NULL DEFAULT 'activity',
    seq_no          INT NOT NULL DEFAULT 1,
    session_no      INT,
    code            TEXT NOT NULL DEFAULT '',
    title           TEXT NOT NULL,
    legacy_dirname  TEXT,
    case_person_id  BIGINT,
    case_pseudonym  TEXT NOT NULL DEFAULT '',
    workflow_stage  TEXT NOT NULL DEFAULT 'draft',
    workflow_note   TEXT NOT NULL DEFAULT '',
    workflow_by     TEXT NOT NULL DEFAULT '',
    workflow_at     TIMESTAMPTZ,
    na_deliverables JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_v7_units_proj ON v7_service_units(project_id, seq_no);
CREATE INDEX IF NOT EXISTS idx_v7_units_parent ON v7_service_units(parent_unit_id);

-- 5. 服务单元唯一结构化事实表（1:1 绑定 service_units，维护 facts_rev 版本号）
CREATE TABLE IF NOT EXISTS v7_unit_facts (
    unit_id             TEXT PRIMARY KEY REFERENCES v7_service_units(id) ON DELETE CASCADE,
    facts_rev           INT NOT NULL DEFAULT 1,
    occurred_date       TEXT NOT NULL DEFAULT '',
    time_range          TEXT NOT NULL DEFAULT '',
    location            TEXT NOT NULL DEFAULT '',
    target_audience     TEXT NOT NULL DEFAULT '',
    leader_name         TEXT NOT NULL DEFAULT '',
    worker_names        TEXT NOT NULL DEFAULT '',
    expected_count      INT,
    actual_count        INT,
    volunteer_count     INT,
    questionnaire_count INT,
    satisfaction_score  NUMERIC(5, 2),
    planned_budget      NUMERIC(12, 2),
    settled_amount      NUMERIC(12, 2),
    plan_payload        JSONB NOT NULL DEFAULT '{}'::jsonb,
    highlights          JSONB NOT NULL DEFAULT '[]'::jsonb,
    extra_facts         JSONB NOT NULL DEFAULT '{}'::jsonb,
    updated_by          TEXT NOT NULL DEFAULT '',
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
