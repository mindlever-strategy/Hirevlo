# Implementation Plan: Evidence Guides and Clarification Questions

## Overview

The work is in Python (FastAPI backend, SQLite and PostgreSQL, vanilla JavaScript frontend). It proceeds in this order: test tooling and the profile schema, guide drafting, screening use of the guide, the pure selection logic, the planner and proposal, the session and candidate round, follow-up evaluation, erasure, evals and documentation. Every step keeps the feature off by default, so existing tests must keep passing unchanged. Property tests use Hypothesis with at least 100 examples each and a tag comment such as `# Feature: evidence-guides-and-clarification-questions, Property 9: ...`.

## Tasks

- [x] 1. Check the repository state and add Hypothesis as a test dependency
  - Run `git status` and list the uncommitted files (`handoff.md` says sections 1f and 1g and `docs/Agent Improvement Plan.md` are uncommitted), so this feature's edits stay separate from that work, and make no commit
  - Add `hypothesis` to `requirements-dev.in` with a version range, then regenerate `requirements-dev.txt` with `staging/Update-Locks.ps1` and reinstall with `--require-hashes`
  - If the lock regeneration fails, write the property tests as seeded randomized pytest loops of at least 100 cases and note the change in the task
  - Run the existing test suite once to confirm nothing else changed
  - This is test tooling and has no direct requirement. It supports every property test below.

- [x] 2. Add the evidence guide to the profile schema
  - [x] 2.1 Add `GuideEntry`, `evidence_guide`, `prompt_problems` and `guide_issues`
    - Add `GuideEntry` and the optional `evidence_guide` field to `JobProfile` in `backend/interview_mvp/profile_schema.py`
    - Implement `prompt_problems` (one question, at most 300 characters, no protected terms from `PROTECTED`) and `guide_issues` (id exists and is mandatory or competency, label matches, one entry per criterion)
    - Call `guide_issues` from `approval_issues`, allowing empty entries and profiles with no guide
    - _Requirements: 1.1, 1.3, 1.4, 2.6, 9.5_

  - [x]* 2.2 Write property test for guide validation
    - **Property 1: Guide validation accepts exactly well-formed entries**
    - **Validates: Requirements 1.1, 1.4**

  - [x]* 2.3 Write property test for personal-characteristic prompts
    - **Property 2: Prompts that ask about a personal characteristic are rejected**
    - **Validates: Requirements 1.4, 9.5**

  - [x]* 2.4 Write property test for revision keeping the guide
    - **Property 3: Revision keeps the guide**
    - **Validates: Requirements 2.4**

  - [x]* 2.5 Write integration tests for approval and revision
    - Approval stores the guide with the version, an approved guide cannot be edited, a revision copies it, and approving a revised guide flags pending recommendations for re-screening
    - _Requirements: 2.2, 2.3, 2.5_

- [x] 3. Draft the guide in the job setup agent
  - [x] 3.1 Extend the job setup agent
    - Add `evidence_guide` to `JobSetup` and the system prompt in `backend/interview_mvp/agents/job_setup.py`, using each job's own text and no fixed domain terms
    - Filter entries with `guide_issues`: drop invalid ones, leave the entry empty and list a note in `assumptions`, and keep the rest of the draft
    - Copy the filtered guide into `completed_profile`
    - _Requirements: 1.1, 1.2, 1.5_

  - [x] 3.2 Add the Evidence guide section to the profile editor
    - In the staff frontend, list each mandatory and competency criterion with editable wordings and an editable prompt, and show validation messages from `guide_issues`
    - _Requirements: 2.1_

  - [x]* 3.3 Write tests for drafting failure and manager edits
    - A model double that returns one invalid entry leaves that entry empty and keeps the draft, and a manager can add, remove and edit wordings and prompts
    - _Requirements: 1.5, 2.1_

