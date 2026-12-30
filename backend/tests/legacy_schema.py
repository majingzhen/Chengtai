def before_sources(db):
    for table in ("message_attachments", "suggestions", "thread_summaries", "digests", "sources", "projects",
                  "project_remotes", "project_bindings"):
        db.execute(f"DROP TABLE {table}")
    db.execute("ALTER TABLE messages DROP COLUMN bulk")
    db.execute("ALTER TABLE messages DROP COLUMN body_html")
    for column in ("priority", "project_id", "project_origin", "project_basis"):
        db.execute(f"ALTER TABLE items DROP COLUMN {column}")
    db.execute("DELETE FROM settings WHERE key IN ('summary_endpoint_id','digest.min_interval_minutes')")
    db.execute("PRAGMA user_version=5")
