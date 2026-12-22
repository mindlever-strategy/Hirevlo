CREATE TABLE erased_email_identifiers (
    kind TEXT NOT NULL CHECK (kind IN ('reply', 'thread', 'send')),
    digest TEXT NOT NULL,
    PRIMARY KEY (kind, digest)
);

DROP TRIGGER audit_events_no_update;
CREATE TRIGGER audit_events_no_update
BEFORE UPDATE ON audit_events
WHEN NOT (
    NEW.id = OLD.id AND NEW.opening_id = OLD.opening_id AND NEW.actor = OLD.actor
    AND NEW.action = OLD.action AND NEW.occurred_at = OLD.occurred_at
    AND NEW.application_id IS NULL
    AND NEW.justification = 'Candidate content erased under approved policy'
    AND NEW.previous_value = 'null' AND NEW.updated_value = '{"redacted": true}'
)
BEGIN
    SELECT RAISE(ABORT, 'Audit history is append-only except for approved candidate-content redaction');
END;
