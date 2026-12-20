
CREATE TABLE staff (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_digest TEXT NOT NULL
);
CREATE TABLE staff_sessions (
    token_digest TEXT PRIMARY KEY,
    staff_id TEXT NOT NULL REFERENCES staff(id),
    expires_at REAL NOT NULL
);
CREATE TABLE openings (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'active', 'paused', 'terminated')),
    version INTEGER NOT NULL DEFAULT 1,
    active_criteria_id TEXT REFERENCES criteria_versions(id)
);
CREATE TABLE opening_staff (
    opening_id TEXT NOT NULL REFERENCES openings(id),
    staff_id TEXT NOT NULL REFERENCES staff(id),
    role TEXT NOT NULL CHECK (role IN ('recruiter', 'hiring_manager')),
    PRIMARY KEY (opening_id, staff_id, role)
);
CREATE TABLE criteria_versions (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    revision INTEGER NOT NULL,
    content TEXT NOT NULL,
    approved_by TEXT REFERENCES staff(id),
    approved_at TEXT,
    UNIQUE (opening_id, revision)
);
CREATE TABLE applications (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    name TEXT NOT NULL,
    email TEXT,
    stage TEXT NOT NULL DEFAULT 'intake',
    version INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX applications_opening ON applications(opening_id, stage);
CREATE TABLE documents (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    filename TEXT NOT NULL,
    contents BLOB NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE decisions (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    criteria_id TEXT NOT NULL REFERENCES criteria_versions(id),
    application_version INTEGER NOT NULL,
    disposition TEXT NOT NULL CHECK (disposition IN ('shortlist', 'reject', 'clarification')),
    approved_by TEXT NOT NULL REFERENCES staff(id),
    approved_at TEXT NOT NULL,
    justification TEXT NOT NULL
);
CREATE TABLE communications (
    id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL UNIQUE REFERENCES decisions(id),
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    approved_by TEXT NOT NULL REFERENCES staff(id),
    approved_at TEXT NOT NULL,
    provider_reference TEXT
);
CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    application_id TEXT NOT NULL REFERENCES applications(id),
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'reconcile')),
    expected_stage TEXT NOT NULL,
    application_version INTEGER NOT NULL,
    criteria_id TEXT REFERENCES criteria_versions(id),
    communication_id TEXT UNIQUE REFERENCES communications(id),
    payload TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    ready_at REAL NOT NULL,
    lease_until REAL,
    lease_token TEXT,
    dispatch_started_at TEXT,
    result TEXT,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    CHECK ((kind = 'email') = (communication_id IS NOT NULL))
);
CREATE INDEX tasks_queue ON tasks(status, ready_at, opening_id);
CREATE INDEX tasks_application ON tasks(application_id, updated_at);
CREATE TABLE audit_events (
    id INTEGER PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    application_id TEXT REFERENCES applications(id),
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    justification TEXT NOT NULL,
    previous_value TEXT NOT NULL,
    updated_value TEXT NOT NULL
);
CREATE INDEX audit_opening ON audit_events(opening_id, id);
CREATE TRIGGER approved_criteria_immutable
BEFORE UPDATE ON criteria_versions WHEN OLD.approved_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'Approved criteria versions are immutable');
END;
CREATE TRIGGER approved_message_immutable
BEFORE UPDATE OF decision_id, recipient, subject, body, approved_by, approved_at ON communications
BEGIN
    SELECT RAISE(ABORT, 'Approved messages are immutable');
END;
CREATE TRIGGER audit_events_no_update
BEFORE UPDATE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'Audit history is append-only');
END;
CREATE TRIGGER audit_events_no_delete
BEFORE DELETE ON audit_events
BEGIN
    SELECT RAISE(ABORT, 'Audit history is append-only');
END;
