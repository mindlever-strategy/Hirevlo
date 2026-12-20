
CREATE TABLE screening_results (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
    application_id TEXT NOT NULL REFERENCES applications(id),
    criteria_id TEXT NOT NULL REFERENCES criteria_versions(id),
    profile_revision INTEGER NOT NULL,
    review_version INTEGER NOT NULL,
    recommendation TEXT NOT NULL CHECK (recommendation IN ('shortlist', 'manual_review', 'reject')),
    score REAL CHECK (score BETWEEN 0 AND 100),
    coverage REAL NOT NULL CHECK (coverage BETWEEN 0 AND 100),
    result TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY (application_id, profile_revision)
      REFERENCES resume_profile_versions(application_id, revision)
);
CREATE INDEX screening_results_application ON screening_results(application_id, created_at);
ALTER TABLE decisions ADD COLUMN screening_result_id TEXT REFERENCES screening_results(id);
ALTER TABLE decisions ADD COLUMN review_action TEXT CHECK (review_action IN ('approve', 'clarify', 'override'));
CREATE UNIQUE INDEX decisions_one_per_screening ON decisions(screening_result_id) WHERE screening_result_id IS NOT NULL;
CREATE TRIGGER screening_results_no_update
BEFORE UPDATE ON screening_results
BEGIN
    SELECT RAISE(ABORT, 'Screening recommendations are immutable');
END;
CREATE TRIGGER screening_decisions_no_update
BEFORE UPDATE ON decisions WHEN OLD.screening_result_id IS NOT NULL
BEGIN
    SELECT RAISE(ABORT, 'Recruiter screening decisions are immutable');
END;
