-- 事项新增「已取消」结束状态，用户可取消已建立的待办和任务。
CREATE TABLE items_v3 (
    id TEXT PRIMARY KEY NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('todo', 'task')),
    status TEXT NOT NULL CHECK (status IN ('pending', 'in_progress', 'review', 'rejected', 'done', 'skipped', 'cancelled')),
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
    updated_at TEXT NOT NULL,
    priority TEXT NOT NULL DEFAULT 'medium' CHECK (priority IN ('high', 'medium', 'low'))
);

INSERT INTO items_v3 (id, kind, status, title, note, due_at, origin, sensitive, touched, skip_reason,
                      context_version, waiting_who, waiting_who_id, waiting_what, waiting_since,
                      woke_message_id, version, created_at, updated_at, priority)
SELECT id, kind, status, title, note, due_at, origin, sensitive, touched, skip_reason,
       context_version, waiting_who, waiting_who_id, waiting_what, waiting_since,
       woke_message_id, version, created_at, updated_at, priority
FROM items;

DROP TABLE items;
ALTER TABLE items_v3 RENAME TO items;
