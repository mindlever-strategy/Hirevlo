# Design Document

## Overview

This feature adds two connected capabilities to the existing screening and voice-round flow. Both come from each job's own criteria, so neither contains terms for a particular domain.

1. **Evidence guide.** The job setup agent drafts, for each mandatory qualification and competency, a list of equivalent wordings and one clarification prompt. The hiring manager edits and approves the guide with the job profile. Screening uses the equivalent wordings as a reference.
2. **Clarification questions.** After a recruiter records a shortlist decision, a rules-only planner finds the criteria that screening left unknown. It proposes up to three of the manager-approved prompts for the recruiter to confirm. Approved questions are added after the core questions in the candidate's voice round. A candidate with no unknowns gets no proposal and an unchanged round.

### Key decisions

| Decision | Choice | Reason |
|---|---|---|
| Where the guide lives | A new optional `evidence_guide` list inside the job profile JSON (`criteria_versions.content`) | The profile is already versioned, immutable once approved and copied on revision (Requirements 2.2 to 2.4). No migration is needed for the guide. |
| How a guide entry is bound to a criterion | By `criterion_id` (`mandatory-1`, `competency-2`) plus the criterion label | `screening_criteria()` already builds those ids by position. The label check stops a reordered list from attaching a guide to the wrong criterion. |
| Who writes clarification wording | The job setup agent drafts it once per criterion. The hiring manager approves it. Nobody rewrites it per candidate. | Every candidate with the same unknown gets the same question (Requirements 5.4, 9.3). |
| What picks the questions for a candidate | A pure function of the unknowns and the approved guide. It uses no model. | Deterministic, explainable and testable. It cannot see personal characteristics (Requirement 9). |
| How the guide helps screening | Equivalent wordings are passed to the evaluator as a reference. Findings still need cited evidence and the score is still computed by rules. | Keeps "agents prepare, rules score, people decide". Requirements 3.2 and 3.4. |
| How follow-up answers are stored | Same session, same upload and transcription pipeline, question indexes after the core questions. A frozen copy of the set is stored on the session. | Reuses the tested recording path and keeps the set unchangeable after the session exists (Requirement 7.7). |
| How follow-up answers affect scoring | They do not. They are evaluated into a separate findings table, and the comparison counts core indexes only. | Candidates stay comparable (Requirement 8). |
| New agent switch | `clarification`, in `INTERVIEW_AGENTS`, no model | Follows the existing `off`, `shadow`, `propose` model (Requirement 10). |
| Preferred qualifications | Never asked about | They never block a candidate (Requirement 4.4). |
| Property-based testing library | Hypothesis for the pure functions. It is not in the lock files yet, so it is added to `requirements-dev.in` and the lock regenerated with `staging/Update-Locks.ps1`. | The project uses pytest. Hypothesis is the standard Python choice. |

## Architecture

```mermaid
flowchart TD
    subgraph Setup["Job setup (hiring manager)"]
        A[Hiring notes] --> B[job_setup agent drafts profile and evidence guide]
        B --> C[Approvals inbox: job.criteria]
        C -->|manager edits and approves| D[(criteria_versions: profile with evidence_guide)]
    end
    subgraph Screen["Screening (recruiter)"]
        D --> E[screening_criteria adds equivalents]
        R[Verified resume] --> F[Screening evaluator]
        E --> F
        F --> G[scored_result: cited evidence, matched wording, rules score]
        G --> H[(screening_results)]
        H -->|recruiter records shortlist| I[Decision]
    end
    subgraph Clarify["Clarification (recruiter)"]
        I --> J[plan_clarifications: unknowns then select]
        D --> J
        J -->|none| K[No proposal, unchanged round]
        J -->|1 to 3| L[Approvals inbox: voice.clarifications]
        L -->|recruiter approves or removes| M[(agent_proposals final_payload)]
        L -->|discard| K
    end
    subgraph Round["Voice round"]
        M --> N[issue_voice_link copies set to session]
        K --> N
        N --> O[Candidate: core then follow-up questions]
        O --> P[Existing upload and transcription]
        P -->|core index| Q[Core evaluation and Core_Score]
        P -->|follow-up index| S[(clarification_findings)]
        S --> T[Reviewer sees separate section]
    end
```

