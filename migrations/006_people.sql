-- 006: 人员通讯录（居民 / 工作人员 / 志愿者 / 合作单位）
--
-- 设计要点：
--   * 不物理删除，变动用 status 表达（搬离 / 离职 / 归档 / 合并），保留历史。
--   * 数据范围由 person_projects 决定：没有任何项目归属的人 = 公共库。
--   * sensitive 是预留的敏感信息槽位（身份证后四位、特殊群体标记等），
--     当前版本的 API 不读取、不写入、不导出，只占位，启用前必须先做授权评审。
--   * 电话只存数字；phone_tail4 单独存，支持"尾号 5678"检索而不暴露全号。

CREATE TABLE IF NOT EXISTS people (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    name_initials TEXT NOT NULL DEFAULT '',
    category TEXT NOT NULL DEFAULT 'resident'
        CHECK (category IN ('resident', 'staff', 'volunteer', 'partner')),
    phone TEXT NOT NULL DEFAULT '',
    phone_tail4 TEXT NOT NULL DEFAULT '',
    phone2 TEXT NOT NULL DEFAULT '',
    address_building TEXT NOT NULL DEFAULT '',
    address_detail TEXT NOT NULL DEFAULT '',
    org TEXT NOT NULL DEFAULT '',
    position TEXT NOT NULL DEFAULT '',
    traits TEXT NOT NULL DEFAULT '',
    tags TEXT[] NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'active'
        CHECK (status IN ('active', 'moved', 'left', 'deceased', 'archived', 'merged')),
    status_reason TEXT NOT NULL DEFAULT '',
    status_changed_at TIMESTAMPTZ,
    last_contact_at DATE,
    next_follow_at DATE,
    follow_owner_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    merged_into BIGINT REFERENCES people(id) ON DELETE SET NULL,
    sensitive JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    updated_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS idx_people_name ON people (name);
CREATE INDEX IF NOT EXISTS idx_people_status_category ON people (status, category);
CREATE INDEX IF NOT EXISTS idx_people_tail4 ON people (phone_tail4);
CREATE INDEX IF NOT EXISTS idx_people_building ON people (address_building);
CREATE INDEX IF NOT EXISTS idx_people_next_follow ON people (next_follow_at)
    WHERE next_follow_at IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_people_follow_owner ON people (follow_owner_id);

-- 人 ↔ 项目：决定谁能看到这个人。无记录 = 公共库。
CREATE TABLE IF NOT EXISTS person_projects (
    person_id BIGINT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    project TEXT NOT NULL,
    PRIMARY KEY (person_id, project)
);
CREATE INDEX IF NOT EXISTS idx_person_projects_project ON person_projects (project);

-- 互动记录：每次接触一句话。
CREATE TABLE IF NOT EXISTS person_notes (
    id BIGSERIAL PRIMARY KEY,
    person_id BIGINT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    author_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    content TEXT NOT NULL,
    noted_at DATE NOT NULL DEFAULT CURRENT_DATE,
    activity_project TEXT NOT NULL DEFAULT '',
    activity_dir TEXT NOT NULL DEFAULT '',
    source TEXT NOT NULL DEFAULT 'web',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_person_notes_person ON person_notes (person_id, noted_at DESC);

-- 人 ↔ 活动：活动目录在文件系统里，这里只存 (项目, 活动目录名) 引用。
CREATE TABLE IF NOT EXISTS person_activities (
    person_id BIGINT NOT NULL REFERENCES people(id) ON DELETE CASCADE,
    project TEXT NOT NULL,
    activity_dir TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'participant'
        CHECK (role IN ('participant', 'organizer')),
    created_by INTEGER REFERENCES users(id) ON DELETE SET NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (person_id, project, activity_dir)
);
CREATE INDEX IF NOT EXISTS idx_person_activities_act
    ON person_activities (project, activity_dir);
