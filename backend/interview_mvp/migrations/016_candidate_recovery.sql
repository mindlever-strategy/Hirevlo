-- Existing sessions keep their access mode. New openings and replacement links use email verification.
ALTER TABLE openings ADD COLUMN candidate_access_mode TEXT NOT NULL DEFAULT 'link' CHECK (candidate_access_mode IN ('link', 'email_code'));
ALTER TABLE openings ADD COLUMN support_email TEXT;
ALTER TABLE openings ADD COLUMN created_at TEXT;
UPDATE openings SET created_at = (SELECT MIN(occurred_at) FROM audit_events WHERE opening_id = openings.id AND action = 'opening.created');
ALTER TABLE round_sessions ADD COLUMN access_mode TEXT NOT NULL DEFAULT 'link' CHECK (access_mode IN ('link', 'email_code'));
ALTER TABLE round_sessions ADD COLUMN deadline_override REAL;
ALTER TABLE interview_bookings ADD COLUMN access_mode TEXT NOT NULL DEFAULT 'link' CHECK (access_mode IN ('link', 'email_code'));

CREATE TABLE candidate_link_codes (
    purpose TEXT NOT NULL CHECK (purpose IN ('round', 'booking', 'status')),
    session_id TEXT NOT NULL,
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    link_digest TEXT NOT NULL,
    code_digest TEXT,
    code_expires REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    send_times TEXT NOT NULL DEFAULT '[]',
    browser_digest TEXT,
    browser_expires REAL,
    verified_at TEXT,
    PRIMARY KEY (purpose, session_id)
);

CREATE TABLE assessment_upload_attempts (
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    question_index INTEGER NOT NULL,
    attempt_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    PRIMARY KEY (session_id, question_index, attempt_id)
);
CREATE TABLE capture_attempts (
    capture_id TEXT PRIMARY KEY REFERENCES identity_captures(id) ON DELETE CASCADE,
    attempt_id TEXT NOT NULL
);
CREATE TABLE assessment_recovery (
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    question_index INTEGER NOT NULL,
    deadline_extension INTEGER NOT NULL DEFAULT 0 CHECK (deadline_extension >= 0),
    extra_attempts INTEGER NOT NULL DEFAULT 0 CHECK (extra_attempts >= 0),
    PRIMARY KEY (session_id, question_index)
);
ALTER TABLE assessment_sessions ADD COLUMN response_mode TEXT NOT NULL DEFAULT 'audio' CHECK (response_mode IN ('audio', 'text'));
ALTER TABLE assessment_sessions ADD COLUMN accommodation_by TEXT REFERENCES staff(id);
ALTER TABLE assessment_sessions ADD COLUMN accommodation_reason TEXT;
CREATE TABLE assessment_text_answers (
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    question_index INTEGER NOT NULL,
    response TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    reviewed_score INTEGER CHECK (reviewed_score BETWEEN 0 AND 100),
    reviewer_id TEXT REFERENCES staff(id),
    review_reason TEXT,
    reviewed_at TEXT,
    PRIMARY KEY (session_id, question_index)
);
