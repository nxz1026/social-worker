-- 012: v7 内容寻址资产池 / 速记 / 经费明细 / 配图槽位 / 交付物血缘 / 收件箱 / 体检忽略 / 参与人员

-- 1. 内容寻址二进制资产注册表（全局去重 + 感知哈希防重图 + 票据索引防重票）
CREATE TABLE IF NOT EXISTS v7_assets (
    id              TEXT PRIMARY KEY,
    project_id      TEXT REFERENCES v7_projects(id) ON DELETE SET NULL,
    unit_id         TEXT REFERENCES v7_service_units(id) ON DELETE SET NULL,
    sha256          TEXT NOT NULL,
    phash           TEXT NOT NULL DEFAULT '',
    blob_rel_path   TEXT NOT NULL,
    orig_filename   TEXT NOT NULL,
    mime_type       TEXT NOT NULL DEFAULT 'application/octet-stream',
    byte_size       BIGINT NOT NULL DEFAULT 0,
    width           INT,
    height          INT,
    media_kind      TEXT NOT NULL DEFAULT 'doc',
    ocr_text        TEXT NOT NULL DEFAULT '',
    invoice_no      TEXT NOT NULL DEFAULT '',
    extracted_meta  JSONB NOT NULL DEFAULT '{}'::jsonb,
    uploaded_by     TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_v7_assets_unit ON v7_assets(unit_id);
CREATE INDEX IF NOT EXISTS idx_v7_assets_sha ON v7_assets(sha256);
CREATE INDEX IF NOT EXISTS idx_v7_assets_phash ON v7_assets(phash) WHERE phash <> '';
CREATE INDEX IF NOT EXISTS idx_v7_assets_inv_no ON v7_assets(invoice_no) WHERE invoice_no <> '';

-- 2. 现场速记 / 语音记录表（取代散落的 field_notes yaml）
CREATE TABLE IF NOT EXISTS v7_unit_notes (
    id              TEXT PRIMARY KEY,
    unit_id         TEXT NOT NULL REFERENCES v7_service_units(id) ON DELETE CASCADE,
    source          TEXT NOT NULL DEFAULT 'web',
    author          TEXT NOT NULL DEFAULT '',
    content         TEXT NOT NULL,
    audio_asset_id  TEXT REFERENCES v7_assets(id) ON DELETE SET NULL,
    extracted_patch JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_v7_notes_unit ON v7_unit_notes(unit_id, created_at);

-- 3. 实际经费支出与报销物品明细表（连接发票与简报物资核对的桥梁）
CREATE TABLE IF NOT EXISTS v7_unit_expenses (
    id               TEXT PRIMARY KEY,
    unit_id          TEXT NOT NULL REFERENCES v7_service_units(id) ON DELETE CASCADE,
    budget_category  TEXT NOT NULL DEFAULT '活动物资费',
    item_name        TEXT NOT NULL,
    spec             TEXT NOT NULL DEFAULT '',
    quantity         NUMERIC(10, 2) NOT NULL DEFAULT 1,
    unit_price       NUMERIC(12, 2) NOT NULL DEFAULT 0,
    amount           NUMERIC(12, 2) NOT NULL DEFAULT 0,
    merchant         TEXT NOT NULL DEFAULT '',
    invoice_no       TEXT NOT NULL DEFAULT '',
    invoice_date     TEXT NOT NULL DEFAULT '',
    invoice_asset_id TEXT REFERENCES v7_assets(id) ON DELETE SET NULL,
    is_consumable    BOOLEAN NOT NULL DEFAULT FALSE,
    sort_order       INT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_v7_expenses_unit ON v7_unit_expenses(unit_id, sort_order);

-- 4. 配图槽位与图注绑定表（简报/监督记录可视化换图与物资标签锚定）
CREATE TABLE IF NOT EXISTS v7_unit_photo_slots (
    id              TEXT PRIMARY KEY,
    unit_id         TEXT NOT NULL REFERENCES v7_service_units(id) ON DELETE CASCADE,
    doc_key         TEXT NOT NULL DEFAULT 'brief',
    slot_role       TEXT NOT NULL DEFAULT 'activity',
    slot_seq        INT NOT NULL,
    asset_id        TEXT NOT NULL REFERENCES v7_assets(id) ON DELETE CASCADE,
    caption         TEXT NOT NULL DEFAULT '',
    matched_items   JSONB NOT NULL DEFAULT '[]'::jsonb,
    UNIQUE(unit_id, doc_key, slot_role, slot_seq)
);

-- 5. 交付物绑定与版本血缘表（含 WPS 精修保护锁 + 历史备份链）
-- 注意：项目级档案 unit_id 为 NULL，PG 中普通 UNIQUE 不判 NULL 相等，改用 COALESCE 唯一索引。
CREATE TABLE IF NOT EXISTS v7_deliverables (
    id                  TEXT PRIMARY KEY,
    project_id          TEXT NOT NULL REFERENCES v7_projects(id) ON DELETE CASCADE,
    unit_id             TEXT REFERENCES v7_service_units(id) ON DELETE CASCADE,
    deliverable_key     TEXT NOT NULL,
    current_asset_id    TEXT REFERENCES v7_assets(id) ON DELETE SET NULL,
    signed_asset_id     TEXT REFERENCES v7_assets(id) ON DELETE SET NULL,
    source              TEXT NOT NULL DEFAULT 'generated',
    based_on_facts_rev  INT,
    facts_snapshot      JSONB NOT NULL DEFAULT '{}'::jsonb,
    history_asset_ids   JSONB NOT NULL DEFAULT '[]'::jsonb,
    review_status       TEXT NOT NULL DEFAULT 'pending',
    reviewed_by         TEXT NOT NULL DEFAULT '',
    reviewed_at         TIMESTAMPTZ,
    updated_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_v7_dlv_scope
    ON v7_deliverables(project_id, COALESCE(unit_id, ''), deliverable_key);
CREATE INDEX IF NOT EXISTS idx_v7_dlv_unit ON v7_deliverables(unit_id);

-- 6. 统一收件箱处理流表（混合投喂 -> 自动识别 -> 待确认/自动入账）
CREATE TABLE IF NOT EXISTS v7_inbox_items (
    id              TEXT PRIMARY KEY,
    project_id      TEXT NOT NULL REFERENCES v7_projects(id) ON DELETE CASCADE,
    unit_id         TEXT REFERENCES v7_service_units(id) ON DELETE CASCADE,
    asset_id        TEXT REFERENCES v7_assets(id) ON DELETE SET NULL,
    raw_text        TEXT NOT NULL DEFAULT '',
    detected_kind   TEXT NOT NULL DEFAULT 'unknown',
    confidence      NUMERIC(4, 2) NOT NULL DEFAULT 0.8,
    proposed_action JSONB NOT NULL DEFAULT '{}'::jsonb,
    status          TEXT NOT NULL DEFAULT 'pending',
    created_by      TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    resolved_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_v7_inbox_unit ON v7_inbox_items(unit_id, status);

-- 7. 迎检与报账红黄灯体检记录（记录忽略黄灯的操作人与理由）
CREATE TABLE IF NOT EXISTS v7_audit_dismissals (
    unit_id         TEXT NOT NULL REFERENCES v7_service_units(id) ON DELETE CASCADE,
    rule_code       TEXT NOT NULL,
    fingerprint     TEXT NOT NULL DEFAULT '',
    reason          TEXT NOT NULL DEFAULT '已核实无误',
    dismissed_by    TEXT NOT NULL DEFAULT '',
    dismissed_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(unit_id, rule_code)
);

-- 8. 服务单元参与人员表（person_id 与 006_people.sql 的 people.id BIGINT 对齐）
CREATE TABLE IF NOT EXISTS v7_unit_participants (
    unit_id         TEXT NOT NULL REFERENCES v7_service_units(id) ON DELETE CASCADE,
    person_id       BIGINT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    role            TEXT NOT NULL DEFAULT 'participant',
    attended        BOOLEAN NOT NULL DEFAULT TRUE,
    note            TEXT NOT NULL DEFAULT '',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY(unit_id, person_id)
);
