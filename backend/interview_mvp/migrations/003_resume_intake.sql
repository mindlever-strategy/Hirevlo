
ALTER TABLE documents ADD COLUMN digest TEXT;
CREATE INDEX document_digest ON documents(digest);
ALTER TABLE applications ADD COLUMN linked_application_id TEXT REFERENCES applications(id);
CREATE TABLE resume_batches (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    created_by TEXT NOT NULL REFERENCES staff(id),
    created_at TEXT NOT NULL,
    upload_key TEXT,
    manifest TEXT NOT NULL,
    UNIQUE (opening_id, upload_key)
);
CREATE INDEX resume_batches_opening ON resume_batches(opening_id, created_at);
CREATE TABLE resume_batch_files (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES resume_batches(id),
    position INTEGER NOT NULL,
    filename TEXT NOT NULL,
    application_id TEXT REFERENCES applications(id),
    document_id TEXT REFERENCES documents(id),
    task_id TEXT REFERENCES tasks(id),
    error TEXT,
    UNIQUE (batch_id, position)
);
CREATE TABLE resume_profile_versions (
    application_id TEXT NOT NULL REFERENCES applications(id),
    revision INTEGER NOT NULL,
    document_id TEXT NOT NULL REFERENCES documents(id),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    verified_at TEXT,
    PRIMARY KEY (application_id, revision)
);
CREATE TABLE resume_duplicates (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    match_application_id TEXT NOT NULL REFERENCES applications(id),
    signal TEXT NOT NULL CHECK (signal IN ('file', 'email', 'phone', 'name')),
    resolution TEXT CHECK (resolution IN ('link', 'keep_separate', 'dismiss')),
    resolved_by TEXT REFERENCES staff(id),
    resolved_at TEXT,
    justification TEXT,
    CHECK (application_id <> match_application_id),
    UNIQUE (application_id, match_application_id, signal)
);
CREATE INDEX resume_duplicate_application ON resume_duplicates(application_id, resolution);
CREATE TRIGGER resume_profile_versions_no_update
BEFORE UPDATE ON resume_profile_versions
BEGIN
    SELECT RAISE(ABORT, 'Resume profile revisions are immutable');
END;
