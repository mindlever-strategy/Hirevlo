-- PostgreSQL baseline: the schema produced by SQLite migrations 001-017, in one step.
--
-- This file is numbered 017 on purpose: PostgreSQL migration N has the same content as SQLite migration N, so a
-- later SQLite migration 018 needs a 018 file here (Database.migrate refuses to start if one is missing).
--
-- Differences from the SQLite schema, all deliberate:
--   * BLOB -> BYTEA, REAL -> DOUBLE PRECISION, COLLATE NOCASE -> the case-insensitive ICU collation "nocase".
--   * tasks.payload, tasks.result and screening_results.result are JSONB. The driver hands them back as text,
--     so code that calls json.loads() is unchanged.
--   * Every table that SQLite orders by its implicit rowid has an explicit "rowid" identity column, declared last so
--     that positional INSERTs keep working. The driver hides it from result rows, as SQLite does.
--   * audit_events.id and release_control_events.id are identity columns (INTEGER PRIMARY KEY in SQLite).
--   * The four BLOB columns (documents.contents, assessment_answers.audio, round_sessions.upload,
--     identity_captures.image) may be NULL when blob_key points at an object in the blob store (S3).
--   * Foreign keys are DEFERRABLE so candidate erasure can defer them (PRAGMA defer_foreign_keys in SQLite).
--   * Triggers are PL/pgSQL functions. failure_counters is new (the shared sign-in failure limiter).

CREATE COLLATION IF NOT EXISTS nocase (provider = icu, locale = 'und-u-ks-level2', deterministic = false);

