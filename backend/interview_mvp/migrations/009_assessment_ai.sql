CREATE TABLE assessment_analysis (
    session_id TEXT NOT NULL,
    question_index INTEGER NOT NULL,
    operation_id TEXT NOT NULL UNIQUE,
    phase TEXT NOT NULL DEFAULT 'transcribe' CHECK (phase IN ('transcribe', 'cleanup', 'evaluate', 'done')),
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    next_at REAL NOT NULL DEFAULT 0,
    lease_token TEXT,
    lease_until REAL,
    failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    provider_job TEXT,
    provider_bucket TEXT,
    provider_region TEXT,
    cleanup_needed INTEGER NOT NULL DEFAULT 0 CHECK (cleanup_needed IN (0, 1)),
    transcript TEXT,
    confidence REAL CHECK (confidence BETWEEN 0 AND 1),
    evaluation TEXT,
    score INTEGER CHECK (score BETWEEN 0 AND 100),
    requires_review INTEGER NOT NULL DEFAULT 0 CHECK (requires_review IN (0, 1)),
    model_id TEXT,
    completed_at TEXT,
    PRIMARY KEY (session_id, question_index),
    FOREIGN KEY (session_id, question_index) REFERENCES assessment_answers(session_id, question_index) ON DELETE CASCADE
);

INSERT INTO assessment_analysis (session_id, question_index, operation_id)
SELECT a.session_id, a.question_index, 'assessment:' || a.session_id || ':' || a.question_index
FROM assessment_answers a JOIN assessment_sessions s ON s.id = a.session_id WHERE s.submitted_at IS NOT NULL;

CREATE TABLE assessment_answer_reviews (
    session_id TEXT NOT NULL,
    question_index INTEGER NOT NULL,
    score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
    reviewer_id TEXT NOT NULL REFERENCES staff(id),
    justification TEXT NOT NULL,
    reviewed_at TEXT NOT NULL,
    PRIMARY KEY (session_id, question_index),
    FOREIGN KEY (session_id, question_index) REFERENCES assessment_analysis(session_id, question_index) ON DELETE CASCADE
);

CREATE TABLE assessment_finalist_approvals (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    assessment_id TEXT NOT NULL REFERENCES assessment_versions(id),
    snapshot TEXT NOT NULL,
    approved_by TEXT NOT NULL REFERENCES staff(id),
    approved_at TEXT NOT NULL,
    justification TEXT NOT NULL
);

CREATE TABLE assessment_finalists (
    approval_id TEXT NOT NULL REFERENCES assessment_finalist_approvals(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    rank INTEGER NOT NULL CHECK (rank BETWEEN 1 AND 3),
    score REAL NOT NULL CHECK (score BETWEEN 0 AND 100),
    PRIMARY KEY (approval_id, rank),
    UNIQUE (approval_id, session_id)
);