The new code follows the project's boundary: agents write proposals, a person approves, and the approval calls the guarded app function.

## Components and Interfaces

### 1. Profile schema (`profile_schema.py`)

```python
class GuideEntry(ProfilePart):
    criterion_id: Line                                   # "mandatory-1" or "competency-2"
    label: Line                                          # the criterion text when the entry was written
    equivalents: list[Line] = Field(default_factory=list, max_length=12)
    prompt: Line = ""                                    # one factual question, or empty

class JobProfile(ProfilePart):
    ...
    evidence_guide: list[GuideEntry] = Field(default_factory=list, max_length=60)
```

- `guide_issues(profile) -> list[str]` is added to `approval_issues`. It checks only entries that exist: the id must name a mandatory or competency criterion, the label must equal that criterion's current text, there is at most one entry per criterion, and a non-empty prompt passes `prompt_problems`.
- `prompt_problems(prompt) -> list[str]` requires exactly one question (one `?`, at most 300 characters, not a statement) and rejects the protected terms already defined as `PROTECTED` in `agents/job_setup.py`.
- An entry may be empty (no wordings, no prompt). Approval does not require full coverage, so a failed draft never blocks the manager (Requirement 1.5). An empty entry is ignored downstream.
- Profiles approved before this feature have no `evidence_guide`. They screen and run exactly as before (Requirement 2.6).

### 2. Job setup agent (`agents/job_setup.py`)

- `JobSetup` gains `evidence_guide: list[GuideEntry]`. The system prompt asks for equivalent wordings that would show each criterion in this role's own field, and one factual clarification prompt per mandatory or competency criterion. It repeats the existing rule never to ask about personal characteristics.
- `setup_problems` stays strict for the existing fields. Guide entries are filtered, not repaired: an entry that fails `guide_issues` is dropped and listed as an assumption ("Evidence guide for X left empty"), so one bad entry never discards the whole draft (Requirement 1.5).
- `completed_profile` copies the filtered guide into the proposed profile. Because the existing `job.criteria` action applies the profile through `job_intake.edit`, the manager's edits to wordings and prompts work in the same editor as the other fields (Requirement 2.1).
- Revision: the existing "Start a revision" copy already duplicates the full profile JSON, so the guide comes along (Requirement 2.4). Because `screening_criteria` output changes when the guide changes, the existing criteria-version comparison flags pending recommendations for re-screening (Requirement 2.5).

### 3. Screening (`screening_rules.py`, `screening_model.py`, `agents/screening_graph.py`)

- `Criterion` gains `equivalents: list[str] = []`. `screening_criteria(profile)` fills it from the guide when both id and label match.
- `Finding` gains `matched: str | None = None`, the wording that was matched (the label or one equivalent).
- `scored_result` keeps every existing check and adds one: if `matched` is set it must equal, ignoring case, the criterion label or one of its equivalents; otherwise it raises `ScreeningFailure`, which the existing flow holds for retry. A met or partially met finding still needs valid evidence ids, so the citation requirement does not change (Requirement 3.2).
- Model evaluators (single call and agent) receive `equivalents` with each criterion and are told to set `matched` when they relied on one. The `get_criteria` tool of the screening agent returns them too.
- The local rules evaluator treats each equivalent phrase as an additional anchor: an excerpt is relevant if all tokens of any one phrase appear in it. Silence still produces `insufficient_evidence`, and `explicit_gap` still decides gaps, so the guide cannot create a gap (Requirement 3.6).
- Scores, coverage and recommendations are unchanged (`measure`, `review_needs`). The stored result gains the optional `matched` field. No version bump is needed because the field is optional.
- The candidate page in the staff UI shows `matched` next to the cited excerpt (Requirement 3.5).

### 4. Clarification selection (`clarifications.py`, new, pure functions)

