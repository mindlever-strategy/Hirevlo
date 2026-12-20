-- PostgreSQL translation of SQLite migration 018 (screening agent runs). Same columns, in the same order.
-- agent_results.result is JSONB (read back as text); rowid is the explicit insertion-order column used everywhere.
CREATE TABLE agent_steps (
    task_id TEXT NOT NULL,
    step_no INTEGER NOT NULL CHECK (step_no >= 1),
    tool TEXT NOT NULL,
    args_hash TEXT NOT NULL,
    result_summary TEXT NOT NULL,
    duration_ms INTEGER NOT NULL CHECK (duration_ms >= 0),
    cost_usd DOUBLE PRECISION,
    input_tokens INTEGER,
    output_tokens INTEGER,
    recorded_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (task_id, step_no)
);
CREATE TABLE agent_results (
    task_id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    criteria_id TEXT NOT NULL,
    profile_revision INTEGER NOT NULL,
    binding INTEGER NOT NULL CHECK (binding IN (0, 1)),
    status TEXT NOT NULL CHECK (status IN ('completed', 'halted', 'failed')),
    halt_reason TEXT,
    recommendation TEXT,
    score DOUBLE PRECISION,
    coverage DOUBLE PRECISION,
    result JSONB,
    usage TEXT NOT NULL,
    created_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);
ALTER TABLE agent_steps ADD CONSTRAINT agent_steps_task_id_fkey
    FOREIGN KEY (task_id) REFERENCES tasks (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE agent_results ADD CONSTRAINT agent_results_task_id_fkey
    FOREIGN KEY (task_id) REFERENCES tasks (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE agent_results ADD CONSTRAINT agent_results_application_id_fkey
    FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
CREATE INDEX agent_results_application ON agent_results(application_id, criteria_id, profile_revision);
