-- Follow-up questions about unknowns in an application, asked after the core voice questions.
-- The approved set, frozen when the session is created, as a JSON list. NULL when there are none.
ALTER TABLE assessment_sessions ADD COLUMN clarifications TEXT;
-- What a follow-up answer showed. Kept apart from the core score columns, which a follow-up never fills.
CREATE TABLE clarification_findings (
    session_id TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE DEFERRABLE INITIALLY IMMEDIATE,
    question_index INTEGER NOT NULL,
    criterion_id TEXT NOT NULL,
    outcome TEXT NOT NULL CHECK (outcome IN ('shown', 'partly_shown', 'not_shown', 'unclear')),
    quote TEXT,
    rationale TEXT,
    model_id TEXT,
    created_at TEXT NOT NULL,
    PRIMARY KEY (session_id, question_index)
);
