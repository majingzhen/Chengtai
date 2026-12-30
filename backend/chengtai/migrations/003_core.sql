ALTER TABLE messages ADD COLUMN sender_id TEXT;
ALTER TABLE messages ADD COLUMN chat_type TEXT CHECK (chat_type IN ('p2p', 'group'));
ALTER TABLE messages ADD COLUMN reply_to TEXT;
ALTER TABLE messages ADD COLUMN direction TEXT NOT NULL DEFAULT 'in' CHECK (direction IN ('in', 'out', 'system'));
ALTER TABLE messages ADD COLUMN material INTEGER NOT NULL DEFAULT 1 CHECK (material IN (0, 1));

ALTER TABLE items RENAME TO items_v2;
CREATE TABLE items (
    id TEXT PRIMARY KEY NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('todo', 'task')),
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_progress', 'review', 'rejected', 'done', 'skipped')),
    title TEXT NOT NULL,
    note TEXT,
    due_at TEXT,
    origin TEXT NOT NULL CHECK (origin IN ('auto', 'user')),
    sensitive INTEGER NOT NULL CHECK (sensitive IN (0, 1)),
    touched INTEGER NOT NULL DEFAULT 0 CHECK (touched IN (0, 1)),
    skip_reason TEXT CHECK (skip_reason IN ('reclassified', 'user', 'merged')),
    context_version INTEGER NOT NULL,
    waiting_who TEXT,
    waiting_who_id TEXT,
    waiting_what TEXT,
    waiting_since TEXT,
    woke_message_id TEXT REFERENCES messages(id),
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- 旧事项由收件和草稿时间还原时间范围，两者都缺失时取迁移时间。
INSERT INTO items (id, kind, status, title, origin, sensitive, touched, skip_reason, context_version,
                   version, created_at, updated_at)
SELECT i.id, i.kind, i.status, i.title, CASE WHEN i.message_id IS NULL THEN 'user' ELSE 'auto' END,
       i.sensitive, i.touched, i.skip_reason, i.message_id IS NOT NULL, i.version,
       COALESCE(m.received_at, (SELECT d.created_at FROM drafts d WHERE d.item_id=i.id ORDER BY d.revision LIMIT 1),
                strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
       COALESCE((SELECT d.created_at FROM drafts d WHERE d.item_id=i.id ORDER BY d.revision DESC LIMIT 1),
                m.received_at, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
FROM items_v2 i LEFT JOIN messages m ON m.id=i.message_id;

CREATE TABLE item_messages (
    item_id TEXT NOT NULL REFERENCES items(id),
    message_id TEXT PRIMARY KEY NOT NULL REFERENCES messages(id),
    role TEXT NOT NULL CHECK (role IN ('primary', 'related')),
    linked_by TEXT NOT NULL CHECK (linked_by IN ('auto', 'user')),
    created_at TEXT NOT NULL
);
CREATE INDEX item_messages_by_item ON item_messages(item_id);

INSERT INTO item_messages (item_id, message_id, role, linked_by, created_at)
SELECT old.id, old.message_id, 'primary', 'auto', i.created_at
FROM items_v2 old JOIN items i ON i.id=old.id WHERE old.message_id IS NOT NULL;

CREATE TABLE artifacts (
    id TEXT PRIMARY KEY NOT NULL,
    item_id TEXT NOT NULL REFERENCES items(id),
    run_id TEXT,
    author TEXT NOT NULL CHECK (author IN ('user', 'agent')),
    kind TEXT NOT NULL CHECK (kind IN ('text', 'file', 'summary')),
    name TEXT NOT NULL,
    version INTEGER NOT NULL,
    body TEXT,
    path TEXT,
    sha256 TEXT NOT NULL,
    brief_version INTEGER,
    context_version INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    CHECK ((body IS NULL) <> (path IS NULL)),
    UNIQUE (item_id, name, version)
);

INSERT INTO artifacts (id, item_id, author, kind, name, version, body, sha256, context_version, created_at)
SELECT uuid4(), d.item_id, 'user', 'text', '回复草稿', d.revision, d.body, sha256(d.body),
       i.context_version, d.created_at
FROM drafts d LEFT JOIN items i ON i.id=d.item_id;
DROP TABLE drafts;
DROP TABLE items_v2;

CREATE TABLE learning_evidence (
    id TEXT PRIMARY KEY NOT NULL,
    rule_key TEXT NOT NULL,
    value TEXT NOT NULL,
    subject_kind TEXT NOT NULL CHECK (subject_kind IN ('message', 'item', 'artifact')),
    subject_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('triage', 'task', 'artifact', 'verdict', 'skip')),
    mode TEXT NOT NULL CHECK (mode IN ('once', 'always')),
    direction TEXT NOT NULL CHECK (direction IN ('support', 'against')),
    retired INTEGER NOT NULL DEFAULT 0 CHECK (retired IN (0, 1)),
    pending_rules TEXT,
    created_at TEXT NOT NULL,
    UNIQUE (rule_key, subject_kind, subject_id)
);

-- 旧修正未记录规则键，沿用消息与版本的唯一性，保留原编号和改判前后分类。
INSERT INTO learning_evidence (id, rule_key, value, subject_kind, subject_id, kind, mode,
                               direction, pending_rules, created_at)
SELECT uuid4(), 'legacy:' || message_id || ':' || version,
       json_object('id', id, 'version', version, 'previous_category', previous_category,
                   'new_category', new_category),
       'message', message_id, CASE kind WHEN 'draft' THEN 'artifact' ELSE kind END,
       'always', 'support', pending_rules, created_at
FROM preference_events ORDER BY id;
DROP TABLE preference_events;

CREATE TABLE settings (
    key TEXT PRIMARY KEY NOT NULL,
    value_json TEXT NOT NULL,
    version INTEGER NOT NULL CHECK (version >= 1)
);
INSERT INTO settings (key, value_json, version) VALUES ('sensitive_keywords', '["薪酬"]', 1);

CREATE TABLE operations (
    id TEXT PRIMARY KEY NOT NULL,
    kind TEXT NOT NULL,
    target_kind TEXT NOT NULL,
    target_id TEXT NOT NULL,
    params TEXT NOT NULL,
    pins TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('proposed', 'running', 'done', 'error', 'cancelled')),
    receipt TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL,
    executed_at TEXT
);

CREATE TABLE verdicts (
    id TEXT PRIMARY KEY NOT NULL,
    item_id TEXT NOT NULL REFERENCES items(id),
    run_id TEXT UNIQUE,
    artifact_id TEXT NOT NULL REFERENCES artifacts(id),
    action TEXT NOT NULL CHECK (action IN ('accept', 'accept_with_edits', 'reject', 'manual')),
    closed INTEGER NOT NULL CHECK (closed IN (0, 1)),
    reason TEXT,
    checklist TEXT NOT NULL,
    context_version INTEGER NOT NULL,
    operation_id TEXT NOT NULL UNIQUE REFERENCES operations(id),
    decided_at TEXT NOT NULL
);