- [x] 4. Use the guide in screening
  - [x] 4.1 Add equivalents and matched wording to screening
    - Add `equivalents` to `Criterion` and fill it in `screening_criteria`, matching by id and label
    - Add `matched` to `Finding` and validate it in `scored_result` against the label and equivalents, raising `ScreeningFailure` otherwise
    - Leave `measure` and `review_needs` unchanged
    - _Requirements: 3.1, 3.2, 3.3, 3.4_

  - [x] 4.2 Pass equivalents to every evaluator
    - Local evaluator: treat each equivalent phrase as an additional anchor, keeping silence as `insufficient_evidence` and gaps decided by `explicit_gap`
    - Single-call and agent evaluators: include equivalents with each criterion, ask for `matched`, and return equivalents from the agent's criteria tool
    - _Requirements: 3.1, 3.6_

  - [x] 4.3 Show the matched wording to the recruiter
    - Display `matched` beside each cited excerpt on the candidate screening view
    - _Requirements: 3.5_

  - [x]* 4.4 Write property test for empty-guide equivalence
    - **Property 4: An empty or missing guide changes nothing in screening**
    - **Validates: Requirements 2.6**

  - [x]* 4.5 Write property test for matched wording and evidence
    - **Property 5: A matched wording is always a known wording and needs evidence**
    - **Validates: Requirements 3.2, 3.3**

  - [x]* 4.6 Write property test for unchanged arithmetic
    - **Property 6: The guide does not change the arithmetic**
    - **Validates: Requirements 3.4**

  - [x]* 4.7 Write property test for silence never being a gap
    - **Property 7: Silence is never a gap**
    - **Validates: Requirements 3.6**

  - [x]* 4.8 Write test that the model request carries the equivalents
    - Use a scripted model that captures the request and assert each criterion's equivalents are present
    - _Requirements: 3.1_

- [x] 5. Checkpoint: guide drafting and screening
  - Ensure all tests pass on SQLite, and ask the user if questions arise.

- [x] 6. Build the selection logic
  - [x] 6.1 Create `clarifications.py`
    - Implement `Unknown`, `Question`, `Selection`, `unknowns` and `select` as pure functions in `backend/interview_mvp/clarifications.py`
    - Order by mandatory first, then weight, then criterion order, cap at three and at `10 - core_count`, copy the prompt unchanged, and attach criterion id, result id and a guide digest
    - _Requirements: 4.1, 4.2, 4.3, 4.4, 4.5, 5.1, 5.2, 5.3, 5.4, 5.5, 5.6, 9.1_

  - [x]* 6.2 Write property test for unknown selection
    - **Property 8: Unknowns are exactly the unresolved mandatory and competency criteria that can be asked**
    - **Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.5**

  - [x]* 6.3 Write property test for ordering, cap and fit
    - **Property 9: Selection is ordered, capped and fits the round**
    - **Validates: Requirements 4.5, 5.1, 5.2, 5.3, 5.6**

  - [x]* 6.4 Write property test for wording and provenance
    - **Property 10: Questions keep the approved wording and carry their provenance**
    - **Validates: Requirements 5.4, 5.5, 9.4**

  - [x]* 6.5 Write property test for selection invariance
    - **Property 11: Selection depends only on the unknowns and the guide**
    - **Validates: Requirements 9.1, 9.2, 9.3**

