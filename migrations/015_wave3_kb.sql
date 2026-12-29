-- Wave 3 统一机构资料中心（上传即解析入库，全文可搜可删，支持从 v7 交付物沉淀范例）
CREATE TABLE IF NOT EXISTS kb_documents (
    id           TEXT PRIMARY KEY,
    title        TEXT NOT NULL,
    category     TEXT NOT NULL DEFAULT '政策法规',
    source_kind  TEXT NOT NULL DEFAULT 'shared',
    project_id   TEXT,
    unit_id      TEXT,
    asset_id     TEXT,
    filename     TEXT NOT NULL DEFAULT '',
    content_text TEXT NOT NULL DEFAULT '',
    summary      TEXT NOT NULL DEFAULT '',
    uploaded_by  TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_kb_documents_kind_cat ON kb_documents(source_kind, category);
CREATE INDEX IF NOT EXISTS idx_kb_documents_project ON kb_documents(project_id);
