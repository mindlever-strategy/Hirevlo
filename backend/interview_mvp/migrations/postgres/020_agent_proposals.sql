-- PostgreSQL translation of SQLite migration 020 (agent proposals). Same columns, in the same order.
CREATE TABLE agent_proposals (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    application_id TEXT,
    agent TEXT NOT NULL,
    action TEXT NOT NULL,
    approver_role TEXT NOT NULL CHECK (approver_role IN ('recruiter', 'hiring_manager')),
    dedupe_key TEXT NOT NULL UNIQUE,
    summary TEXT NOT NULL,
    payload TEXT NOT NULL,
    evidence TEXT NOT NULL,
    flags TEXT NOT NULL,
    shadow INTEGER NOT NULL DEFAULT 0 CHECK (shadow IN (0, 1)),
    status TEXT NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending', 'applying', 'approved', 'rejected', 'stale', 'failed')),
    created_at TEXT NOT NULL,
    decided_by TEXT,
    decided_at TEXT,
    reason TEXT,
    final_payload TEXT,
    outcome TEXT,
    last_error TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);
ALTER TABLE agent_proposals ADD CONSTRAINT agent_proposals_opening_id_fkey
    FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE agent_proposals ADD CONSTRAINT agent_proposals_application_id_fkey
    FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE agent_proposals ADD CONSTRAINT agent_proposals_decided_by_fkey
    FOREIGN KEY (decided_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
CREATE INDEX agent_proposals_inbox ON agent_proposals(opening_id, status, shadow);
CREATE INDEX agent_proposals_application ON agent_proposals(application_id);
CREATE TABLE opening_agent_runs (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    opening_id TEXT NOT NULL,
    agent TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0,
    ready_at DOUBLE PRECISION NOT NULL,
    lease_until DOUBLE PRECISION,
    lease_token TEXT,
    result TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);
ALTER TABLE opening_agent_runs ADD CONSTRAINT opening_agent_runs_opening_id_fkey
    FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
CREATE INDEX opening_agent_runs_queue ON opening_agent_runs(status, ready_at);
ALTER TABLE release_controls ADD COLUMN agents_paused INTEGER NOT NULL DEFAULT 0 CHECK (agents_paused IN (0, 1));
ALTER TABLE release_control_events ADD COLUMN control TEXT NOT NULL DEFAULT 'email';
ALTER TABLE model_calls ADD COLUMN exported_at TEXT;
UPDATE model_calls SET exported_at = 'skipped';
CREATE INDEX model_calls_unexported ON model_calls(recorded_at) WHERE exported_at IS NULL;
