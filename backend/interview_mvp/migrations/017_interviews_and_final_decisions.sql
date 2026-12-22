-- foreign_keys: off
-- Preserve opening identity and all references while allowing normal closure.
CREATE TABLE openings_new (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'active', 'paused', 'terminated', 'closed')),
    version INTEGER NOT NULL DEFAULT 1,
    active_criteria_id TEXT REFERENCES criteria_versions(id),
    final_round_title TEXT,
    final_round_interviewer TEXT,
    active_plan_id TEXT REFERENCES hiring_plans(id),
    candidate_access_mode TEXT NOT NULL DEFAULT 'link' CHECK (candidate_access_mode IN ('link', 'email_code')),
    support_email TEXT,
    created_at TEXT,
    closed_at TEXT
);
INSERT INTO openings_new (id, title, state, version, active_criteria_id, final_round_title,
    final_round_interviewer, active_plan_id, candidate_access_mode, support_email, created_at)
SELECT id, title, state, version, active_criteria_id, final_round_title, final_round_interviewer,
    active_plan_id, candidate_access_mode, support_email, created_at FROM openings;
DROP TABLE openings;
ALTER TABLE openings_new RENAME TO openings;

CREATE TABLE interview_assignments (
    round_id TEXT NOT NULL REFERENCES hiring_rounds(id),
    staff_id TEXT NOT NULL REFERENCES staff(id),
    email TEXT NOT NULL,
    buffer_minutes INTEGER NOT NULL DEFAULT 0 CHECK (buffer_minutes BETWEEN 0 AND 120),
    assigned_by TEXT NOT NULL REFERENCES staff(id),
    assigned_at TEXT NOT NULL,
    PRIMARY KEY (round_id, staff_id)
);
CREATE INDEX interview_assignments_staff ON interview_assignments(staff_id);
CREATE TABLE interviewer_blocks (
    id TEXT PRIMARY KEY,
    staff_id TEXT NOT NULL REFERENCES staff(id),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE slot_confirmations (
    slot_id TEXT NOT NULL REFERENCES interview_slots(id) ON DELETE CASCADE,
    staff_id TEXT NOT NULL REFERENCES staff(id),
    confirmed_at TEXT NOT NULL,
    PRIMARY KEY (slot_id, staff_id)
);
CREATE TABLE slot_external_checks (
    slot_id TEXT PRIMARY KEY REFERENCES interview_slots(id) ON DELETE CASCADE,
    checked_by TEXT NOT NULL REFERENCES staff(id),
    checked_at TEXT NOT NULL,
    reason TEXT NOT NULL
);
ALTER TABLE interview_bookings ADD COLUMN revision INTEGER NOT NULL DEFAULT 0;
ALTER TABLE interview_bookings ADD COLUMN hold_until REAL;
CREATE TABLE booking_confirmations (
    booking_id TEXT NOT NULL REFERENCES interview_bookings(id) ON DELETE CASCADE,
    revision INTEGER NOT NULL,
    staff_id TEXT NOT NULL REFERENCES staff(id),
    confirmed_at TEXT NOT NULL,
    PRIMARY KEY (booking_id, revision, staff_id)
);
CREATE TABLE interview_feedback (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    round_id TEXT NOT NULL REFERENCES hiring_rounds(id),
    staff_id TEXT NOT NULL REFERENCES staff(id),
    revision INTEGER NOT NULL,
    notes TEXT NOT NULL,
    scorecard TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    UNIQUE (application_id, round_id, staff_id, revision)
);

CREATE TABLE final_hiring_decisions (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL REFERENCES openings(id),
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    plan_id TEXT NOT NULL REFERENCES hiring_plans(id),
    criteria_id TEXT REFERENCES criteria_versions(id),
    snapshot TEXT NOT NULL,
    evidence TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('hire', 'reject', 'hold', 'additional_interview', 'reassessment', 'withdraw')),
    reason TEXT NOT NULL,
    review_at TEXT,
    decided_by TEXT REFERENCES staff(id),
    decided_at TEXT NOT NULL,
    prior_id TEXT REFERENCES final_hiring_decisions(id) ON DELETE CASCADE
);
CREATE INDEX final_decisions_application ON final_hiring_decisions(application_id);
CREATE TABLE candidate_followups (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    decision_id TEXT NOT NULL UNIQUE REFERENCES final_hiring_decisions(id) ON DELETE CASCADE,
    instructions TEXT NOT NULL,
    due_at TEXT NOT NULL,
    response TEXT,
    submitted_at TEXT,
    reviewed_by TEXT REFERENCES staff(id),
    reviewed_at TEXT,
    score INTEGER CHECK (score BETWEEN 0 AND 100),
    review_reason TEXT,
    cancelled_at TEXT
);
CREATE TABLE candidate_status_links (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL UNIQUE REFERENCES applications(id) ON DELETE CASCADE,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at REAL NOT NULL,
    created_at TEXT NOT NULL,
    access_mode TEXT NOT NULL DEFAULT 'email_code' CHECK (access_mode = 'email_code')
);

-- Notifications share the existing approval, version, dispatch and delivery machinery.
-- A workflow event can predate the screening decision, so that reference is optional for event messages.
CREATE TABLE email_messages_new (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL REFERENCES applications(id),
    decision_id TEXT REFERENCES decisions(id),
    reply_id TEXT UNIQUE REFERENCES email_replies(id),
    template TEXT NOT NULL,
    thread_token TEXT NOT NULL UNIQUE,
    created_by TEXT NOT NULL REFERENCES staff(id),
    created_at TEXT NOT NULL,
    invite_kind TEXT CHECK (invite_kind IS NULL OR invite_kind IN ('voice', 'round', 'booking')),
    invite_round_id TEXT REFERENCES hiring_rounds(id),
    invite_session_id TEXT,
    invite_link_digest TEXT,
    notice_key TEXT UNIQUE,
    notice_kind TEXT,
    notice_ref TEXT,
    notice_recipient TEXT,
    notice_context TEXT,
    CHECK ((notice_key IS NOT NULL AND notice_kind IS NOT NULL AND notice_recipient IS NOT NULL) OR decision_id IS NOT NULL)
);
INSERT INTO email_messages_new (id, application_id, decision_id, reply_id, template, thread_token, created_by,
    created_at, invite_kind, invite_round_id, invite_session_id, invite_link_digest)
SELECT id, application_id, decision_id, reply_id, template, thread_token, created_by, created_at,
    invite_kind, invite_round_id, invite_session_id, invite_link_digest FROM email_messages;
DROP TABLE email_messages;
ALTER TABLE email_messages_new RENAME TO email_messages;
CREATE INDEX email_messages_application ON email_messages(application_id, created_at);
CREATE UNIQUE INDEX one_email_per_decision ON email_messages(decision_id)
WHERE reply_id IS NULL AND invite_kind IS NULL AND notice_key IS NULL;
