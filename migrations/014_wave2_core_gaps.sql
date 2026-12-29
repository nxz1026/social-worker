-- Wave 2 核心主干闭环：supervisor 角色、项目状态、单元软删、审核评论、审计摘要缓存、项目级非活动支出与报销状态
DO $$
DECLARE
  r RECORD;
BEGIN
  FOR r IN (
    SELECT conname
    FROM pg_constraint
    WHERE conrelid = 'users'::regclass
      AND contype = 'c'
      AND pg_get_constraintdef(oid) LIKE '%role%'
  ) LOOP
    EXECUTE format('ALTER TABLE users DROP CONSTRAINT %I', r.conname);
  END LOOP;
  ALTER TABLE users ADD CONSTRAINT users_role_check
    CHECK (role IN ('admin','supervisor','editor','viewer'));
EXCEPTION
  WHEN undefined_table THEN
    NULL;
END $$;

ALTER TABLE v7_projects ADD COLUMN IF NOT EXISTS status TEXT NOT NULL DEFAULT 'active';
ALTER TABLE v7_service_units ADD COLUMN IF NOT EXISTS deleted_at TIMESTAMPTZ;
ALTER TABLE v7_service_units ADD COLUMN IF NOT EXISTS audit_summary_json TEXT NOT NULL DEFAULT '{}';
ALTER TABLE v7_unit_expenses ADD COLUMN IF NOT EXISTS reimbursement_status TEXT NOT NULL DEFAULT 'unclaimed';

CREATE TABLE IF NOT EXISTS v7_review_comments (
    id              TEXT PRIMARY KEY,
    unit_id         TEXT NOT NULL REFERENCES v7_service_units(id) ON DELETE CASCADE,
    deliverable_key TEXT NOT NULL DEFAULT '',
    author_id       INTEGER,
    author_name     TEXT NOT NULL DEFAULT '',
    action          TEXT NOT NULL DEFAULT 'comment',
    content         TEXT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_v7_review_comments_unit ON v7_review_comments(unit_id, created_at);

CREATE TABLE IF NOT EXISTS v7_project_expenses (
    id                   TEXT PRIMARY KEY,
    project_id           TEXT NOT NULL REFERENCES v7_projects(id) ON DELETE CASCADE,
    item_name            TEXT NOT NULL,
    budget_category      TEXT NOT NULL DEFAULT '',
    amount               DOUBLE PRECISION NOT NULL DEFAULT 0,
    incurred_date        TEXT NOT NULL DEFAULT '',
    reimbursement_status TEXT NOT NULL DEFAULT 'unclaimed',
    note                 TEXT NOT NULL DEFAULT '',
    invoice_asset_id     TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_v7_project_expenses_proj ON v7_project_expenses(project_id, incurred_date);
