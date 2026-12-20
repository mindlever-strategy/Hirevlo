
ALTER TABLE criteria_versions ADD COLUMN intake TEXT NOT NULL DEFAULT '';
ALTER TABLE criteria_versions ADD COLUMN edit_version INTEGER NOT NULL DEFAULT 1;
ALTER TABLE criteria_versions ADD COLUMN generation_state TEXT NOT NULL DEFAULT 'manual'
    CHECK (generation_state IN ('manual', 'queued', 'running', 'generated', 'failed', 'cancelled'));
ALTER TABLE criteria_versions ADD COLUMN generation_source TEXT;
ALTER TABLE criteria_versions ADD COLUMN generation_error TEXT;
ALTER TABLE criteria_versions ADD COLUMN generation_token TEXT;
ALTER TABLE criteria_versions ADD COLUMN generation_lease_until REAL;
CREATE INDEX criteria_generation_queue ON criteria_versions(generation_state, opening_id);
ALTER TABLE applications ADD COLUMN rescreen_required INTEGER NOT NULL DEFAULT 0
    CHECK (rescreen_required IN (0, 1));
