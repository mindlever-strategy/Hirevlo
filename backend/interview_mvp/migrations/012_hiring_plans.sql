-- Flexible workflow, phase A: each opening follows a hiring plan, an ordered list of rounds.
-- Round 1 is always the resume screen (the existing M1-M5 flow). Later rounds are voice rounds
-- (the existing audio assessment) or live interviews. Existing openings move to a plan that
-- matches today's fixed flow, so nothing they do changes.

CREATE TABLE hiring_plans (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    revision INTEGER NOT NULL,
    template_key TEXT NOT NULL,
    created_by TEXT REFERENCES staff(id),
    created_at TEXT NOT NULL,
    approved_by TEXT REFERENCES staff(id),
    approved_at TEXT,
    justification TEXT NOT NULL,
    UNIQUE (opening_id, revision)
);

CREATE TABLE hiring_rounds (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL REFERENCES hiring_plans(id) ON DELETE CASCADE,
    position INTEGER NOT NULL CHECK (position >= 1),
    kind TEXT NOT NULL CHECK (kind IN ('resume_screen', 'async_voice', 'live_interview')),
    name TEXT NOT NULL,
    interviewer TEXT,
    decided_by TEXT NOT NULL CHECK (decided_by IN ('recruiter', 'hiring_manager')),
    UNIQUE (plan_id, position)
);

-- Outcomes of live-interview rounds. Resume and voice rounds keep their existing records
-- (screening decisions and finalist approvals). Append-only: a later row never edits an earlier one.
CREATE TABLE round_decisions (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    round_id TEXT NOT NULL REFERENCES hiring_rounds(id),
    outcome TEXT NOT NULL CHECK (outcome IN ('advance', 'reject')),
    decided_by TEXT NOT NULL REFERENCES staff(id),
    decided_at TEXT NOT NULL,
    justification TEXT NOT NULL
);
CREATE INDEX round_decisions_application ON round_decisions(application_id, round_id);

CREATE TRIGGER hiring_plans_no_edit_approved
BEFORE UPDATE ON hiring_plans WHEN OLD.approved_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'Approved hiring plans are immutable');
END;

-- Once a plan is approved its rounds keep their order and type. Only a round's display name and
-- interviewer may change, and the application audits that change.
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

CREATE TRIGGER round_decisions_append_only_update
BEFORE UPDATE ON round_decisions
BEGIN
    SELECT RAISE(ABORT, 'Round decisions are append-only');
END;

ALTER TABLE openings ADD COLUMN active_plan_id TEXT REFERENCES hiring_plans(id);
ALTER TABLE assessment_versions ADD COLUMN round_id TEXT REFERENCES hiring_rounds(id);

-- Move every existing opening to the "current flow" plan: resume screen, voice round, final interview.
CREATE TEMP TABLE plan_ids AS
SELECT id AS opening_id, lower(hex(randomblob(16))) AS plan_id, lower(hex(randomblob(16))) AS resume_id,
       lower(hex(randomblob(16))) AS voice_id, lower(hex(randomblob(16))) AS live_id,
       COALESCE(final_round_title, 'CEO interview') AS live_name, final_round_interviewer AS live_interviewer
FROM openings;

INSERT INTO hiring_plans (id, opening_id, revision, template_key, created_by, created_at, approved_by, approved_at, justification)
SELECT plan_id, opening_id, 1, 'current', NULL, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'), NULL, strftime('%Y-%m-%dT%H:%M:%fZ', 'now'),
       'Moved to a hiring plan that matches the existing fixed flow'
FROM plan_ids;

INSERT INTO hiring_rounds (id, plan_id, position, kind, name, interviewer, decided_by)
SELECT resume_id, plan_id, 1, 'resume_screen', 'Resume screen', NULL, 'recruiter' FROM plan_ids
UNION ALL SELECT voice_id, plan_id, 2, 'async_voice', 'Voice round', NULL, 'hiring_manager' FROM plan_ids
UNION ALL SELECT live_id, plan_id, 3, 'live_interview', live_name, live_interviewer, 'hiring_manager' FROM plan_ids;

UPDATE openings SET active_plan_id = (SELECT plan_id FROM plan_ids WHERE plan_ids.opening_id = openings.id);
-- Published question sets are locked by a trigger. Lift it only for this one-off link to the voice
-- round (questions and settings are untouched), then restore it exactly as defined in 008.
DROP TRIGGER assessment_versions_no_edit_approved;
UPDATE assessment_versions SET round_id = (SELECT voice_id FROM plan_ids WHERE plan_ids.opening_id = assessment_versions.opening_id);
CREATE TRIGGER assessment_versions_no_edit_approved
BEFORE UPDATE ON assessment_versions WHEN OLD.approved_at IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'Approved assessment versions are immutable');
END;

DROP TABLE plan_ids;