```python
MAX_FOLLOW_UPS = 3

@dataclass(frozen=True)
class Unknown:
    criterion_id: str
    kind: str                  # "mandatory" or "competency"
    weight: int                # competency weight, 0 for mandatory
    label: str

@dataclass(frozen=True)
class Question:
    criterion_id: str
    label: str
    prompt: str                # copied from the guide entry, never reworded
    rubric: str                # built from the label and equivalents
    result_id: str
    guide_digest: str          # hash of the entry, for later explanation

@dataclass(frozen=True)
class Selection:
    questions: list[Question]
    not_asked: int

def unknowns(result: dict, profile: JobProfile) -> list[Unknown]: ...
def select(found: list[Unknown], profile: JobProfile, result_id: str, core_count: int) -> Selection: ...
```

`unknowns` returns the criteria whose finding outcome is `insufficient_evidence`, whose kind is `mandatory` or `competency`, and whose guide entry exists with a non-empty prompt. It excludes met, partially met and demonstrated-gap findings, preferred criteria, and criteria without a usable entry (Requirements 4.1 to 4.4).

`select` sorts by `(kind rank, -weight, criterion order)` with mandatory first. It keeps the first `min(MAX_FOLLOW_UPS, MAX_QUESTIONS - core_count)` items and reports how many were left out. The input is only unknowns and the guide, so it is independent of the order of its input and of any personal field (Requirement 9).

### 5. Planner and proposal (`agents/orchestrator.py`, `agents/actions.py`)

- `plan_clarifications(database, opening_id, shadow)` is registered in `PLANNERS` under the name `clarification`. For each application with a current shortlist decision, a published voice round for the current stage, no session for that decision and a profile with a guide, it loads the latest screening result, calls `unknowns` and `select`, and writes a proposal only when the selection is not empty. It uses no model.
- Proposal: action `voice.clarifications`, approver role `recruiter`, `dedupe_key = clarify:{application_id}:{decision_id}:{result_id}`. The payload holds the questions, `not_asked`, the decision id and the result id. The evidence list shows, for each question, the criterion, the reason ("screening found no usable evidence") and the resume excerpts the screening result cited.
- `Action("voice.clarifications", ...)`:
  - `current`: the shortlist decision is still current, the screening result id is still the latest, and no session exists.
  - `applied`: the proposal is `approved`.
  - `edit`: accepts only `{"remove": [criterion_id, ...]}`. Any other key is refused with 422, so wording cannot change (Requirement 6.6). Removing every question is refused. Use discard instead.
  - `apply`: records nothing else. The approved `final_payload` on the proposal is the record. The audit row already names the approving recruiter (Requirement 6.7).
- A new screening result makes `current` false, so the existing sweep retires the proposal and the planner prepares a new one (Requirement 6.5).

### 6. Link issue and session (`assessment.py`, `agents/orchestrator.py`)

- `issue_voice_link` raises `WorkflowError(409, ...)` while a non-shadow `voice.clarifications` proposal for the application is `pending` (Requirement 6.3). `_round_ready` in the communication planner returns false for the same case, so no invitation email is proposed early.
- When `issue_voice_link` creates a session, it looks for an `approved`, non-shadow `voice.clarifications` proposal for the same decision and copies its `final_payload` questions into a new column `assessment_sessions.clarifications` (JSON list). With no such proposal the column stays `NULL` and the session is identical to today's (Requirements 6.4, 7.6, 7.7).
- `session_questions(version, session)` returns the core questions from `planned_questions` followed by the stored follow-ups. Each item has `kind` set to `core` or `followup`. The core count is `len(planned_questions(...))`.
- `_public_session` builds its `questions` list from `session_questions`. For follow-ups it adds `kind: "followup"`. Candidate output does not include the criterion. Staff output includes the criterion and the original unknown.
- The upload, replace, recovery, deadline and written-alternative paths already use `question_index`, so follow-ups use the same identity checks, preparation time and limits (Requirements 7.3 to 7.5). Submission requires core answers only, so a skipped follow-up never blocks it (Requirement 8.6).

### 7. Evaluation of follow-up answers (`assessment_analysis.py`, `assessment_ai.py`)

