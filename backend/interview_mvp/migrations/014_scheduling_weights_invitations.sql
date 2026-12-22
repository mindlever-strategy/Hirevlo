-- Flexible workflow, phase C: round weights, interview scheduling and emailed round invitations.

-- How much each round counts towards a candidate's overall score (0-100). Weights only order and summarise;
-- people still decide who moves on. Editable after approval, like round names.
ALTER TABLE hiring_rounds ADD COLUMN weight INTEGER CHECK (weight IS NULL OR weight BETWEEN 0 AND 100);

-- Interview times offered for a live round. Times are stored in UTC.
CREATE TABLE interview_slots (
    id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL REFERENCES hiring_rounds(id),
    starts_at TEXT NOT NULL,
    minutes INTEGER NOT NULL CHECK (minutes BETWEEN 15 AND 240),
    location TEXT NOT NULL,
    created_by TEXT NOT NULL REFERENCES staff(id),
    created_at TEXT NOT NULL,
    cancelled_by TEXT REFERENCES staff(id),
    cancelled_at TEXT
);
CREATE INDEX interview_slots_round ON interview_slots(round_id, starts_at);

-- A candidate's private booking link for a live round, and the time they chose.
CREATE TABLE interview_bookings (
    id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL REFERENCES hiring_rounds(id),
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at REAL NOT NULL,
    created_at TEXT NOT NULL,
    slot_id TEXT REFERENCES interview_slots(id),
    booked_at TEXT,
    booked_by TEXT,
    UNIQUE (application_id, round_id)
);
-- One candidate per time.
CREATE UNIQUE INDEX one_booking_per_slot ON interview_bookings(slot_id) WHERE slot_id IS NOT NULL;

-- Round invitations travel through the same email review queue as outcome emails.
ALTER TABLE email_messages ADD COLUMN invite_kind TEXT CHECK (invite_kind IS NULL OR invite_kind IN ('voice', 'round', 'booking'));
ALTER TABLE email_messages ADD COLUMN invite_round_id TEXT REFERENCES hiring_rounds(id);
ALTER TABLE email_messages ADD COLUMN invite_session_id TEXT;
ALTER TABLE email_messages ADD COLUMN invite_link_digest TEXT;
DROP INDEX one_email_per_decision;
CREATE UNIQUE INDEX one_email_per_decision ON email_messages(decision_id) WHERE reply_id IS NULL AND invite_kind IS NULL;