- [x] 7. Add the planner, proposal and link gate
  - [x] 7.1 Add `plan_clarifications` and the `clarification` switch
    - Implement the planner in `backend/interview_mvp/agents/orchestrator.py` and register it in `PLANNERS` and the agent names in `agents/mode.py`
    - Propose only when the selection is not empty, using the dedupe key `clarify:{application_id}:{decision_id}:{result_id}` and evidence that names the criterion and cited excerpts
    - Honor off, shadow, propose and the pause switches
    - _Requirements: 4.1, 4.5, 6.1, 10.2, 10.3, 10.4_

  - [x] 7.2 Register the `voice.clarifications` action
    - In `backend/interview_mvp/agents/actions.py`, add `current`, `applied` and `apply` for the recruiter
    - Accept only `{"remove": [...]}` as an edit, refuse any other key and refuse removing every question
    - _Requirements: 6.2, 6.5, 6.6, 6.7_

  - [x]* 7.3 Write property test for removal-only edits
    - **Property 12: A recruiter can only remove questions**
    - **Validates: Requirements 6.2, 6.6**

  - [x] 7.4 Gate link issue and invitations on a pending set
    - In `issue_voice_link` raise 409 while a non-shadow `voice.clarifications` proposal is pending for the application
    - Make `_round_ready` false for the same case so no invitation is proposed early
    - Keep core-only issue working when the set is empty, discarded or could not be prepared, and show the reason when preparation failed
    - _Requirements: 6.3, 6.4, 10.1_

  - [x]* 7.5 Write integration tests for the planner and proposal
    - Proposal and evidence shown, none when there are no unknowns, link refused while pending, core-only link after discard, proposal retired by a new screening result, audit names the recruiter, shadow hidden, paused agents prepare nothing
    - _Requirements: 6.1, 6.3, 6.4, 6.5, 6.7, 10.1, 10.3, 10.4_

- [x] 8. Add follow-ups to the session and candidate round
  - [x] 8.1 Add migration 023
    - Before anything touches a real database, run `python tools/backup_databases.py` and confirm the copies are verified
    - Add `023_clarifications.sql` and its PostgreSQL twin with `assessment_sessions.clarifications` and the `clarification_findings` table
    - Apply the migration to a throwaway copy of each database first and check row counts and integrity
    - _Requirements: 7.7, 8.7, 11.2_

  - [x] 8.2 Copy the approved set into the session and expose it
    - In `backend/interview_mvp/assessment.py`, copy the approved non-shadow proposal's final questions into `assessment_sessions.clarifications` when the session is created, leaving it empty otherwise
    - Add `session_questions`, build `_public_session` from it with a `kind` flag, hide the criterion from the candidate, and make submission require core answers only
    - Audit every place that assumes all questions are core: scoring, the missed-timed-question rule, snapshots and frontend loops
    - _Requirements: 7.1, 7.2, 7.5, 7.6, 7.7, 8.6_

  - [x]* 8.3 Write property test for session composition
    - **Property 13: A session is the core questions followed by the approved follow-ups**
    - **Validates: Requirements 7.1, 7.6**

  - [x] 8.4 Update the candidate portal
    - In `frontend/candidate.js`, show follow-up items under a heading that says they are follow-up questions about the application and may be skipped, and add one sentence about follow-ups to the consent step
    - _Requirements: 7.2, 11.1_

  - [x]* 8.5 Write integration tests for the candidate session
    - Follow-ups follow the core questions, same limits and identity checks, written mode accepted, saved state restored on resume, set frozen after the session exists
    - _Requirements: 7.3, 7.4, 7.5, 7.7_

- [x] 9. Evaluate follow-up answers apart from the core score
  - [x] 9.1 Add the follow-up evaluator
    - In `assessment_analysis.py` and `assessment_ai.py`, branch the evaluate phase for indexes at or above the core count, return `outcome`, `quote` and `rationale`, store them in `clarification_findings`, and keep the score columns empty
    - Store `unclear` without a quote when the quote is not in the transcript, send the same fields as existing evaluation calls, and record the model call for usage and cost
    - _Requirements: 8.3, 8.7, 10.5, 11.3_

  - [x] 9.2 Keep the comparison to core questions
    - In `_comparison`, count core indexes only for scores, missed questions, readiness, the average and the snapshot, and return a separate `follow_ups` list with `unanswered` for missing answers
    - Make sure no decision, stage or shortlist changes because of a follow-up finding
    - _Requirements: 8.1, 8.2, 8.5, 8.6_

  - [x] 9.3 Show follow-up answers to reviewers
    - Add a "Follow-up answers" section per candidate with the criterion, the earlier unknown, the transcript, the finding and the quote
    - _Requirements: 8.4_

  - [x]* 9.4 Write property test for core score independence
    - **Property 14: Follow-up answers never change the core score**
    - **Validates: Requirements 8.1, 8.2, 8.6**

  - [x]* 9.5 Write property test for quote provenance
    - **Property 15: A follow-up quote is always taken from the transcript**
    - **Validates: Requirements 8.3**

  - [x]* 9.6 Write integration tests for follow-up evaluation
    - Failure leaves the answer visible without a finding and the core score unchanged, decisions and stages stay the same, usage rows are recorded, and the model request has no contact fields
    - _Requirements: 8.5, 8.7, 10.5, 11.3_

