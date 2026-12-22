-- foreign_keys: off
-- M7: assessment limits become settings. The question-index and finalist-rank CHECK constraints
-- (0-3 and 1-3) cannot be altered in place, so both tables are rebuilt. Foreign keys are off for
-- this migration so that dropping assessment_answers does not cascade into assessment_analysis.

ALTER TABLE assessment_versions ADD COLUMN settings TEXT;
ALTER TABLE openings ADD COLUMN final_round_title TEXT;
ALTER TABLE openings ADD COLUMN final_round_interviewer TEXT;

CREATE TABLE assessment_answers_new (
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    question_index INTEGER NOT NULL CHECK (question_index >= 0),
    mime_type TEXT NOT NULL,
    duration_ms INTEGER NOT NULL CHECK (duration_ms > 0),
    audio BLOB NOT NULL,
    digest TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1 CHECK (attempts >= 1),
    PRIMARY KEY (session_id, question_index)
);
INSERT INTO assessment_answers_new (session_id, question_index, mime_type, duration_ms, audio, digest, saved_at)
SELECT session_id, question_index, mime_type, duration_ms, audio, digest, saved_at FROM assessment_answers;
DROP TABLE assessment_answers;
ALTER TABLE assessment_answers_new RENAME TO assessment_answers;

CREATE TABLE assessment_finalists_new (
    approval_id TEXT NOT NULL REFERENCES assessment_finalist_approvals(id) ON DELETE CASCADE,
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    rank INTEGER NOT NULL CHECK (rank >= 1),
    score REAL NOT NULL CHECK (score BETWEEN 0 AND 100),
    PRIMARY KEY (approval_id, rank),
    UNIQUE (approval_id, session_id)
);
INSERT INTO assessment_finalists_new SELECT approval_id, session_id, rank, score FROM assessment_finalists;
DROP TABLE assessment_finalists;
ALTER TABLE assessment_finalists_new RENAME TO assessment_finalists;
