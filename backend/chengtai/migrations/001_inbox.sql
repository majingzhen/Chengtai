CREATE TABLE messages (
    id TEXT PRIMARY KEY NOT NULL,
    source TEXT NOT NULL,
    account_id TEXT NOT NULL,
    chat_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    chat_name TEXT,
    sender TEXT,
    content TEXT NOT NULL CHECK (length(content) BETWEEN 1 AND 20000),
    msg_time TEXT NOT NULL,
    received_at TEXT NOT NULL,
    sensitive INTEGER NOT NULL CHECK (sensitive IN (0, 1)),
    category TEXT CHECK (category IN ('action', 'wait', 'info')),
    origin TEXT CHECK (origin IN ('rule', 'model', 'user')),
    reason TEXT NOT NULL DEFAULT 'unmatched',
    version INTEGER NOT NULL DEFAULT 1,
    UNIQUE (source, account_id, chat_id, external_id)
)
