-- Wave 4 通知中心已读态、个案阶段状态机与个案责任社工保密隔离
DO $$
BEGIN
  ALTER TABLE desktop_events ADD COLUMN IF NOT EXISTS read_at TIMESTAMPTZ;
EXCEPTION
  WHEN undefined_table THEN
    NULL;
END $$;

ALTER TABLE v7_service_units ADD COLUMN IF NOT EXISTS case_stage TEXT NOT NULL DEFAULT '';
ALTER TABLE v7_service_units ADD COLUMN IF NOT EXISTS case_owner_id INTEGER;
