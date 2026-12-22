-- Screening agent runs (LangGraph). A run is a `tasks` row of kind 'agent_run'; these tables describe what it did.
-- Both tables cascade from `tasks`, so candidate erasure (which deletes the application's tasks) removes them too.
-- agent_steps holds no candidate text: tool name, a hash of the arguments and a summary made of evidence ids.
CREATE TABLE agent_steps (
    task_id TEXT NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    step_no INTEGER NOT NULL CHECK (step_no >= 1),
    tool TEXT NOT NULL,
    args_hash TEXT NOT NULL,
    result_summary TEXT NOT NULL,
    duration_ms INTEGER NOT NULL CHECK (duration_ms >= 0),
    cost_usd REAL,
    input_tokens INTEGER,
    output_tokens INTEGER,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (task_id, step_no)
);
-- One row per finished run. binding = 0 is a shadow run: stored for comparison, never shown as the recommendation.
CREATE TABLE agent_results (
    task_id TEXT PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    application_id TEXT NOT NULL REFERENCES applications(id),
    criteria_id TEXT NOT NULL,
    profile_revision INTEGER NOT NULL,
    binding INTEGER NOT NULL CHECK (binding IN (0, 1)),
    status TEXT NOT NULL CHECK (status IN ('completed', 'halted', 'failed')),
    halt_reason TEXT,
    recommendation TEXT,
    score REAL,
    coverage REAL,
    result TEXT,
    usage TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX agent_results_application ON agent_results(application_id, criteria_id, profile_revision);