- In the `evaluate` phase, an answer whose `question_index` is at or above the core count uses a follow-up evaluator. It receives the prompt, the criterion label, the equivalents and the transcript, and returns `{outcome: shown | partly_shown | not_shown | unclear, quote, rationale}`. `quote` must be a substring of the transcript, otherwise the result is stored as `unclear` with no quote (Requirement 8.3).
- The result is written to a new table `clarification_findings` and not to the score columns. The analysis row completes with `score` left `NULL`.
- If transcription or evaluation fails, the existing retry and failure states apply to that row only. The reviewer sees the answer without a finding, and the core flow is unaffected (Requirement 8.7).
- `_comparison` counts only core indexes when it builds `scores`, `missed`, `ready`, the average and the finalists snapshot. It returns a separate `follow_ups` list for each candidate. A missing follow-up answer is recorded as `unanswered` and has no effect on `score` (Requirements 8.1, 8.2, 8.6).
- No code path changes a decision, stage or shortlist because of a follow-up finding (Requirement 8.5).

### 8. Staff and candidate screens (`frontend/`)

- Job profile editor: an **Evidence guide** section lists each mandatory and competency criterion with an editable list of wordings and an editable prompt, with validation messages from `guide_issues`.
- Candidate screening view: shows the matched wording beside each cited excerpt.
- Approvals inbox: the existing generic evidence list shows the questions, the criterion and the cited excerpts. A small renderer is added only if the generic list cannot show the not-asked count.
- Assessment review: a separate "Follow-up answers" section per candidate, labelled with the criterion and the earlier unknown.
- Candidate portal (`candidate.js`): renders items with `kind: "followup"` under a heading that says they are follow-up questions about the application and that the candidate may skip them. The consent step gains one sentence about follow-up questions (Requirement 11.1).

### 9. Agent switch and operations (`agents/mode.py`, `docs/agents.md`)

- `clarification` is added to the agent names. It uses no model, so it can go straight to `propose` after review, like `scheduling`.
- Pause, opening pause and shadow already apply to every planner through `run_pass` (Requirements 10.3, 10.4). The evidence guide draft is part of `job_setup`, so it follows that agent's switch (Requirement 10.2).
- The job setup and follow-up evaluation calls use the existing model-call recording, so usage and cost appear in the Operations panel (Requirement 10.5).

### 10. Erasure (`privacy.py`)

`erase_candidate` already removes sessions, answers and analysis rows. It is extended to delete `clarification_findings` rows for those sessions. The frozen copy lives in the session row, and the approved proposal is already removed by `erase_proposals` (Requirement 11.2).

### 11. Evaluation (`evals/`)

- `evals/guide_cases.json` and `python -m interview_mvp.evals.guide`, following the existing `evals.agents` runner: `--model`, `--runs`, `--max-usd` and the cost report (Requirement 12.5).
- At least 12 cases across at least four domains, at most one of them software engineering. Case types: different wording of a criterion, silence on a criterion, no unknowns, and a pair of resumes that differ only in personal characteristics.
- Report: share of different-wording cases recognised, share of silent cases wrongly recorded as a demonstrated gap, and whether each pair received the same follow-up set (Requirements 12.1 to 12.4).

## Data Models

### Profile JSON (no migration)

```json
{
  "evidence_guide": [
    {
      "criterion_id": "competency-2",
      "label": "Customer handling",
      "equivalents": ["till operation", "complaint resolution", "store floor service"],
      "prompt": "Which customer-facing tasks did you handle on your own in your last role, and for how long?"
    }
  ]
}
```

### Migration 023 (`023_clarifications.sql`, with its PostgreSQL twin)

```sql
ALTER TABLE assessment_sessions ADD COLUMN clarifications TEXT;   -- frozen JSON list, NULL when none

CREATE TABLE clarification_findings (
    session_id     TEXT NOT NULL REFERENCES assessment_sessions(id) ON DELETE CASCADE,
    question_index INTEGER NOT NULL,
    criterion_id   TEXT NOT NULL,
    outcome        TEXT NOT NULL CHECK (outcome IN ('shown','partly_shown','not_shown','unclear')),
    quote          TEXT,
    rationale      TEXT,
    model_id       TEXT,
    created_at     TEXT NOT NULL,
    PRIMARY KEY (session_id, question_index)
);
```

### Session follow-up record (JSON inside `assessment_sessions.clarifications`)