CREATE TABLE staff (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL UNIQUE COLLATE "nocase",
    password_digest TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE staff_sessions (
    token_digest TEXT PRIMARY KEY,
    staff_id TEXT NOT NULL,
    expires_at DOUBLE PRECISION NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE opening_staff (
    opening_id TEXT NOT NULL,
    staff_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('recruiter', 'hiring_manager')),
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (opening_id, staff_id, role)
);

CREATE TABLE criteria_versions (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    content TEXT NOT NULL,
    approved_by TEXT,
    approved_at TEXT,
    intake TEXT NOT NULL DEFAULT '',
    edit_version INTEGER NOT NULL DEFAULT 1,
    generation_state TEXT NOT NULL DEFAULT 'manual' CHECK (generation_state IN ('manual', 'queued', 'running', 'generated', 'failed', 'cancelled')),
    generation_source TEXT,
    generation_error TEXT,
    generation_token TEXT,
    generation_lease_until DOUBLE PRECISION,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (opening_id, revision)
);

CREATE TABLE applications (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    name TEXT NOT NULL,
    email TEXT,
    stage TEXT NOT NULL DEFAULT 'intake',
    version INTEGER NOT NULL DEFAULT 1,
    rescreen_required INTEGER NOT NULL DEFAULT 0 CHECK (rescreen_required IN (0, 1)),
    linked_application_id TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE documents (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    contents BYTEA,
    created_at TEXT NOT NULL,
    digest TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    blob_key TEXT,
    CONSTRAINT documents_blob_present CHECK (contents IS NOT NULL OR blob_key IS NOT NULL)
);

CREATE TABLE decisions (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    criteria_id TEXT NOT NULL,
    application_version INTEGER NOT NULL,
    disposition TEXT NOT NULL CHECK (disposition IN ('shortlist', 'reject', 'clarification')),
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    justification TEXT NOT NULL,
    screening_result_id TEXT,
    review_action TEXT CHECK (review_action IN ('approve', 'clarify', 'override')),
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE communications (
    id TEXT PRIMARY KEY,
    decision_id TEXT NOT NULL UNIQUE,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    provider_reference TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE tasks (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL UNIQUE,
    opening_id TEXT NOT NULL,
    application_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'reconcile')),
    expected_stage TEXT NOT NULL,
    application_version INTEGER NOT NULL,
    criteria_id TEXT,
    communication_id TEXT UNIQUE,
    payload JSONB NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    ready_at DOUBLE PRECISION NOT NULL,
    lease_until DOUBLE PRECISION,
    lease_token TEXT,
    dispatch_started_at TEXT,
    result JSONB,
    last_error TEXT,
    updated_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    CHECK ((kind = 'email') = (communication_id IS NOT NULL))
);

CREATE TABLE audit_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    opening_id TEXT NOT NULL,
    application_id TEXT,
    actor TEXT NOT NULL,
    action TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    justification TEXT NOT NULL,
    previous_value TEXT NOT NULL,
    updated_value TEXT NOT NULL
);

CREATE TABLE resume_batches (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    upload_key TEXT,
    manifest TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (opening_id, upload_key)
);

CREATE TABLE resume_batch_files (
    id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    filename TEXT NOT NULL,
    application_id TEXT,
    document_id TEXT,
    task_id TEXT,
    error TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (batch_id, position)
);

CREATE TABLE resume_profile_versions (
    application_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    document_id TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL,
    created_by TEXT NOT NULL,
    verified_at TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (application_id, revision)
);

CREATE TABLE resume_duplicates (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    match_application_id TEXT NOT NULL,
    signal TEXT NOT NULL CHECK (signal IN ('file', 'email', 'phone', 'name')),
    resolution TEXT CHECK (resolution IN ('link', 'keep_separate', 'dismiss')),
    resolved_by TEXT,
    resolved_at TEXT,
    justification TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    CHECK (application_id <> match_application_id),
    UNIQUE (application_id, match_application_id, signal)
);

CREATE TABLE screening_results (
    id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL UNIQUE,
    application_id TEXT NOT NULL,
    criteria_id TEXT NOT NULL,
    profile_revision INTEGER NOT NULL,
    review_version INTEGER NOT NULL,
    recommendation TEXT NOT NULL CHECK (recommendation IN ('shortlist', 'manual_review', 'reject')),
    score DOUBLE PRECISION CHECK (score BETWEEN 0 AND 100),
    coverage DOUBLE PRECISION NOT NULL CHECK (coverage BETWEEN 0 AND 100),
    result JSONB NOT NULL,
    created_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE email_replies (
    id TEXT PRIMARY KEY,
    provider_id TEXT NOT NULL UNIQUE,
    sender TEXT NOT NULL,
    recipients TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    received_at TEXT NOT NULL,
    application_id TEXT,
    thread_message_id TEXT,
    handled_by TEXT,
    handled_at TEXT,
    resolution_note TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE email_versions (
    id TEXT PRIMARY KEY,
    message_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    recipient TEXT NOT NULL,
    subject TEXT NOT NULL,
    body TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (message_id, revision)
);

CREATE TABLE email_sends (
    id TEXT PRIMARY KEY,
    version_id TEXT NOT NULL UNIQUE,
    task_id TEXT NOT NULL UNIQUE,
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    justification TEXT NOT NULL,
    provider_reference TEXT UNIQUE,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE email_provider_events (
    id TEXT PRIMARY KEY,
    provider_reference TEXT NOT NULL,
    event_type TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE release_controls (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    email_paused INTEGER NOT NULL DEFAULT 0 CHECK (email_paused IN (0, 1)),
    changed_at TEXT
);

CREATE TABLE release_control_events (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    previous_paused INTEGER NOT NULL,
    updated_paused INTEGER NOT NULL,
    actor TEXT NOT NULL,
    justification TEXT NOT NULL,
    occurred_at TEXT NOT NULL
);

CREATE TABLE model_calls (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    operation_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    model_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('completed', 'failed')),
    latency_ms INTEGER NOT NULL CHECK (latency_ms >= 0),
    input_tokens INTEGER,
    output_tokens INTEGER,
    estimated_usd DOUBLE PRECISION,
    recorded_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE erased_email_identifiers (
    kind TEXT NOT NULL CHECK (kind IN ('reply', 'thread', 'send')),
    digest TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (kind, digest)
);

CREATE TABLE assessment_versions (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    criteria_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    questions TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    approved_by TEXT,
    approved_at TEXT,
    settings TEXT,
    round_id TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (opening_id, revision)
);

CREATE TABLE assessment_sessions (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    application_id TEXT NOT NULL,
    assessment_id TEXT NOT NULL,
    decision_id TEXT NOT NULL,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at DOUBLE PRECISION NOT NULL,
    created_at TEXT NOT NULL,
    consent_at TEXT,
    submitted_at TEXT,
    question_plan TEXT,
    identity_mode TEXT CHECK (identity_mode IS NULL OR identity_mode = 'email_code'),
    response_mode TEXT NOT NULL DEFAULT 'audio' CHECK (response_mode IN ('audio', 'text')),
    accommodation_by TEXT,
    accommodation_reason TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (application_id, assessment_id)
);

CREATE TABLE assessment_analysis (
    session_id TEXT NOT NULL,
    question_index INTEGER NOT NULL,
    operation_id TEXT NOT NULL UNIQUE,
    phase TEXT NOT NULL DEFAULT 'transcribe' CHECK (phase IN ('transcribe', 'cleanup', 'evaluate', 'done')),
    status TEXT NOT NULL DEFAULT 'queued' CHECK (status IN ('queued', 'running', 'completed', 'failed', 'cancelled')),
    next_at DOUBLE PRECISION NOT NULL DEFAULT 0,
    lease_token TEXT,
    lease_until DOUBLE PRECISION,
    failures INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    provider_job TEXT,
    provider_bucket TEXT,
    provider_region TEXT,
    cleanup_needed INTEGER NOT NULL DEFAULT 0 CHECK (cleanup_needed IN (0, 1)),
    transcript TEXT,
    confidence DOUBLE PRECISION CHECK (confidence BETWEEN 0 AND 1),
    evaluation TEXT,
    score INTEGER CHECK (score BETWEEN 0 AND 100),
    requires_review INTEGER NOT NULL DEFAULT 0 CHECK (requires_review IN (0, 1)),
    model_id TEXT,
    completed_at TEXT,
    transcriber_id TEXT,
    transcription_review INTEGER NOT NULL DEFAULT 0 CHECK (transcription_review IN (0, 1)),
    voice_check TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (session_id, question_index)
);

CREATE TABLE assessment_answer_reviews (
    session_id TEXT NOT NULL,
    question_index INTEGER NOT NULL,
    score INTEGER NOT NULL CHECK (score BETWEEN 0 AND 100),
    reviewer_id TEXT NOT NULL,
    justification TEXT NOT NULL,
    reviewed_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (session_id, question_index)
);

CREATE TABLE assessment_finalist_approvals (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    assessment_id TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    justification TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE assessment_answers (
    session_id TEXT NOT NULL,
    question_index INTEGER NOT NULL CHECK (question_index >= 0),
    mime_type TEXT NOT NULL,
    duration_ms INTEGER NOT NULL CHECK (duration_ms > 0),
    audio BYTEA,
    digest TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 1 CHECK (attempts >= 1),
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    blob_key TEXT,
    PRIMARY KEY (session_id, question_index),
    CONSTRAINT assessment_answers_blob_present CHECK (audio IS NOT NULL OR blob_key IS NOT NULL)
);

CREATE TABLE assessment_finalists (
    approval_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    rank INTEGER NOT NULL CHECK (rank >= 1),
    score DOUBLE PRECISION NOT NULL CHECK (score BETWEEN 0 AND 100),
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (approval_id, rank),
    UNIQUE (approval_id, session_id)
);

CREATE TABLE hiring_plans (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    template_key TEXT NOT NULL,
    created_by TEXT,
    created_at TEXT NOT NULL,
    approved_by TEXT,
    approved_at TEXT,
    justification TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (opening_id, revision)
);

CREATE TABLE round_decisions (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    round_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('advance', 'reject')),
    decided_by TEXT NOT NULL,
    decided_at TEXT NOT NULL,
    justification TEXT NOT NULL,
    scorecard TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE hiring_rounds (
    id TEXT PRIMARY KEY,
    plan_id TEXT NOT NULL,
    position INTEGER NOT NULL CHECK (position >= 1),
    kind TEXT NOT NULL CHECK (kind IN ('resume_screen', 'async_voice', 'live_interview', 'knockout', 'written_test', 'take_home', 'manual_step')),
    name TEXT NOT NULL,
    interviewer TEXT,
    decided_by TEXT NOT NULL CHECK (decided_by IN ('recruiter', 'hiring_manager')),
    weight INTEGER CHECK (weight IS NULL OR weight BETWEEN 0 AND 100),
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (plan_id, position)
);

CREATE TABLE round_content (
    id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    content TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    approved_by TEXT,
    approved_at TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (round_id, revision)
);

CREATE TABLE round_sessions (
    id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL,
    content_id TEXT NOT NULL,
    application_id TEXT NOT NULL,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at DOUBLE PRECISION NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    started_epoch DOUBLE PRECISION,
    submitted_at TEXT,
    answers TEXT NOT NULL DEFAULT '{}',
    upload BYTEA,
    upload_name TEXT,
    auto_score DOUBLE PRECISION CHECK (auto_score BETWEEN 0 AND 100),
    auto_result TEXT CHECK (auto_result IN ('pass', 'review')),
    access_mode TEXT NOT NULL DEFAULT 'link' CHECK (access_mode IN ('link', 'email_code')),
    deadline_override DOUBLE PRECISION,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    blob_key TEXT,
    UNIQUE (application_id, round_id),
    CONSTRAINT round_sessions_blob_exclusive CHECK (upload IS NULL OR blob_key IS NULL)
);

CREATE TABLE round_reviews (
    session_id TEXT PRIMARY KEY,
    marks TEXT NOT NULL,
    score DOUBLE PRECISION NOT NULL CHECK (score BETWEEN 0 AND 100),
    reviewer_id TEXT NOT NULL,
    reviewed_at TEXT NOT NULL,
    justification TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE interview_slots (
    id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    minutes INTEGER NOT NULL CHECK (minutes BETWEEN 15 AND 240),
    location TEXT NOT NULL,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    cancelled_by TEXT,
    cancelled_at TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE interview_bookings (
    id TEXT PRIMARY KEY,
    round_id TEXT NOT NULL,
    application_id TEXT NOT NULL,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at DOUBLE PRECISION NOT NULL,
    created_at TEXT NOT NULL,
    slot_id TEXT,
    booked_at TEXT,
    booked_by TEXT,
    access_mode TEXT NOT NULL DEFAULT 'link' CHECK (access_mode IN ('link', 'email_code')),
    revision INTEGER NOT NULL DEFAULT 0,
    hold_until DOUBLE PRECISION,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (application_id, round_id)
);

CREATE TABLE assessment_question_starts (
    session_id TEXT NOT NULL,
    question_index INTEGER NOT NULL CHECK (question_index >= 0),
    started_at TEXT NOT NULL,
    started_epoch DOUBLE PRECISION NOT NULL,
    tab_switches INTEGER NOT NULL DEFAULT 0 CHECK (tab_switches BETWEEN 0 AND 1000),
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (session_id, question_index)
);

CREATE TABLE candidate_verifications (
    session_id TEXT PRIMARY KEY,
    code_digest TEXT,
    code_expires DOUBLE PRECISION,
    attempts INTEGER NOT NULL DEFAULT 0,
    send_times TEXT NOT NULL DEFAULT '[]',
    verified_at TEXT,
    browser_digest TEXT,
    browser_expires DOUBLE PRECISION,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE verification_templates (
    opening_id TEXT PRIMARY KEY,
    approved_by TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    justification TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE identity_captures (
    id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK (kind IN ('id_document', 'selfie', 'answer_still')),
    question_index INTEGER,
    mime_type TEXT NOT NULL,
    image BYTEA,
    digest TEXT NOT NULL,
    captured_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    blob_key TEXT,
    CONSTRAINT identity_captures_blob_present CHECK (image IS NOT NULL OR blob_key IS NOT NULL)
);

CREATE TABLE identity_reviews (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    application_id TEXT NOT NULL,
    session_id TEXT,
    round_id TEXT,
    outcome TEXT NOT NULL CHECK (outcome IN ('consistent', 'flag', 'confirmed_at_interview')),
    reason TEXT NOT NULL,
    reviewer_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE candidate_link_codes (
    purpose TEXT NOT NULL CHECK (purpose IN ('round', 'booking', 'status')),
    session_id TEXT NOT NULL,
    application_id TEXT NOT NULL,
    link_digest TEXT NOT NULL,
    code_digest TEXT,
    code_expires DOUBLE PRECISION,
    attempts INTEGER NOT NULL DEFAULT 0,
    send_times TEXT NOT NULL DEFAULT '[]',
    browser_digest TEXT,
    browser_expires DOUBLE PRECISION,
    verified_at TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (purpose, session_id)
);

CREATE TABLE assessment_upload_attempts (
    session_id TEXT NOT NULL,
    question_index INTEGER NOT NULL,
    attempt_id TEXT NOT NULL,
    digest TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (session_id, question_index, attempt_id)
);

CREATE TABLE capture_attempts (
    capture_id TEXT PRIMARY KEY,
    attempt_id TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE assessment_recovery (
    session_id TEXT NOT NULL,
    question_index INTEGER NOT NULL,
    deadline_extension INTEGER NOT NULL DEFAULT 0 CHECK (deadline_extension >= 0),
    extra_attempts INTEGER NOT NULL DEFAULT 0 CHECK (extra_attempts >= 0),
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (session_id, question_index)
);

CREATE TABLE assessment_text_answers (
    session_id TEXT NOT NULL,
    question_index INTEGER NOT NULL,
    response TEXT NOT NULL,
    saved_at TEXT NOT NULL,
    reviewed_score INTEGER CHECK (reviewed_score BETWEEN 0 AND 100),
    reviewer_id TEXT,
    review_reason TEXT,
    reviewed_at TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (session_id, question_index)
);

CREATE TABLE openings (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    state TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'active', 'paused', 'terminated', 'closed')),
    version INTEGER NOT NULL DEFAULT 1,
    active_criteria_id TEXT,
    final_round_title TEXT,
    final_round_interviewer TEXT,
    active_plan_id TEXT,
    candidate_access_mode TEXT NOT NULL DEFAULT 'link' CHECK (candidate_access_mode IN ('link', 'email_code')),
    support_email TEXT,
    created_at TEXT,
    closed_at TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE interview_assignments (
    round_id TEXT NOT NULL,
    staff_id TEXT NOT NULL,
    email TEXT NOT NULL,
    buffer_minutes INTEGER NOT NULL DEFAULT 0 CHECK (buffer_minutes BETWEEN 0 AND 120),
    assigned_by TEXT NOT NULL,
    assigned_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (round_id, staff_id)
);

CREATE TABLE interviewer_blocks (
    id TEXT PRIMARY KEY,
    staff_id TEXT NOT NULL,
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL,
    created_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE slot_confirmations (
    slot_id TEXT NOT NULL,
    staff_id TEXT NOT NULL,
    confirmed_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (slot_id, staff_id)
);

CREATE TABLE slot_external_checks (
    slot_id TEXT PRIMARY KEY,
    checked_by TEXT NOT NULL,
    checked_at TEXT NOT NULL,
    reason TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE booking_confirmations (
    booking_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    staff_id TEXT NOT NULL,
    confirmed_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    PRIMARY KEY (booking_id, revision, staff_id)
);

CREATE TABLE interview_feedback (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    round_id TEXT NOT NULL,
    staff_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    notes TEXT NOT NULL,
    scorecard TEXT NOT NULL,
    submitted_at TEXT NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    UNIQUE (application_id, round_id, staff_id, revision)
);

CREATE TABLE final_hiring_decisions (
    id TEXT PRIMARY KEY,
    opening_id TEXT NOT NULL,
    application_id TEXT NOT NULL,
    plan_id TEXT NOT NULL,
    criteria_id TEXT,
    snapshot TEXT NOT NULL,
    evidence TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('hire', 'reject', 'hold', 'additional_interview', 'reassessment', 'withdraw')),
    reason TEXT NOT NULL,
    review_at TEXT,
    decided_by TEXT,
    decided_at TEXT NOT NULL,
    prior_id TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE candidate_followups (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    decision_id TEXT NOT NULL UNIQUE,
    instructions TEXT NOT NULL,
    due_at TEXT NOT NULL,
    response TEXT,
    submitted_at TEXT,
    reviewed_by TEXT,
    reviewed_at TEXT,
    score INTEGER CHECK (score BETWEEN 0 AND 100),
    review_reason TEXT,
    cancelled_at TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE candidate_status_links (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL UNIQUE,
    token_digest TEXT NOT NULL UNIQUE,
    expires_at DOUBLE PRECISION NOT NULL,
    created_at TEXT NOT NULL,
    access_mode TEXT NOT NULL DEFAULT 'email_code' CHECK (access_mode = 'email_code'),
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);

CREATE TABLE email_messages (
    id TEXT PRIMARY KEY,
    application_id TEXT NOT NULL,
    decision_id TEXT,
    reply_id TEXT UNIQUE,
    template TEXT NOT NULL,
    thread_token TEXT NOT NULL UNIQUE,
    created_by TEXT NOT NULL,
    created_at TEXT NOT NULL,
    invite_kind TEXT CHECK (invite_kind IS NULL OR invite_kind IN ('voice', 'round', 'booking')),
    invite_round_id TEXT,
    invite_session_id TEXT,
    invite_link_digest TEXT,
    notice_key TEXT UNIQUE,
    notice_kind TEXT,
    notice_ref TEXT,
    notice_recipient TEXT,
    notice_context TEXT,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY,
    CHECK ((notice_key IS NOT NULL AND notice_kind IS NOT NULL AND notice_recipient IS NOT NULL) OR decision_id IS NOT NULL)
);

-- Foreign keys are added last because the schema has cycles (openings <-> criteria_versions <-> hiring_plans).
-- DEFERRABLE lets candidate erasure defer them to commit, as PRAGMA defer_foreign_keys did in SQLite.
ALTER TABLE staff_sessions ADD CONSTRAINT staff_sessions_staff_id_fkey FOREIGN KEY (staff_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE opening_staff ADD CONSTRAINT opening_staff_staff_id_fkey FOREIGN KEY (staff_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE opening_staff ADD CONSTRAINT opening_staff_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE criteria_versions ADD CONSTRAINT criteria_versions_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE criteria_versions ADD CONSTRAINT criteria_versions_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE applications ADD CONSTRAINT applications_linked_application_id_fkey FOREIGN KEY (linked_application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE applications ADD CONSTRAINT applications_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE documents ADD CONSTRAINT documents_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE decisions ADD CONSTRAINT decisions_screening_result_id_fkey FOREIGN KEY (screening_result_id) REFERENCES screening_results (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE decisions ADD CONSTRAINT decisions_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE decisions ADD CONSTRAINT decisions_criteria_id_fkey FOREIGN KEY (criteria_id) REFERENCES criteria_versions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE decisions ADD CONSTRAINT decisions_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE communications ADD CONSTRAINT communications_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE communications ADD CONSTRAINT communications_decision_id_fkey FOREIGN KEY (decision_id) REFERENCES decisions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE tasks ADD CONSTRAINT tasks_communication_id_fkey FOREIGN KEY (communication_id) REFERENCES communications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE tasks ADD CONSTRAINT tasks_criteria_id_fkey FOREIGN KEY (criteria_id) REFERENCES criteria_versions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE tasks ADD CONSTRAINT tasks_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE tasks ADD CONSTRAINT tasks_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE audit_events ADD CONSTRAINT audit_events_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE audit_events ADD CONSTRAINT audit_events_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_batches ADD CONSTRAINT resume_batches_created_by_fkey FOREIGN KEY (created_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_batches ADD CONSTRAINT resume_batches_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_batch_files ADD CONSTRAINT resume_batch_files_task_id_fkey FOREIGN KEY (task_id) REFERENCES tasks (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_batch_files ADD CONSTRAINT resume_batch_files_document_id_fkey FOREIGN KEY (document_id) REFERENCES documents (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_batch_files ADD CONSTRAINT resume_batch_files_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_batch_files ADD CONSTRAINT resume_batch_files_batch_id_fkey FOREIGN KEY (batch_id) REFERENCES resume_batches (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_profile_versions ADD CONSTRAINT resume_profile_versions_document_id_fkey FOREIGN KEY (document_id) REFERENCES documents (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_profile_versions ADD CONSTRAINT resume_profile_versions_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_duplicates ADD CONSTRAINT resume_duplicates_resolved_by_fkey FOREIGN KEY (resolved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_duplicates ADD CONSTRAINT resume_duplicates_match_application_id_fkey FOREIGN KEY (match_application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE resume_duplicates ADD CONSTRAINT resume_duplicates_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE screening_results ADD CONSTRAINT screening_results_application_id_profile_revision_fkey FOREIGN KEY (application_id, profile_revision) REFERENCES resume_profile_versions (application_id, revision) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE screening_results ADD CONSTRAINT screening_results_criteria_id_fkey FOREIGN KEY (criteria_id) REFERENCES criteria_versions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE screening_results ADD CONSTRAINT screening_results_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE screening_results ADD CONSTRAINT screening_results_task_id_fkey FOREIGN KEY (task_id) REFERENCES tasks (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_replies ADD CONSTRAINT email_replies_handled_by_fkey FOREIGN KEY (handled_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_replies ADD CONSTRAINT email_replies_thread_message_id_fkey FOREIGN KEY (thread_message_id) REFERENCES email_messages (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_replies ADD CONSTRAINT email_replies_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_versions ADD CONSTRAINT email_versions_created_by_fkey FOREIGN KEY (created_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_versions ADD CONSTRAINT email_versions_message_id_fkey FOREIGN KEY (message_id) REFERENCES email_messages (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_sends ADD CONSTRAINT email_sends_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_sends ADD CONSTRAINT email_sends_task_id_fkey FOREIGN KEY (task_id) REFERENCES tasks (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_sends ADD CONSTRAINT email_sends_version_id_fkey FOREIGN KEY (version_id) REFERENCES email_versions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE model_calls ADD CONSTRAINT model_calls_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_versions ADD CONSTRAINT assessment_versions_round_id_fkey FOREIGN KEY (round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_versions ADD CONSTRAINT assessment_versions_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_versions ADD CONSTRAINT assessment_versions_created_by_fkey FOREIGN KEY (created_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_versions ADD CONSTRAINT assessment_versions_criteria_id_fkey FOREIGN KEY (criteria_id) REFERENCES criteria_versions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_versions ADD CONSTRAINT assessment_versions_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_sessions ADD CONSTRAINT assessment_sessions_accommodation_by_fkey FOREIGN KEY (accommodation_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_sessions ADD CONSTRAINT assessment_sessions_decision_id_fkey FOREIGN KEY (decision_id) REFERENCES decisions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_sessions ADD CONSTRAINT assessment_sessions_assessment_id_fkey FOREIGN KEY (assessment_id) REFERENCES assessment_versions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_sessions ADD CONSTRAINT assessment_sessions_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_sessions ADD CONSTRAINT assessment_sessions_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_analysis ADD CONSTRAINT assessment_analysis_session_id_question_index_fkey FOREIGN KEY (session_id, question_index) REFERENCES assessment_answers (session_id, question_index) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_answer_reviews ADD CONSTRAINT assessment_answer_reviews_session_id_question_index_fkey FOREIGN KEY (session_id, question_index) REFERENCES assessment_analysis (session_id, question_index) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_answer_reviews ADD CONSTRAINT assessment_answer_reviews_reviewer_id_fkey FOREIGN KEY (reviewer_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_finalist_approvals ADD CONSTRAINT assessment_finalist_approvals_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_finalist_approvals ADD CONSTRAINT assessment_finalist_approvals_assessment_id_fkey FOREIGN KEY (assessment_id) REFERENCES assessment_versions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_finalist_approvals ADD CONSTRAINT assessment_finalist_approvals_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_answers ADD CONSTRAINT assessment_answers_session_id_fkey FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_finalists ADD CONSTRAINT assessment_finalists_session_id_fkey FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_finalists ADD CONSTRAINT assessment_finalists_approval_id_fkey FOREIGN KEY (approval_id) REFERENCES assessment_finalist_approvals (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE hiring_plans ADD CONSTRAINT hiring_plans_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE hiring_plans ADD CONSTRAINT hiring_plans_created_by_fkey FOREIGN KEY (created_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE hiring_plans ADD CONSTRAINT hiring_plans_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_decisions ADD CONSTRAINT round_decisions_decided_by_fkey FOREIGN KEY (decided_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_decisions ADD CONSTRAINT round_decisions_round_id_fkey FOREIGN KEY (round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_decisions ADD CONSTRAINT round_decisions_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE hiring_rounds ADD CONSTRAINT hiring_rounds_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES hiring_plans (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_content ADD CONSTRAINT round_content_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_content ADD CONSTRAINT round_content_created_by_fkey FOREIGN KEY (created_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_content ADD CONSTRAINT round_content_round_id_fkey FOREIGN KEY (round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_sessions ADD CONSTRAINT round_sessions_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_sessions ADD CONSTRAINT round_sessions_content_id_fkey FOREIGN KEY (content_id) REFERENCES round_content (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_sessions ADD CONSTRAINT round_sessions_round_id_fkey FOREIGN KEY (round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_reviews ADD CONSTRAINT round_reviews_reviewer_id_fkey FOREIGN KEY (reviewer_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE round_reviews ADD CONSTRAINT round_reviews_session_id_fkey FOREIGN KEY (session_id) REFERENCES round_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_slots ADD CONSTRAINT interview_slots_cancelled_by_fkey FOREIGN KEY (cancelled_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_slots ADD CONSTRAINT interview_slots_created_by_fkey FOREIGN KEY (created_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_slots ADD CONSTRAINT interview_slots_round_id_fkey FOREIGN KEY (round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_bookings ADD CONSTRAINT interview_bookings_slot_id_fkey FOREIGN KEY (slot_id) REFERENCES interview_slots (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_bookings ADD CONSTRAINT interview_bookings_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_bookings ADD CONSTRAINT interview_bookings_round_id_fkey FOREIGN KEY (round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_question_starts ADD CONSTRAINT assessment_question_starts_session_id_fkey FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE candidate_verifications ADD CONSTRAINT candidate_verifications_session_id_fkey FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE verification_templates ADD CONSTRAINT verification_templates_approved_by_fkey FOREIGN KEY (approved_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE verification_templates ADD CONSTRAINT verification_templates_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE identity_captures ADD CONSTRAINT identity_captures_session_id_fkey FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE identity_reviews ADD CONSTRAINT identity_reviews_reviewer_id_fkey FOREIGN KEY (reviewer_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE identity_reviews ADD CONSTRAINT identity_reviews_round_id_fkey FOREIGN KEY (round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE identity_reviews ADD CONSTRAINT identity_reviews_session_id_fkey FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE identity_reviews ADD CONSTRAINT identity_reviews_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE identity_reviews ADD CONSTRAINT identity_reviews_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE candidate_link_codes ADD CONSTRAINT candidate_link_codes_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_upload_attempts ADD CONSTRAINT assessment_upload_attempts_session_id_fkey FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE capture_attempts ADD CONSTRAINT capture_attempts_capture_id_fkey FOREIGN KEY (capture_id) REFERENCES identity_captures (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_recovery ADD CONSTRAINT assessment_recovery_session_id_fkey FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_text_answers ADD CONSTRAINT assessment_text_answers_reviewer_id_fkey FOREIGN KEY (reviewer_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE assessment_text_answers ADD CONSTRAINT assessment_text_answers_session_id_fkey FOREIGN KEY (session_id) REFERENCES assessment_sessions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE openings ADD CONSTRAINT openings_active_plan_id_fkey FOREIGN KEY (active_plan_id) REFERENCES hiring_plans (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE openings ADD CONSTRAINT openings_active_criteria_id_fkey FOREIGN KEY (active_criteria_id) REFERENCES criteria_versions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_assignments ADD CONSTRAINT interview_assignments_assigned_by_fkey FOREIGN KEY (assigned_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_assignments ADD CONSTRAINT interview_assignments_staff_id_fkey FOREIGN KEY (staff_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_assignments ADD CONSTRAINT interview_assignments_round_id_fkey FOREIGN KEY (round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interviewer_blocks ADD CONSTRAINT interviewer_blocks_staff_id_fkey FOREIGN KEY (staff_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE slot_confirmations ADD CONSTRAINT slot_confirmations_staff_id_fkey FOREIGN KEY (staff_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE slot_confirmations ADD CONSTRAINT slot_confirmations_slot_id_fkey FOREIGN KEY (slot_id) REFERENCES interview_slots (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE slot_external_checks ADD CONSTRAINT slot_external_checks_checked_by_fkey FOREIGN KEY (checked_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE slot_external_checks ADD CONSTRAINT slot_external_checks_slot_id_fkey FOREIGN KEY (slot_id) REFERENCES interview_slots (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE booking_confirmations ADD CONSTRAINT booking_confirmations_staff_id_fkey FOREIGN KEY (staff_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE booking_confirmations ADD CONSTRAINT booking_confirmations_booking_id_fkey FOREIGN KEY (booking_id) REFERENCES interview_bookings (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_feedback ADD CONSTRAINT interview_feedback_staff_id_fkey FOREIGN KEY (staff_id) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_feedback ADD CONSTRAINT interview_feedback_round_id_fkey FOREIGN KEY (round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE interview_feedback ADD CONSTRAINT interview_feedback_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE final_hiring_decisions ADD CONSTRAINT final_hiring_decisions_prior_id_fkey FOREIGN KEY (prior_id) REFERENCES final_hiring_decisions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE final_hiring_decisions ADD CONSTRAINT final_hiring_decisions_decided_by_fkey FOREIGN KEY (decided_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE final_hiring_decisions ADD CONSTRAINT final_hiring_decisions_criteria_id_fkey FOREIGN KEY (criteria_id) REFERENCES criteria_versions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE final_hiring_decisions ADD CONSTRAINT final_hiring_decisions_plan_id_fkey FOREIGN KEY (plan_id) REFERENCES hiring_plans (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE final_hiring_decisions ADD CONSTRAINT final_hiring_decisions_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE final_hiring_decisions ADD CONSTRAINT final_hiring_decisions_opening_id_fkey FOREIGN KEY (opening_id) REFERENCES openings (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE candidate_followups ADD CONSTRAINT candidate_followups_reviewed_by_fkey FOREIGN KEY (reviewed_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE candidate_followups ADD CONSTRAINT candidate_followups_decision_id_fkey FOREIGN KEY (decision_id) REFERENCES final_hiring_decisions (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE candidate_followups ADD CONSTRAINT candidate_followups_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE candidate_status_links ADD CONSTRAINT candidate_status_links_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_messages ADD CONSTRAINT email_messages_invite_round_id_fkey FOREIGN KEY (invite_round_id) REFERENCES hiring_rounds (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_messages ADD CONSTRAINT email_messages_created_by_fkey FOREIGN KEY (created_by) REFERENCES staff (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_messages ADD CONSTRAINT email_messages_reply_id_fkey FOREIGN KEY (reply_id) REFERENCES email_replies (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_messages ADD CONSTRAINT email_messages_decision_id_fkey FOREIGN KEY (decision_id) REFERENCES decisions (id) DEFERRABLE INITIALLY IMMEDIATE;
ALTER TABLE email_messages ADD CONSTRAINT email_messages_application_id_fkey FOREIGN KEY (application_id) REFERENCES applications (id) DEFERRABLE INITIALLY IMMEDIATE;

CREATE INDEX applications_opening ON applications(opening_id, stage);
CREATE INDEX tasks_queue ON tasks(status, ready_at, opening_id);
CREATE INDEX tasks_application ON tasks(application_id, updated_at);
CREATE INDEX audit_opening ON audit_events(opening_id, id);
CREATE INDEX criteria_generation_queue ON criteria_versions(generation_state, opening_id);
CREATE INDEX document_digest ON documents(digest);
CREATE INDEX resume_batches_opening ON resume_batches(opening_id, created_at);
CREATE INDEX resume_duplicate_application ON resume_duplicates(application_id, resolution);
CREATE INDEX screening_results_application ON screening_results(application_id, created_at);
CREATE UNIQUE INDEX decisions_one_per_screening ON decisions(screening_result_id) WHERE screening_result_id IS NOT NULL;
CREATE INDEX email_replies_application ON email_replies(application_id, received_at);
CREATE INDEX email_replies_unmatched ON email_replies(sender) WHERE application_id IS NULL;
CREATE INDEX email_provider_events_reference ON email_provider_events(provider_reference, occurred_at);
CREATE INDEX model_calls_opening ON model_calls(opening_id, recorded_at);
CREATE INDEX round_decisions_application ON round_decisions(application_id, round_id);
CREATE INDEX interview_slots_round ON interview_slots(round_id, starts_at);
CREATE UNIQUE INDEX one_booking_per_slot ON interview_bookings(slot_id) WHERE slot_id IS NOT NULL;
CREATE INDEX identity_captures_session ON identity_captures(session_id, kind);
CREATE INDEX identity_reviews_application ON identity_reviews(application_id, created_at);
CREATE INDEX interview_assignments_staff ON interview_assignments(staff_id);
CREATE INDEX final_decisions_application ON final_hiring_decisions(application_id);
CREATE INDEX email_messages_application ON email_messages(application_id, created_at);
CREATE UNIQUE INDEX one_email_per_decision ON email_messages(decision_id) WHERE reply_id IS NULL AND invite_kind IS NULL AND notice_key IS NULL;

-- The only row the SQLite migrations seed (006). Data migrations for existing openings are the copy tool's job.
INSERT INTO release_controls (id) VALUES (1);

-- Shared sign-in and link-failure counters, so several API instances enforce the same limits.
CREATE TABLE failure_counters (
    scope TEXT NOT NULL,
    subject TEXT NOT NULL,
    failed_at DOUBLE PRECISION NOT NULL,
    rowid BIGINT GENERATED ALWAYS AS IDENTITY
);
CREATE INDEX failure_counters_lookup ON failure_counters(scope, subject, failed_at);

-- Immutability and append-only rules (the SQLite triggers, same messages).
CREATE FUNCTION ims_reject() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION '%', TG_ARGV[0] USING ERRCODE = 'integrity_constraint_violation';
END;
$$;

CREATE TRIGGER approved_criteria_immutable BEFORE UPDATE ON criteria_versions
    FOR EACH ROW WHEN (OLD.approved_at IS NOT NULL) EXECUTE FUNCTION ims_reject('Approved criteria versions are immutable');
CREATE TRIGGER approved_message_immutable BEFORE UPDATE OF decision_id, recipient, subject, body, approved_by, approved_at ON communications
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Approved messages are immutable');
CREATE TRIGGER audit_events_no_delete BEFORE DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Audit history is append-only');
CREATE TRIGGER resume_profile_versions_no_update BEFORE UPDATE ON resume_profile_versions
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Resume profile revisions are immutable');
CREATE TRIGGER screening_results_no_update BEFORE UPDATE ON screening_results
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Screening recommendations are immutable');
CREATE TRIGGER screening_decisions_no_update BEFORE UPDATE ON decisions
    FOR EACH ROW WHEN (OLD.screening_result_id IS NOT NULL) EXECUTE FUNCTION ims_reject('Recruiter screening decisions are immutable');
CREATE TRIGGER email_versions_immutable BEFORE UPDATE ON email_versions
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Email versions are immutable');
CREATE TRIGGER release_control_events_no_update BEFORE UPDATE ON release_control_events
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Release control history is append-only');
CREATE TRIGGER release_control_events_no_delete BEFORE DELETE ON release_control_events
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Release control history is append-only');
-- The one permitted audit edit is the redaction candidate erasure performs (see ims_redact_audit_event below).
CREATE TRIGGER audit_events_no_update BEFORE UPDATE ON audit_events
    FOR EACH ROW WHEN (NOT (
        NEW.id = OLD.id AND NEW.opening_id = OLD.opening_id AND NEW.actor = OLD.actor
        AND NEW.action = OLD.action AND NEW.occurred_at = OLD.occurred_at
        AND NEW.application_id IS NULL
        AND NEW.justification = 'Candidate content erased under approved policy'
        AND NEW.previous_value = 'null' AND NEW.updated_value = '{"redacted": true}'
    )) EXECUTE FUNCTION ims_reject('Audit history is append-only except for approved candidate-content redaction');
CREATE TRIGGER hiring_plans_no_edit_approved BEFORE UPDATE ON hiring_plans
    FOR EACH ROW WHEN (OLD.approved_at IS NOT NULL) EXECUTE FUNCTION ims_reject('Approved hiring plans are immutable');
CREATE TRIGGER round_decisions_append_only_update BEFORE UPDATE ON round_decisions
    FOR EACH ROW EXECUTE FUNCTION ims_reject('Round decisions are append-only');
CREATE TRIGGER assessment_versions_no_edit_approved BEFORE UPDATE ON assessment_versions
    FOR EACH ROW WHEN (OLD.approved_at IS NOT NULL) EXECUTE FUNCTION ims_reject('Approved assessment versions are immutable');
CREATE TRIGGER round_content_no_edit_published BEFORE UPDATE ON round_content
    FOR EACH ROW WHEN (OLD.approved_at IS NOT NULL) EXECUTE FUNCTION ims_reject('Published round content is immutable');

-- These two look at the parent plan, which a trigger WHEN clause cannot do in PostgreSQL.
CREATE FUNCTION hiring_rounds_structure_locked() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT approved_at FROM hiring_plans WHERE id = OLD.plan_id) IS NOT NULL
       AND (NEW.plan_id IS DISTINCT FROM OLD.plan_id OR NEW.position IS DISTINCT FROM OLD.position
            OR NEW.kind IS DISTINCT FROM OLD.kind OR NEW.decided_by IS DISTINCT FROM OLD.decided_by) THEN
        RAISE EXCEPTION 'The rounds of an approved hiring plan cannot be reordered or changed in type'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER hiring_rounds_structure_locked BEFORE UPDATE ON hiring_rounds
    FOR EACH ROW EXECUTE FUNCTION hiring_rounds_structure_locked();

CREATE FUNCTION hiring_rounds_no_delete_approved() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (SELECT approved_at FROM hiring_plans WHERE id = OLD.plan_id) IS NOT NULL THEN
        RAISE EXCEPTION 'The rounds of an approved hiring plan cannot be removed'
            USING ERRCODE = 'integrity_constraint_violation';
    END IF;
    RETURN OLD;
END;
$$;
CREATE TRIGGER hiring_rounds_no_delete_approved BEFORE DELETE ON hiring_rounds
    FOR EACH ROW EXECUTE FUNCTION hiring_rounds_no_delete_approved();

-- Candidate erasure redacts audit rows through this function, so the application role needs no UPDATE privilege on
-- audit_events (see PostgresDatabase.grant_application_role). It can only apply the one approved redaction.
CREATE FUNCTION ims_redact_audit_event(event_id BIGINT) RETURNS void LANGUAGE sql SECURITY DEFINER SET search_path FROM CURRENT AS $$
    UPDATE audit_events SET application_id = NULL, justification = 'Candidate content erased under approved policy',
           previous_value = 'null', updated_value = '{"redacted": true}'
    WHERE id = event_id
$$;
REVOKE ALL ON FUNCTION ims_redact_audit_event(BIGINT) FROM PUBLIC;
