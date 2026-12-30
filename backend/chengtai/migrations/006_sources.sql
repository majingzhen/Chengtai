ALTER TABLE messages ADD COLUMN bulk INTEGER NOT NULL DEFAULT 0 CHECK (bulk IN (0, 1));

CREATE TABLE sources (
    id TEXT PRIMARY KEY NOT NULL,
    plugin TEXT NOT NULL,
    account_id TEXT NOT NULL,
    config TEXT NOT NULL CHECK (json_type(config)='object'),
    secret TEXT,
    state TEXT NOT NULL DEFAULT '{}' CHECK (json_type(state)='object' AND length(CAST(state AS BLOB)) <= 65536),
    enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
    generation INTEGER NOT NULL,
    last_ok_at TEXT,
    error_code TEXT,
    version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    UNIQUE (plugin, account_id)
);

CREATE TABLE digests (
    id TEXT PRIMARY KEY NOT NULL,
    day TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'failed')),
    endpoint_id TEXT,
    basis TEXT NOT NULL DEFAULT '{}',
    entries TEXT NOT NULL DEFAULT '[]',
    usage TEXT NOT NULL DEFAULT '{}',
    error_code TEXT,
    created_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE UNIQUE INDEX active_digest ON digests(day) WHERE state IN ('queued','running');
CREATE INDEX daily_digests ON digests(day, created_at);

CREATE TABLE suggestions (
    id TEXT PRIMARY KEY NOT NULL,
    source TEXT NOT NULL,
    account_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    anchor_message_id TEXT NOT NULL UNIQUE REFERENCES messages(id),
    message_ids TEXT NOT NULL,
    title TEXT NOT NULL,
    ask TEXT NOT NULL,
    due_text TEXT,
    quote TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('open', 'accepted', 'dismissed', 'superseded')),
    item_id TEXT REFERENCES items(id),
    digest_id TEXT NOT NULL REFERENCES digests(id),
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE INDEX suggested_threads ON suggestions(source, account_id, chat_id, status);

CREATE TABLE thread_summaries (
    source TEXT NOT NULL,
    account_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'done', 'failed')),
    body TEXT,
    open_points TEXT NOT NULL DEFAULT '[]',
    basis TEXT NOT NULL DEFAULT '{}',
    endpoint_id TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY(source, account_id, chat_id)
);

INSERT INTO settings (key, value_json, version)
    SELECT 'summary_endpoint_id','null',version FROM settings WHERE key='sensitive_keywords';
INSERT INTO settings (key, value_json, version)
    SELECT 'digest.min_interval_minutes','30',version FROM settings WHERE key='sensitive_keywords';
