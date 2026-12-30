CREATE TABLE message_reads (
    message_id TEXT PRIMARY KEY NOT NULL REFERENCES messages(id),
    read_at TEXT NOT NULL
);
