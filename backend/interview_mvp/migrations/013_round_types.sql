-- foreign_keys: off
-- Flexible workflow, phase B: knock-out questions, written tests, take-home assignments, manual steps
-- and interview scorecards. hiring_rounds is rebuilt to widen its kind CHECK; foreign keys are off so
-- the rebuild doesn't cascade into round_decisions or assessment_versions.

DROP TRIGGER hiring_rounds_structure_locked;
DROP TRIGGER hiring_rounds_no_delete_approved;

CREATE TABLE hiring_rounds_new (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES hiring_plans(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 1),
    kind TEXT NOT NULL CHECK (kind IN ('resume_screen', 'async_voice', 'live_interview', 'knockout', 'written_test',
                                       'take_home', 'manual_step')),
    name TEXT NOT NULL,
    interviewer TEXT,
    decided_by TEXT NOT NULL CHECK (decided_by IN ('recruiter', 'hiring_manager')),
    UNIQUE (plan_id, position)
);
INSERT INTO hiring_rounds_new SELECT id, plan_id, position, kind, name, interviewer, decided_by FROM hiring_rounds;
DROP TABLE hiring_rounds;
ALTER TABLE hiring_rounds_new RENAME TO hiring_rounds;

CREATE TRIGGER hiring_rounds_structure_locked
BEFORE UPDATE ON hiring_rounds
WHEN (SELECT approved_at FROM hiring_plans WHERE id = OLD.plan_id) IS NOT NULL
 AND (NEW.plan_id IS NOT OLD.plan_id OR NEW.position IS NOT OLD.position OR NEW.kind IS NOT OLD.kind
      OR NEW.decided_by IS NOT OLD.decided_by)
BEGIN
    SELECT RAISE(ABORT, 'The rounds of an approved hiring plan cannot be reordered or changed in type');
END;

CREATE TRIGGER hiring_rounds_no_delete_approved
BEFORE DELETE ON hiring_rounds
WHEN (SELECT approved_at FROM hiring_plans WHERE id = OLD.plan_id) IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'The rounds of an approved hiring plan cannot be removed');
END;

-- What a round asks: questions, a brief, scorecard areas or instructions. Drafted, then published by
-- the hiring manager and locked, like voice-round question sets.
CREATE TABLE round_content (
    id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL REFERENCES hiring_rounds(id),
    revision INTEGER NOT NULL,
    content TEXT NOT NULL,
    created_by TEXT NOT NULL REFERENCES staff(id),
    created_at TEXT NOT NULL,
    approved_by TEXT REFERENCES staff(id),
    approved_at TEXT,
    UNIQUE (round_id, revision)
);

CREATE TRIGGER round_content_no_edit_published
BEFORE UPDATE ON round_content WHEN OLD.approved_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'Published round content is immutable');
END;

-- One candidate's private link to a knock-out, written-test or take-home round, and what they sent.
CREATE TABLE round_sessions (
    id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL REFERENCES hiring_rounds(id),
    content_id TEXT NOT NULL REFERENCES round_content(id),
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at REAL NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    started_epoch REAL,
    submitted_at TEXT,
    answers TEXT NOT NULL DEFAULT '{}',
    upload BLOB,
    upload_name TEXT,
    auto_score REAL CHECK (auto_score BETWEEN 0 AND 100),
    auto_result TEXT CHECK (auto_result IN ('pass', 'review')),
    UNIQUE (application_id, round_id)
);

-- A person's marks: points for written-test short answers, or a 0-100 rubric score for a take-home.
CREATE TABLE round_reviews (
    session_id TEXT PRIMARY KEY REFERENCES round_sessions(id) ON DELETE CASCADE,
    marks TEXT NOT NULL,
    score REAL NOT NULL CHECK (score BETWEEN 0 AND 100),
    reviewer_id TEXT NOT NULL REFERENCES staff(id),
    reviewed_at TEXT NOT NULL,
    justification TEXT NOT NULL
);

-- Interview scorecards: ratings per focus area, recorded with the outcome.
ALTER TABLE round_decisions ADD COLUMN scorecard TEXT;
