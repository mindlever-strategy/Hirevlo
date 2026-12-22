
CREATE TABLE release_controls (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    email_paused INTEGER NOT NULL DEFAULT 0 CHECK (email_paused IN (0, 1)),
    changed_at TEXT
);
INSERT INTO release_controls (id) VALUES (1);
CREATE TABLE release_control_events (
    id INTEGER PRIMARY KEY,
    previous_paused INTEGER NOT NULL,
    updated_paused INTEGER NOT NULL,
    actor TEXT NOT NULL,
    justification TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);
CREATE TRIGGER release_control_events_no_update
BEFORE UPDATE ON release_control_events
BEGIN
    SELECT RAISE(ABORT, 'Release control history is append-only');
END;
CREATE TRIGGER release_control_events_no_delete
BEFORE DELETE ON release_control_events
BEGIN
    SELECT RAISE(ABORT, 'Release control history is append-only');
END;
CREATE TABLE model_calls (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    operation_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    model_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('completed', 'failed')),
    latency_ms INTEGER NOT NULL CHECK (latency_ms >= 0),
    input_tokens INTEGER,
    output_tokens INTEGER,
    estimated_usd REAL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX model_calls_opening ON model_calls(opening_id, recorded_at);