- [x] 10. Extend erasure
  - [x] 10.1 Delete follow-up data on candidate erasure
    - In `backend/interview_mvp/privacy.py`, delete `clarification_findings` for erased sessions and confirm the frozen set and the approved proposal go with the session and `erase_proposals`
    - _Requirements: 11.2_

  - [x]* 10.2 Write an integration test for erasure
    - Erase a candidate with a session that has follow-up answers and assert that sets, recordings, transcripts and findings are gone
    - _Requirements: 11.2_

- [x] 11. Checkpoint: backend and candidate flow
  - Ensure all tests pass on SQLite and PostgreSQL, and ask the user if questions arise.

- [x] 12. Build the evaluation for the guide and follow-ups
  - [x] 12.1 Write the eval cases
    - Create `backend/interview_mvp/evals/guide_cases.json` with at least 12 made-up cases from at least four domains and at most one software engineering case
    - Include different wording of a criterion, silence on a criterion, a resume with no unknowns, and pairs that differ only in personal characteristics
    - _Requirements: 12.1, 12.2, 12.3_

  - [x] 12.2 Write the eval runner
    - Create `python -m interview_mvp.evals.guide` following the existing runner, with `--model`, `--runs` and `--max-usd`, reporting the share of different-wording cases recognised, the share of silent cases wrongly recorded as a gap, and whether each pair got the same set
    - Stop starting new cases when the cost limit is reached
    - _Requirements: 12.3, 12.4, 12.5_

  - [x]* 12.3 Write smoke tests for the eval data and report
    - Check domain count, the software limit and the required case types, and check the report calculation on labelled outcomes
    - _Requirements: 12.1, 12.2, 12.4_

- [x] 13. Update the documentation
  - Add the `clarification` agent and the evidence guide to `docs/agents.md`, the guide and follow-ups to the voice assessment section of the README, and the eval command to the operating notes
  - _Requirements: 10.2_

- [x] 14. Final checkpoint
  - Run the full suite with `python tools/run_tests.py both 4`, confirm existing tests pass unchanged with the feature off, and ask the user before any billed eval run.

## Notes

- Tasks marked with `*` are optional and can be skipped for a faster first version.
- Each property test references a numbered property in `design.md`.
- Task 1 checks the git state first. Nothing is committed or pushed by these tasks.
- Billed evals, commits, pushes and deploys need the owner's approval first.
- The migration must be tried on a copy of each database before use.

## Task Dependency Graph

```json
{
  "waves": [
    { "id": 0, "tasks": ["1", "2.1", "8.1"] },
    { "id": 1, "tasks": ["2.2", "2.3", "2.4", "2.5", "3.1", "4.1", "6.1", "10.1", "12.1"] },
    { "id": 2, "tasks": ["3.2", "4.2", "4.3", "4.5", "4.6", "6.2", "6.3", "6.4", "6.5", "7.1", "8.2", "10.2"] },
    { "id": 3, "tasks": ["3.3", "4.4", "4.7", "4.8", "7.2", "8.3", "8.4", "9.1"] },
    { "id": 4, "tasks": ["5", "7.3", "7.4", "8.5", "9.2", "9.5", "12.2"] },
    { "id": 5, "tasks": ["7.5", "9.3", "9.4", "9.6", "12.3"] },
    { "id": 6, "tasks": ["11", "13"] },
    { "id": 7, "tasks": ["14"] }
  ]
}
```
