-- 项目登记与归属：渠道只给线索，由核心判断事项属于哪个本机目录。
CREATE TABLE projects (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    path TEXT NOT NULL,
    aliases TEXT NOT NULL,
    default_branch TEXT,
    setup_command TEXT,
    test_command TEXT,
    enabled INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE project_remotes (
    project_id TEXT NOT NULL,
    remote TEXT NOT NULL,
    is_default INTEGER NOT NULL CHECK (is_default IN (0, 1)),
    PRIMARY KEY (project_id, remote)
);

CREATE TABLE project_bindings (
    id TEXT PRIMARY KEY NOT NULL,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('sender', 'domain')),
    source TEXT NOT NULL,
    value TEXT NOT NULL,
    label TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (project_id, kind, source, value)
);

-- auto 由规则判定，user 由用户选定，conflict 表示合并了两个项目的事项，必须由用户选。
ALTER TABLE items ADD COLUMN project_id TEXT;
ALTER TABLE items ADD COLUMN project_origin TEXT CHECK (project_origin IN ('auto', 'user', 'conflict'));
ALTER TABLE items ADD COLUMN project_basis TEXT;