```json
[{"criterion_id": "competency-2", "label": "Customer handling", "prompt": "...", "rubric": "...",
  "result_id": "...", "guide_digest": "..."}]
```

`result_id` and `guide_digest` explain later why the question was asked (Requirement 9.4).

### Finding addition

`Finding.matched: str | None`, stored inside the existing `screening_results.result` JSON.

## Error Handling

| Situation | Behavior |
|---|---|
| Job setup agent returns an invalid guide entry | Entry is dropped, listed as an assumption, the rest of the draft stands (1.5) |
| Manager saves an entry whose label no longer matches its criterion | `guide_issues` blocks approval with a message naming the entry (2.1) |
| Model returns `matched` text that is not a known wording | `ScreeningFailure`, held for retry like other invalid output (3.2) |
| Resume is silent on a criterion | `insufficient_evidence`, never `demonstrated_gap` (3.6) |
| `plan_clarifications` raises or the guide is unusable | Logged through `failures.py`. No proposal is made. The recruiter can issue the link with core questions only and the screen says no set was prepared (10.1) |
| Recruiter issues the link while a proposal is pending | 409 "Clarification questions for this candidate are waiting for approval in Approvals." (6.3) |
| Screening evidence changes after a proposal | Proposal retired by `sweep` and prepared again (6.5) |
| Recruiter sends an edit with anything but `remove` | 422, payload unchanged (6.6) |
| Core plus follow-ups would exceed 10 questions | Set shortened to fit (5.6) |
| Follow-up transcription or evaluation fails | Row follows the existing retry and failure states. Reviewer sees the answer without a finding. Core score unaffected (8.7) |
| Evaluator quote is not in the transcript | Stored as `unclear` without a quote (8.3) |
| Candidate skips a follow-up | Recorded as `unanswered`, no score effect (8.6) |

Known race: if a recruiter issues a link in the short time between recording the shortlist and the next planner pass, the session is created with core questions only. The window is at most the planner interval (`FULL_PASS_SECONDS`, 60 seconds), and a change record also triggers the planner at once. This is accepted and documented. It matches Requirement 7.7, which freezes the set when the session exists.

## Testing Strategy

### Property-based tests (Hypothesis, at least 100 examples each)

Pure functions in `clarifications.py`, `profile_schema.py` and `screening_rules.py`. Each test is tagged `# Feature: evidence-guides-and-clarification-questions, Property N: ...`.

### Example and integration tests (pytest, scripted model, SQLite and PostgreSQL)

- Job setup: guide drafted, invalid entry dropped, manual edit, approval stores the guide, approved guide immutable, revision copy, re-screening flag.
- Screening: request to the model contains the equivalents, `matched` stored and shown.
- Planner and proposal: proposal made and evidence shown, no proposal when no unknowns, link refused while pending, core-only link after discard, retirement after a new result, audit names the recruiter, shadow mode hidden, paused agents make nothing.
- Session: follow-ups appear after core, written mode, resume with saved state, frozen after creation, empty set gives the same public payload as before.
- Analysis: follow-up evaluation stored apart, failure path, no change of decisions, usage rows recorded.
- Erasure: sessions with follow-ups are fully removed.
- Smoke: eval case file covers four domains, at most one software, and the required case types.

### Billed evals

`python -m interview_mvp.evals.guide` on a real model, run only with the owner's go-ahead and an estimate that includes repeats.

### UI

Manual browser check of the evidence guide editor, the matched wording display, the Approvals card, the review section and the candidate portal in light and dark themes. The camera and microphone cannot be tested in the in-app browser.

### Touchpoints to audit during implementation

These places assume every question in a session is a core question and must be checked: `_comparison` scoring and snapshot, the submission completeness check, `_public_session`, the missed-timed-question rule, and any frontend loop over `questions`. Existing tests must still pass unchanged with the feature off.

## Correctness Properties

*A property is a statement that should hold for every valid input. Each one below is checked by one Hypothesis test.*

### Property 1: Guide validation accepts exactly well-formed entries

*For any* job profile and any list of guide entries, `guide_issues` reports no problem if and only if every entry names an existing mandatory or competency criterion whose current label equals the entry label, no criterion has two entries, and every non-empty prompt passes the prompt rules.

