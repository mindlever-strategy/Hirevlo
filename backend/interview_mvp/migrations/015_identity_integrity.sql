-- M8: identity checks and answer integrity for voice rounds.

-- Which variant of each question a candidate was given (JSON list of indexes; NULL = the first variant everywhere),
-- and a per-session identity mode set when a recruiter lowers photo checks to email code for an accommodation.
ALTER TABLE assessment_sessions ADD COLUMN question_plan TEXT;
ALTER TABLE assessment_sessions ADD COLUMN identity_mode TEXT CHECK (identity_mode IS NULL OR identity_mode = 'email_code');

-- A question's text is revealed when the candidate starts it; the answer deadline runs from that moment.
CREATE TABLE assessment_question_starts (
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    question_index INTEGER NOT NULL CHECK (question_index >= 0),
    started_at TEXT NOT NULL,
    started_epoch REAL NOT NULL,
    tab_switches INTEGER NOT NULL DEFAULT 0 CHECK (tab_switches BETWEEN 0 AND 1000),
    PRIMARY KEY (session_id, question_index)
);

-- One-time email codes and the verified browser. Only digests are stored.
CREATE TABLE candidate_verifications (
    session_id TEXT PRIMARY KEY REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    code_digest TEXT,
    code_expires REAL,
    attempts INTEGER NOT NULL DEFAULT 0,
    send_times TEXT NOT NULL DEFAULT '[]',
    verified_at TEXT,
    browser_digest TEXT,
    browser_expires REAL
);

-- The recruiter approves the code email's wording once per opening; codes are then sent without approving each one.
CREATE TABLE verification_templates (
    opening_id TEXT PRIMARY KEY REFERENCES openings(id),
    approved_by TEXT NOT NULL REFERENCES staff(id),
    approved_at TEXT NOT NULL,
    justification TEXT NOT NULL
);

-- ID photo, selfie and webcam stills, taken in the browser. JPEG only; deleted 30 days after the opening ends and on erasure.
CREATE TABLE identity_captures (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('id_document', 'selfie', 'answer_still')),
    question_index INTEGER,
    mime_type TEXT NOT NULL,
    image BLOB NOT NULL,
    digest TEXT NOT NULL,
    captured_at TEXT NOT NULL
);
CREATE INDEX identity_captures_session ON identity_captures(session_id, kind);

-- A person compares the identity evidence by eye: after the voice round, and again at the live interview.
CREATE TABLE identity_reviews (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    session_id TEXT REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    round_id TEXT REFERENCES hiring_rounds(id),
    outcome TEXT NOT NULL CHECK (outcome IN ('consistent', 'flag', 'confirmed_at_interview')),
    reason TEXT NOT NULL,
    reviewer_id TEXT NOT NULL REFERENCES staff(id),
    created_at TEXT NOT NULL
);
CREATE INDEX identity_reviews_application ON identity_reviews(application_id, created_at);

-- Speaker check from transcription: 'single', 'multiple' or 'unavailable' (providers that can't tell speakers apart).
ALTER TABLE assessment_analysis ADD COLUMN voice_check TEXT;
