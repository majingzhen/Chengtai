CREATE TABLE briefs (
    item_id TEXT NOT NULL REFERENCES items(id),
    version INTEGER NOT NULL CHECK (version >= 1),
    goal TEXT NOT NULL,
    inputs TEXT NOT NULL CHECK (json_type(inputs) = 'array'),
    deliverables TEXT NOT NULL CHECK (json_type(deliverables) = 'array'),
    acceptance TEXT NOT NULL CHECK (json_type(acceptance) = 'array'),
    constraints TEXT NOT NULL CHECK (json_type(constraints) = 'object'),
    permissions TEXT NOT NULL CHECK (json_type(permissions) = 'array'),
    created_at TEXT NOT NULL,
    PRIMARY KEY (item_id, version)
);

CREATE TABLE runs (
    id TEXT PRIMARY KEY NOT NULL,
    purpose TEXT NOT NULL CHECK (purpose IN ('triage', 'delegate')),
    message_id TEXT REFERENCES messages(id),
    item_id TEXT REFERENCES items(id),
    brief_version INTEGER,
    attempt INTEGER NOT NULL CHECK (attempt >= 1),
    state TEXT NOT NULL CHECK (state IN ('queued', 'running', 'waiting_human', 'succeeded', 'failed',
                                        'cancelled', 'interrupted')),
    context_version INTEGER NOT NULL,
    budget TEXT NOT NULL CHECK (json_type(budget) = 'object'),
    usage TEXT NOT NULL CHECK (json_type(usage) = 'object'),
    feedback TEXT,
    summary TEXT,
    error_code TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    FOREIGN KEY (item_id, brief_version) REFERENCES briefs(item_id, version),
    CHECK ((purpose='triage' AND message_id IS NOT NULL AND item_id IS NULL AND brief_version IS NULL)
        OR (purpose='delegate' AND item_id IS NOT NULL AND message_id IS NULL AND brief_version IS NOT NULL))
);
CREATE UNIQUE INDEX active_triage ON runs(message_id)
    WHERE purpose='triage' AND state IN ('queued', 'running', 'waiting_human');
CREATE UNIQUE INDEX active_delegate ON runs(item_id)
    WHERE purpose='delegate' AND state IN ('queued', 'running', 'waiting_human');

CREATE TABLE run_events (
    run_id TEXT NOT NULL REFERENCES runs(id),
    seq INTEGER NOT NULL,
    type TEXT NOT NULL CHECK (type IN ('model', 'tool_call', 'tool_result', 'checkpoint', 'artifact', 'denied', 'note')),
    payload TEXT NOT NULL CHECK (json_valid(payload)),
    ref TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (run_id, seq)
);

CREATE TABLE model_endpoints (
    id TEXT PRIMARY KEY NOT NULL,
    name TEXT NOT NULL,
    base_url TEXT NOT NULL,
    api_key TEXT,
    model TEXT NOT NULL,
    external INTEGER NOT NULL CHECK (external IN (0, 1)),
    supports_tools INTEGER CHECK (supports_tools IN (0, 1)),
    acknowledged_at TEXT,
    last_ok_at TEXT,
    error_code TEXT,
    version INTEGER NOT NULL DEFAULT 1 CHECK (version >= 1),
    CHECK (external=0 OR acknowledged_at IS NOT NULL)
);

INSERT INTO settings (key, value_json, version)
SELECT 'triage_endpoint_id', 'null', version FROM settings WHERE key='sensitive_keywords';
INSERT INTO settings (key, value_json, version)
SELECT 'delegate_endpoint_id', 'null', version FROM settings WHERE key='sensitive_keywords';