**Validates: Requirements 1.1, 1.4**

### Property 2: Prompts that ask about a personal characteristic are rejected

*For any* prompt text that contains a protected term (age, gender, religion, health, nationality and the others in the protected list), `prompt_problems` reports a problem, and *for any* prompt that is a single factual question without protected terms and within the length limit, it reports none.

**Validates: Requirements 1.4, 9.5**

### Property 3: Revision keeps the guide

*For any* approved profile with any guide, copying it into a revision draft produces a profile whose guide equals the original.

**Validates: Requirements 2.4**

### Property 4: An empty or missing guide changes nothing in screening

*For any* profile, verified resume evidence and set of findings, `scored_result` with criteria built from a profile with no guide equals `scored_result` with criteria built from the same profile with an empty guide, and the local evaluator returns the same findings in both cases.

**Validates: Requirements 2.6**

### Property 5: A matched wording is always a known wording and needs evidence

*For any* criterion with any set of equivalents and any finding, `scored_result` accepts the finding only if `matched` is empty or equals, ignoring case, the label or one of the equivalents, and only if a non-insufficient finding cites at least one valid evidence id.

**Validates: Requirements 3.2, 3.3**

### Property 6: The guide does not change the arithmetic

*For any* criteria and findings, the score, coverage and recommendation from `scored_result` are the same whether or not the criteria carry equivalents.

**Validates: Requirements 3.4**

### Property 7: Silence is never a gap

*For any* resume whose evidence contains none of a criterion's label or equivalents, and any guide, the local evaluator returns `insufficient_evidence` for that criterion and never `demonstrated_gap`.

**Validates: Requirements 3.6**

### Property 8: Unknowns are exactly the unresolved mandatory and competency criteria that can be asked

*For any* screening result and profile, `unknowns` returns exactly the criteria that have outcome `insufficient_evidence`, are mandatory or competency, and have a guide entry with a non-empty prompt. When it returns none, `select` returns an empty selection.

**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.5**

### Property 9: Selection is ordered, capped and fits the round

*For any* list of unknowns and any core question count from 2 to 10, `select` returns at most three questions and at most `10 - core_count` questions. The returned questions are the prefix of the list sorted by kind (mandatory first), then weight (highest first), then criterion order. `not_asked` equals the number of unknowns minus the number returned.

**Validates: Requirements 4.5, 5.1, 5.2, 5.3, 5.6**

### Property 10: Questions keep the approved wording and carry their provenance

*For any* selection, each returned question's `prompt` equals the prompt of its guide entry character for character, and each carries the criterion id, the screening result id and a digest of the guide entry.

**Validates: Requirements 5.4, 5.5, 9.4**

### Property 11: Selection depends only on the unknowns and the guide

*For any* unknowns and guide, any permutation of the unknowns gives the same selection, and any change to the name, gender, age, college or other personal fields of the application gives the same selection.

**Validates: Requirements 9.1, 9.2, 9.3**

### Property 12: A recruiter can only remove questions

*For any* proposed set and any edit payload, the edit function accepts the payload if and only if its only key is `remove` with ids from the set that leave at least one question, and then returns the remaining questions in their original order with their original wording. Any other payload is refused and leaves the set unchanged.

**Validates: Requirements 6.2, 6.6**

### Property 13: A session is the core questions followed by the approved follow-ups

*For any* core question list and any stored follow-up list, `session_questions` returns the core questions in order followed by the follow-ups in order, with kinds `core` and `followup`. When the follow-up list is empty, the public session payload equals the payload produced without the feature.

**Validates: Requirements 7.1, 7.6**

### Property 14: Follow-up answers never change the core score

*For any* session with any core scores and any follow-up findings, including missing ones, the Core_Score, the finalist ranking and the finalists snapshot are identical to those computed from the core scores alone.

**Validates: Requirements 8.1, 8.2, 8.6**

### Property 15: A follow-up quote is always taken from the transcript

*For any* transcript and any evaluator output, the stored finding keeps a quote only if the quote is a substring of the transcript. Otherwise it stores outcome `unclear` and no quote.

**Validates: Requirements 8.3**
