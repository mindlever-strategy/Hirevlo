-- Customer companies, what each opening may use, and the product owner's account.
-- Everything that exists today belongs to one internal company, which has no limit and no charge.
CREATE TABLE customers (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    internal INTEGER NOT NULL DEFAULT 0 CHECK (internal IN (0, 1)),
    created_at TEXT NOT NULL,
    suspended_at TEXT
);
INSERT INTO customers (id, name, internal, created_at) VALUES ('internal', 'Internal', 1, to_char(now() AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.MS') || '+00:00');

-- An owner has no company (customer_id NULL), so no opening is ever theirs.
ALTER TABLE staff ADD COLUMN customer_id TEXT DEFAULT 'internal' REFERENCES customers(id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE staff ADD COLUMN name TEXT;
ALTER TABLE staff ADD COLUMN email TEXT;
ALTER TABLE staff ADD COLUMN is_owner INTEGER NOT NULL DEFAULT 0 CHECK (is_owner IN (0, 1));
ALTER TABLE staff ADD COLUMN last_sign_in_at TEXT;
ALTER TABLE openings ADD COLUMN customer_id TEXT NOT NULL DEFAULT 'internal' REFERENCES customers(id) DEFERRABLE INITIALLY IMMEDIATE;
CREATE INDEX staff_customer ON staff(customer_id);
CREATE INDEX openings_customer ON openings(customer_id);

-- Prices are copied here in cents when the offer is set, so a later list-price change leaves agreed deals alone.
-- offer NULL: none chosen yet. hold: paused by the owner ('opening') or by suspending the company ('customer').
CREATE TABLE opening_offers (
    opening_id TEXT PRIMARY KEY REFERENCES openings(id) DEFERRABLE INITIALLY IMMEDIATE,
    offer TEXT,
    base_cents INTEGER NOT NULL DEFAULT 0 CHECK (base_cents >= 0),
    included INTEGER NOT NULL DEFAULT 0 CHECK (included >= 0),
    extra_cents INTEGER NOT NULL DEFAULT 0 CHECK (extra_cents >= 0),
    hard_limit INTEGER,
    free_candidates INTEGER NOT NULL DEFAULT 0 CHECK (free_candidates >= 0),
    hold TEXT CHECK (hold IN ('opening', 'customer'))
);

-- One row per candidate who counts towards usage. No reference to applications: the count outlives candidate erasure.
CREATE TABLE assessed_candidates (
    opening_id TEXT NOT NULL REFERENCES openings(id) DEFERRABLE INITIALLY IMMEDIATE,
    application_id TEXT NOT NULL,
    first_at TEXT NOT NULL,
    PRIMARY KEY (opening_id, application_id)
);
-- Past usage: the first time each candidate submitted a voice round, test or take-home, or booked an interview.
INSERT INTO assessed_candidates (opening_id, application_id, first_at)
SELECT opening_id, application_id, MIN(done_at) FROM (
    SELECT opening_id, application_id, submitted_at AS done_at FROM assessment_sessions WHERE submitted_at IS NOT NULL
    UNION ALL
    SELECT a.opening_id, s.application_id, s.submitted_at FROM round_sessions s
        JOIN hiring_rounds r ON r.id = s.round_id JOIN applications a ON a.id = s.application_id
        WHERE s.submitted_at IS NOT NULL AND r.kind <> 'knockout'
    UNION ALL
    SELECT opening_id, application_id, occurred_at FROM audit_events
        WHERE action = 'schedule.booked' AND application_id IS NOT NULL
) AS done GROUP BY opening_id, application_id;

CREATE TABLE customer_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id TEXT NOT NULL REFERENCES customers(id) DEFERRABLE INITIALLY IMMEDIATE,
    opening_id TEXT REFERENCES openings(id) DEFERRABLE INITIALLY IMMEDIATE,
    actor TEXT NOT NULL REFERENCES staff(id) DEFERRABLE INITIALLY IMMEDIATE,
    action TEXT NOT NULL,
    summary TEXT NOT NULL,
    justification TEXT NOT NULL,
    previous_value TEXT NOT NULL,
    updated_value TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);
CREATE INDEX customer_events_customer ON customer_events(customer_id, id);
CREATE TRIGGER customer_events_no_update BEFORE UPDATE ON customer_events
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Customer change history is append-only');
CREATE TRIGGER customer_events_no_delete BEFORE DELETE ON customer_events
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Customer change history is append-only');

CREATE TABLE staff_setup_links (
    token_digest TEXT PRIMARY KEY,
    staff_id TEXT NOT NULL UNIQUE REFERENCES staff(id) DEFERRABLE INITIALLY IMMEDIATE,
    totp_secret TEXT NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL
);
