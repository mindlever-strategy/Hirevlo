
CREATE TABLE email_replies (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL UNIQUE,
    sender TEXT NOT NULL,
    recipients TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    received_at TEXT NOT NULL,
    application_id TEXT REFERENCES applications(id),
    thread_message_id TEXT REFERENCES email_messages(id),
    handled_by TEXT REFERENCES staff(id),
    handled_at TEXT,
    resolution_note TEXT
);
CREATE INDEX email_replies_application ON email_replies(application_id, received_at);
CREATE INDEX email_replies_unmatched ON email_replies(sender) WHERE application_id IS NULL;
CREATE TABLE email_messages (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    decision_id TEXT NOT NULL REFERENCES decisions(id),
    reply_id TEXT UNIQUE REFERENCES email_replies(id),
    template TEXT NOT NULL,
    thread_token TEXT NOT NULL UNIQUE,
    created_by TEXT NOT NULL REFERENCES staff(id),
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX one_email_per_decision ON email_messages(decision_id) WHERE reply_id IS NULL;
CREATE INDEX email_messages_application ON email_messages(application_id, created_at);
CREATE TABLE email_versions (
    id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL REFERENCES email_messages(id),
    revision INTEGER NOT NULL,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    created_by TEXT NOT NULL REFERENCES staff(id),
    created_at TEXT NOT NULL,
    UNIQUE (message_id, revision)
);
CREATE TRIGGER email_versions_immutable
BEFORE UPDATE ON email_versions
BEGIN
    SELECT RAISE(ABORT, 'Email versions are immutable');
END;
CREATE TABLE email_sends (
    id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL UNIQUE REFERENCES email_versions(id),
    task_id TEXT NOT NULL UNIQUE REFERENCES tasks(id),
    approved_by TEXT NOT NULL REFERENCES staff(id),
    approved_at TEXT NOT NULL,
    justification TEXT NOT NULL,
    provider_reference TEXT UNIQUE
);
CREATE TABLE email_provider_events (
    id TEXT PRIMARY KEY,
    provider_reference TEXT NOT NULL,
    event_type TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
CREATE INDEX email_provider_events_reference ON email_provider_events(provider_reference, occurred_at);
