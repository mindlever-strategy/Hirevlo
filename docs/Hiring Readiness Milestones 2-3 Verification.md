# Hiring readiness implementation evidence — Milestones 2 and 3

December 20, 2026. Scope follows the [Hiring Readiness Implementation Plan](Hiring%20Readiness%20Implementation%20Plan.md). The first session (Codex) wrote the milestone 2 and 3 backend and then ran out of credits before adding tests, staff screens or a handoff. A second session (Claude) found the backend sound, then added the tests, the missing staff screens and a few small gaps, and migrated staging.

## 1. What was already there when this session started

Migrations `016_candidate_recovery.sql` and `017_interviews_and_final_decisions.sql`; `candidate_access.py`, `candidate_status.py`, `media.py`, `notices.py`, `interviewers.py` and `final_review.py`; their routes in `api.py`; and the candidate pages (`private-link.js`, `status.js`, code entry in `round.js` and `book.js`, written-answer mode in `candidate.js`). No test touched any of it and no staff screen called it.

## 2. What was added

| Area | Change |
| --- | --- |
| Tests | `tests/test_candidate_access.py` (6), `tests/test_interview_panels.py` (4), `tests/test_final_decisions.py` (4). |
| Candidate status | `status_for` now also returns the zone (`time_zone`), the next deadline (`next_deadline`), submission receipts and the booked appointment. Scores and notes stay hidden. |
| Opening lifetime | The opening view includes `open_days`, `ended_at`, `identity_images` and the image expiry date (ended + 30 days). |
| Slots | Each slot shows who has confirmed it and whether the coordinator checked the external calendar. |
| Staff screens | `frontend/final-review.js` (final review tab, decision history, follow-ups, status link, closure, candidate access, opening age) and `frontend/interviews.js` (my interviews, blocked times, briefing, feedback). `round-work.js` gained panel assignment, the external-calendar check, reminders, recovery and the written-alternative approval. `dashboard.js` gained the nav item, the Final review tab and the closure panel. |

No functional defect was found in the Codex backend. Two defects were found in this session's own additions and fixed (section 4).

## 3. Verification

| Check | Evidence |
| --- | --- |
| Full regression suite | **127 passed** in 207 s (113 earlier tests plus 14 new; the first run of this session had one failure, section 4), in the clean virtual environment with `INTERVIEW_*` variables cleared and fake providers. |
| Frontend syntax | Every `frontend/*.js` passed `node --check` after the last edit. |
| Migration rehearsal | Copy of the live staging database, schema 15 to 17 in 0.12 s. `PRAGMA integrity_check` ok, no foreign key violations, no row-count change in any existing table, 14 new tables, all six openings kept access mode `link`. |
| Live staging migration | Backups first (below). Staging restarted on schema 17, integrity ok, no foreign key violations, existing table row counts equal to the pre-migration backup. Both new scripts are served (HTTP 200). Email dispatch is still paused (`release_controls.email_paused` = 1). |
| Browser check | Done in the in-app browser against a throwaway server (port 8033) running on a copy of the migrated staging database, with two test staff accounts created for the copy (the staging accounts were not used). Checked: My interviews page and blocked-time form (time shown in local zone), Final review tab (evidence list, decision form, history), Activity and controls (opening age, candidate access, closure blockers), live round (panel assignment saved and listed). |

## 4. Defects found during this work

- The browser check showed the weighted overall score as `[object Object]` and the reject option labelled "Not selected" on the manager's decision form. Both fixed in `final-review.js`.
- The browser check showed a "can't change the panel while times are offered" note when none were. It now appears only when times exist.
- The full suite caught a regression in this session's own change: the status data merged into the round page overwrote the round's own `deadline`, which the candidate timer reads. The new field is named `next_deadline` and the round page keeps its own `deadline`.

## 5. Staging state and backups

- Schema 17, server PID 22560 on 127.0.0.1:8032, restarted after the last backend change. `PRAGMA user_version` is 17, integrity ok, no foreign key violations, and `release_controls.email_paused` is still 1 (unchanged since 2026-12-19 13:01 UTC).
- Project backup: `D:\Mindlever\backups\IMS-pre-M2M3-20261220-001632` (139 files, excludes `.local`).
- Database backup: `.local/staging/recruiting.pre-M2M3-20261220-001632.db` (schema 15, integrity ok).

## 6. Not verified

- **M2 exit test.** No real-device run on Chrome, Edge, Safari, Android Chrome or iPhone Safari with consenting testers. The in-app browser blocks camera and microphone, so capture, recording and device tests were not run in a browser.
- **A full candidate walk-through in the browser** (booking with an email code, interviewer feedback, a hire and a closure). Each step is covered by the API tests; the browser check covered the staff screens only.
- **M0.** No source-control baseline exists for the project (it is untracked) and the pilot scope sign-off is open. Nothing was committed.
- **M6.** Controlled-inbox reply, live provider erasure and recruiting-quality sign-off remain open, as the earlier handoff states.
