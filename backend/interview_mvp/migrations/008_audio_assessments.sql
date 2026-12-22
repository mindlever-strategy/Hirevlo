CREATE TABLE assessment_versions (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    criteria_id TEXT NOT NULL REFERENCES criteria_versions(id),
    revision INTEGER NOT NULL,
    questions TEXT NOT NULL,
    created_by TEXT NOT NULL REFERENCES staff(id),
    created_at TEXT NOT NULL,
    approved_by TEXT REFERENCES staff(id),
    approved_at TEXT,
    UNIQUE (opening_id, revision)
);

CREATE TABLE assessment_sessions (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    assessment_id TEXT NOT NULL REFERENCES assessment_versions(id),
    decision_id TEXT NOT NULL REFERENCES decisions(id) ON DELETE CASCADE,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at REAL NOT NULL,
    created_at TEXT NOT NULL,
    consent_at TEXT,
    submitted_at TEXT,
    UNIQUE (application_id, assessment_id)
);

CREATE TABLE assessment_answers (
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    question_index INTEGER NOT NULL CHECK (question_index BETWEEN 0 AND 3),
    mime_type TEXT NOT NULL,
    duration_ms INTEGER NOT NULL CHECK (duration_ms > 0),
    audio BLOB NOT NULL,
    digest TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    PRIMARY KEY (session_id, question_index)
);

CREATE TRIGGER assessment_versions_no_edit_approved
BEFORE UPDATE ON assessment_versions WHEN OLD.approved_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'Approved assessment versions are immutable');
END;
