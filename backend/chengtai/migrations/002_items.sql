ALTER TABLE messages ADD COLUMN matched_term TEXT;

CREATE TABLE items (
    id TEXT PRIMARY KEY NOT NULL,
    message_id TEXT UNIQUE REFERENCES messages(id),
    title TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('todo', 'task')),
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_progress', 'review', 'rejected', 'done', 'skipped')),
    sensitive INTEGER NOT NULL CHECK (sensitive IN (0, 1)),
    touched INTEGER NOT NULL DEFAULT 0,
    skip_reason TEXT CHECK (skip_reason IN ('reclassified', 'user')),
    version INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE drafts (
    item_id TEXT NOT NULL REFERENCES items(id),
    revision INTEGER NOT NULL,
    body TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (item_id, revision)
);

CREATE TABLE preference_events (
    id INTEGER PRIMARY KEY,
    message_id TEXT NOT NULL REFERENCES messages(id),
    version INTEGER NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('triage', 'task', 'draft')),
    created_at TEXT NOT NULL,
    previous_category TEXT,
    new_category TEXT,
    pending_rules TEXT,
    UNIQUE(message_id, version)
);
