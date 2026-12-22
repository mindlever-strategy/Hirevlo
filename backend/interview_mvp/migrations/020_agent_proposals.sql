-- Agents prepare, people decide. An agent never changes a hiring record: it writes a proposal here, and the existing
-- guarded function runs only when a person with the right role approves it.
CREATE TABLE agent_proposals (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    application_id TEXT REFERENCES applications(id),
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
    decided_by TEXT REFERENCES staff(id),
    decided_at TEXT,
    reason TEXT,
    final_payload TEXT,
    outcome TEXT,
    last_error TEXT
);
CREATE INDEX agent_proposals_inbox ON agent_proposals(opening_id, status, shadow);
CREATE INDEX agent_proposals_application ON agent_proposals(application_id);
-- Agent work about an opening rather than one candidate (tasks need an application). Leased like criteria drafts.
CREATE TABLE opening_agent_runs (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    agent TEXT NOT NULL,
    payload TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled')),
    attempts INTEGER NOT NULL DEFAULT 0,
    ready_at REAL NOT NULL,
    lease_until REAL,
    lease_token TEXT,
    result TEXT,
    last_error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX opening_agent_runs_queue ON opening_agent_runs(status, ready_at);
-- One switch that stops all new agent work, beside the email pause. Approving what is already prepared still works.
ALTER TABLE release_controls ADD COLUMN agents_paused INTEGER NOT NULL DEFAULT 0 CHECK (agents_paused IN (0, 1));
ALTER TABLE release_control_events ADD COLUMN control TEXT NOT NULL DEFAULT 'email';
-- Usage reporting (MetricAI): when a row was reported. Rows from before this migration are never sent.
ALTER TABLE model_calls ADD COLUMN exported_at TEXT;
UPDATE model_calls SET exported_at = 'skipped';
CREATE INDEX model_calls_unexported ON model_calls(recorded_at) WHERE exported_at IS NULL;
