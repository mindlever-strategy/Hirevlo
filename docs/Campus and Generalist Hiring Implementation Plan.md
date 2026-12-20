# Campus and generalist hiring — implementation plan

**Date** — 2026-12-19
**Status** — **M7 done (2026-12-19)**, see section 2.6. The flexible workflow's phase A was then built (2026-12-19), and it replaced M7's opening-level final round with rounds in a hiring plan. M8 and M9 not started. M6 sign-off (root `handoff.md`) is still open and was deferred by the owner.
**Scope** — Three milestones: **M7** turns fixed limits into settings, **M8** proves the right candidate is answering, **M9** adds campus intake and bulk invitations. Coding tests are out of scope.
**Background** — `docs/Configurable Hiring Pipeline and Competitive Analysis.md` and `docs/hiring-flows.html`.
**Owner decisions this plan follows (2026-12-19)**
- Focus on campus/fresher hiring first and startup generalist hiring second.
- No phone or AI calls. Candidates record voice answers on the platform.
- Proof that the right person is answering is required, not just access control.

---

## Summary

| Milestone | What the user gets | Size | Depends on |
| --- | --- | --- | --- |
| **M7 — Settings, not hard-coded limits** | Any number of questions (2–10), shortlist of any size (top N), named final round and interviewer, recording time and retake limits. The startup generalist flow is fully usable. | M | M6 closed |
| **M8 — Identity and integrity** | Email code before starting, ID photo plus selfie, random webcam stills, different question variants per candidate, questions revealed only on start, flag for a second voice, reviewer identity panel | L | M7 |
| **M9 — Campus intake and invitations** | Opening type "campus", CSV import of students, approved eligibility rules, bulk shortlist, bulk invitation emails with an answer window, reminder batches, load test for a 500-student drive | L | M7 (M8 must be done before a real drive) |

**Local development only** (owner decision, 2026-12-19). All three milestones are built and tested on this machine at `127.0.0.1` with synthetic candidates. Nothing is hosted, and no real student takes part. Hosting, SES production access and the other items in section 1 wait until a real drive is planned.

**Order:** M7 first. M8 and M9 can be built in parallel because they touch different files, except `candidate.js`, which both change, so whoever starts second rebases. A **real campus drive needs M7, M8, M9 and the prerequisites in section 1.**

---

## 1. Prerequisites before any real candidate (deferred)

Not needed for local development. They are listed so they aren't forgotten when a real drive is planned.

These are not code tasks in this plan, but each one blocks a live drive.

| # | Prerequisite | Why |
| --- | --- | --- |
| P1 | M6 closed (controlled-inbox delivery, reply, S3 erasure, stakeholder sign-off) | Every milestone here sends email through that path |
| P2 | **Public HTTPS hosting** for the candidate pages (deferred: local development only for now) | Staging listens only on `127.0.0.1`, so students can't reach it |
| P3 | **SES production access** | The sandbox allows 200 emails a day, only to verified addresses. A 500-student drive needs at least ~1,500 emails (code, invite, reminder). AWS takes about a day to review the request. |
| P4 | BitLocker check on `D:` (or the host's disk encryption) | ID photos and recordings are sensitive personal data |
| P5 | Consent and privacy notice text reviewed for the DPDP Act | Photos of IDs and faces need explicit, specific consent and a stated retention period |
| P6 | AWS quotas checked: Transcribe concurrent jobs, Bedrock Nova requests per minute | 500 students × 5 answers = 2,500 transcriptions and evaluations in one window |

---

## 2. M7 — Settings instead of hard-coded limits

### 2.1 What's hard-coded today

| Limit | Where |
| --- | --- |
| 2–4 questions | `AssessmentDraft.questions` `max_length=4` (`api.py:124`); `assessment_answers.question_index BETWEEN 0 AND 3` (`008_audio_assessments.sql`) |
| Top 3 finalists | `_comparison()` uses `ranked[2]` / `ranked[:3]` (`assessment_analysis.py:173-174`); `approve()` uses `min(3, len(ready))` (`assessment_analysis.py:239`); `assessment_finalists.rank BETWEEN 1 AND 3` (`009_assessment_ai.sql`) |
| 180-second answers, 7-day links | `MAX_RECORDING_SECONDS`, `ACCESS_SECONDS` constants in `assessment.py` |
| Unlimited re-recording | `save_answer` overwrites with `ON CONFLICT … DO UPDATE` |
| Final round is always the CEO | `ceoInterviewView()` in `frontend/interview-journey.js` |

### 2.2 Design

- **Assessment settings live in the assessment version.** Add a `settings` JSON column to `assessment_versions`. It is part of what the hiring manager publishes, and the existing trigger makes it immutable afterwards. `NULL` means today's behaviour, so existing versions keep working.

  | Setting | Range | Default |
  | --- | --- | --- |
  | `finalist_count` | 1–50 | 3 for standard openings; 20 for campus openings (once M9 adds the campus type) |
  | `max_recording_seconds` | 30–300 | 180 |
  | `prep_seconds` | 0–300 (used from M8) | 0 now, 30 once M8 ships |
  | `max_attempts` per question | 1–3 | 2 |
  | `access_days` | 1–14 | 7 |

  Question count comes from the length of the question list, now 2–10.
- **Final round** is set on the opening: new columns `openings.final_round_title` (default `CEO interview`) and `openings.final_round_interviewer` (free text such as "Rhea, CTO"). Only the hiring manager can change them, and each change is audited. `ceoInterviewView()` becomes `finalRoundView()` and reads both.
- **Ranking:** replace the literal `3` with `finalist_count` in `_comparison()` and `approve()`, keeping the existing tie-at-cutoff rule. Show the count in the UI ("5 / 5 finalists selected").
- **Retakes:** track attempts per question (`assessment_answers.attempts`). `save_answer` refuses once `max_attempts` is reached, with HTTP 409 and a clear message.

### 2.3 Migration `011_configurable_assessments.sql`

SQLite can't change a `CHECK` constraint in place, so `assessment_answers` and `assessment_finalists` must be rebuilt (create the new table, copy the rows, drop the old table, rename). **Two traps in the current runner:**

1. `Database.migrate()` runs every migration inside `BEGIN IMMEDIATE` with `PRAGMA foreign_keys = ON`. `PRAGMA foreign_keys` has no effect inside a transaction.
2. With foreign keys on, `DROP TABLE assessment_answers` would **cascade-delete every `assessment_analysis` row** (and from there the `assessment_answer_reviews`), losing transcripts, scores and manager reviews.

Change the runner to support a header line `-- foreign_keys: off`. For such a file, the runner:
1. Commits the transaction.
2. Sets `PRAGMA foreign_keys = OFF`.
3. Runs the file in its own transaction.
4. Runs `PRAGMA foreign_key_check` and aborts if it returns rows.
5. Turns foreign keys back on.

New constraints: `question_index >= 0` and `rank >= 1`. The upper limits come from the settings and are enforced in code. Recreate the index and triggers on the rebuilt tables. **Back up the staging DB before running the migration**, as was done before 008.

### 2.4 Tests (`tests/test_configurable_assessment.py`)

- A published version with 6 questions: a candidate saves all 6 and submits, and analysis runs for 6.
- `finalist_count = 5` recommends 5, the tie at the cutoff is handled, and approving with 4 or 6 is refused.
- `max_attempts = 1`: the second save of the same question returns 409.
- **Migration test:** build a database at schema version 10 with answers, analysis, reviews and finalists, migrate to 11, and check that every row survives and `foreign_key_check` is empty.
- Versions with `settings = NULL` behave exactly as today. All 90 existing tests still pass.

### 2.5 Done when

A startup generalist opening can be set up with 5 questions, a top-5 shortlist and a final round called "Founder interview — Harshit", and runs end to end on synthetic candidates.

### 2.6 Result (2026-12-19)

**Done.** 94 tests pass (90 existing plus 4 in `tests/test_configurable_assessment.py`).

- **Runner:** `Database.migrate()` now applies each migration in its own transaction. A file starting with `-- foreign_keys: off` runs with enforcement off and is rolled back if `PRAGMA foreign_key_check` finds anything.
- **Migration 011:** adds `assessment_versions.settings`, `openings.final_round_title` and `openings.final_round_interviewer`; rebuilds `assessment_answers` (adds `attempts`) and `assessment_finalists`. The old tables had no extra indexes or triggers to recreate.
- **Settings:** `finalist_count`, `max_recording_seconds`, `max_attempts` and `access_days`, saved with the draft and locked on publish. `NULL` means the old behaviour (top 3, 3 minutes, unlimited retakes, 7 days).
- **Final round:** `POST /api/openings/{id}/final-round`, hiring manager only, version-checked and audited.
- **Screens:** the tabs read "Top N finalists" and the round name, the final round can be edited, and candidates see "Recordings saved: x of y".
- **Staging:** migrated to schema 11 with every row count unchanged, integrity ok, no foreign-key problems. A copy is at `.local/staging/recruiting.pre-m7-20261219-190918.db`. The full project backup is in `D:\Mindlever\backups\IMS-pre-M7-20261219-185541`.
- **End to end:** a throwaway demo (not staging) ran the done-when case through the real API: 5 questions, 7 synthetic candidates, top 5 approved, "Founder interview — Harshit". The screens were checked in the browser.

**Differences from 2.2–2.4:**
- `prep_seconds` is not added yet. M8 adds it together with the timer, because unknown settings are refused.
- The 6-question test covers saving and submitting all six. Analysis is covered by the top-5 test (2 questions) and by the demo (5 questions).

---

## 3. M8 — Identity and integrity

Each opening chooses an `identity_mode` (on the assessment version's settings):

| Mode | Checks | Use for |
| --- | --- | --- |
| `link` | Today's private link only | Internal or low-stakes |
| `email_code` | Link plus a one-time code | Startup generalist default |
| `photo` | Link, code, ID photo, selfie and webcam stills | **Campus default** |

**Principle:** every integrity signal **flags the candidate for a person to review. Nothing rejects or lowers a score automatically.** This follows the existing injection-flag pattern (`requires_review`).

### 3.1 Email code and candidate browser session

- When the candidate opens the link, the page asks for a 6-digit code sent to the email on the application. The code is valid for 10 minutes, allows 5 attempts and up to 3 sends per hour. Only its digest is stored.
- New table `candidate_verifications (session_id, code_digest, expires_at, attempts, sends, verified_at)`.
- A correct code sets an HttpOnly, Secure, SameSite=Strict cookie (`candidate_session`) bound to that assessment session for 4 hours. Only its digest is stored. Once verified, **every candidate route needs the link and the cookie**, so a forwarded link alone stops working.
- The code is sent as a new task kind `verification_email` through the existing worker. **Approved by the owner (2026-12-19):** the recruiter approves the code-email *template* once per opening, and the system then sends codes without approving each one. Every send is still audited. This exception covers code emails only; every other outbound email still needs approval.

### 3.1a Local email outbox (for local development)

There is no email provider that keeps mail on this machine today: `configured_email_provider()` offers only `ses`, `resend` or `disabled`. Add `INTERVIEW_EMAIL_PROVIDER=local_outbox`, which writes each message as an `.eml` file to `.local/<env>/outbox/` instead of sending it. Codes, invitations and reminders for synthetic students can then be read there (and by the tests) without SES and without its sandbox limits. Make sure the outbox can never be selected together with real recipients by mistake: the start scripts should print which provider is active.

**Local camera and cookies:** browsers allow camera and microphone access on `http://127.0.0.1` and `http://localhost`, so `photo` mode works locally. The candidate cookie uses the existing `secure_cookie` setting, the same way staff sign-in already does locally.

### 3.2 ID photo, selfie and webcam stills (`photo` mode)

- **Before the first question:** the candidate photographs their ID with the webcam (college ID for campus, any photo ID otherwise), then takes a selfie. Both are taken in the browser with `getUserMedia`. There is no file upload, which makes swapping in an old photo harder.
- **While each answer is recorded,** the browser takes 2 stills at random moments and uploads them with the answer.
- New table `identity_captures (id, session_id, kind ['id_document' | 'selfie' | 'answer_still'], question_index, mime_type, image, digest, captured_at)` with `ON DELETE CASCADE` from the session. Images are JPEG only (checked by magic bytes), at most 500 KB, and served only to staff on the opening.
- If the camera is refused, the candidate can't start in `photo` mode. The page shows "Contact the recruiting team" for accommodations, and the recruiter can reissue the link in `email_code` mode, which is audited.
- **No automatic face matching** (owner decision, 2026-12-19). A reviewer compares the images by eye (3.6). Automatic matching (for example Amazon Rekognition `CompareFaces`) is not used in the pilot, because it is biometric processing.
- **Retention** (owner decision, 2026-12-19): delete identity images 30 days after the opening closes. A worker job does this daily and logs each deletion. If an opening is never closed, nothing expires, so the opening list should show how long each has been open. Candidate erasure (`privacy.py`) must delete them too; add that to `tests/test_privacy.py`.
- The consent screen lists exactly what is captured, why, and for how long, and asks for a separate tick for photos.

### 3.3 Question variants, reveal on start and preparation timer

This stops students sharing questions in group chats, the biggest campus risk.

- **Question slots with variants:** the question list becomes slots. Each slot has a competency and 1–5 *variants* of similar difficulty, each with its own rubric. The old format (one question) is read as a slot with one variant.
- When the session is created, the system picks one variant per slot with `secrets.randbelow` and stores the choice in a new column `assessment_sessions.question_plan` (JSON).
- **Scoring reads the candidate's own variant.** Today the worker uses `json.loads(work["questions"])[work["question_index"]]` (`assessment_analysis.py:111`); this must use the session's plan instead. Ranking is unchanged, because every candidate still answers one question per slot.
- **Reveal on start:** `_public_session()` stops sending all question texts up front. A new `POST …/questions/{i}/start` records `started_at` and returns only that question.
- **Preparation timer:** after `prep_seconds`, recording must begin. The answer must be saved before `started_at + prep_seconds + max_recording_seconds + 60 s`; after that the question locks. All checks run on the server, not just in the browser.
- **Tab switching:** the page counts how often the tab was hidden during preparation and recording and sends the count with the answer. Reviewers see it; it isn't scored.

### 3.4 Second-voice flag

- In `AwsTranscriber.poll()` (`assessment_ai.py`), add `Settings={"ShowSpeakerLabels": True, "MaxSpeakerLabels": 2}` to `start_transcription_job`.
- Read `results.speaker_labels.segments` from the output. If a second speaker talks for more than max(3 s, 10% of speech), set `requires_review = 1` and `evaluation.multiple_voices = true`. This reuses the `injection_suspected` mechanism, so the score doesn't count until a manager reviews it, and the UI shows a warning pill.
- The Whisper providers can't tell speakers apart, so they record `voice_check: "unavailable"`.
- Tests use saved Transcribe output with one and with two speakers.

### 3.5 Lab and shared-network limits

A campus lab shares one public IP. Audit every per-client limit on candidate routes (`candidate_link` in `api.py`, `FailureLimiter`). Invalid links stay limited per IP. Code attempts and sends are limited **per session**, so one student's mistakes can't lock out the lab.

### 3.6 Reviewer identity panel and final confirmation

- Each candidate row in the comparison view shows the ID photo, the selfie, the stills strip, the tab-switch count and any second-voice flags. The reviewer chooses **Consistent** or **Flag** and gives a reason (new table `identity_reviews`, audited).
- In `photo` mode, the finalists can't be approved until each one has a **Consistent** identity review.
- The final-round view shows the same images, with a **"Confirmed same person at interview"** action, which is audited.

### 3.7 Tests (`tests/test_identity.py`)

- A link without a verified cookie is refused in `email_code` and `photo` modes.
- The wrong code is locked after 5 attempts, sends stop after 3 per hour, and a code expires after 10 minutes.
- Non-JPEG and oversized images are rejected.
- Erasure removes the identity captures.
- Each session gets one variant per slot, and scoring uses that variant's rubric.
- A question can't be fetched before `start`, and a save after its deadline returns 409.
- Two-speaker output sets `requires_review`.
- Finalist approval is refused without identity reviews.
- 300 candidates sharing one IP aren't locked out by one candidate's wrong codes.

### 3.8 Done when

Locally, a synthetic candidate in `photo` mode goes through code → ID → selfie → answers with stills. A second person's voice in one answer produces a flag. The reviewer sees all identity evidence and must approve it before the finalists.

---

## 4. M9 — Campus intake and bulk invitations

### 4.1 Campus opening

- New column `openings.track`, either `standard` or `campus`, chosen when the opening is created.
- Campus openings still need an approved role profile, because its competencies drive the rubrics.
- Resume upload is turned off for campus openings in this plan. `attach_document()` moves a candidate into resume parsing, which campus candidates skip.

### 4.2 CSV import of students

- `POST /api/openings/{id}/campus/import`, recruiter only, with a **preview** step and then a **commit** step. Commit reuses the `upload_key` idempotency pattern from resume upload.
- **Columns** — required: `name`, `email`, `roll_number`, `branch`, `graduation_year`. Optional: `cgpa` (0–10), `backlogs`, `college`, `degree`, `phone`.
- **Limits:** at most 3,000 rows and 2 MB.
- **Checks:** email format, value ranges, duplicate emails or roll numbers within the file and within the opening. Each problem row is reported with its line number and not imported. The rest import.
- **Records:** a new table `campus_candidates (application_id PK, roll_number, college, degree, branch, graduation_year, cgpa, backlogs, phone)`, plus an `applications` row per student. The import is audited once per file, with row counts and a hash of the file, not the contents.

### 4.3 Eligibility rules and the bulk decision

- **Rules** are versioned and approved by the hiring manager, the same way as criteria versions: `eligibility_versions (id, opening_id, revision, rules JSON, created_by, approved_by, approved_at)`, immutable once approved. The rules are allowed branches, minimum CGPA, graduation years and maximum backlogs. **Rules only, no AI.**
- **Results:** applying the rules writes `eligibility_results (id, application_id, eligibility_id, eligible, reasons JSON)`, also immutable.
- **Stage path:** add `intake → eligibility_review → decision_recorded` to `STAGE_TRANSITIONS` (`workflow.py`). The resume-screen path is unchanged.
- **Bulk decision:** the recruiter sees counts and the list ("412 eligible, 88 not eligible"), then approves with one justification. This writes one `decisions` row per student with the new column `decisions.eligibility_result_id` and `screening_result_id = NULL`. Add a unique index and an immutability trigger matching those for screening decisions.
- **Assessment gate:** `_shortlist_decision()` (`assessment.py`) accepts a decision that has either a screening result or an eligibility result.
- Whether ineligible students get an email is an owner decision. The default is no email.

### 4.4 Bulk invitation emails

Today the recruiter creates each link and copies it by hand, so nothing emails the link. For 500 students that has to change.

- **Batch:** the recruiter picks eligible students (or "all eligible without a session"), sets an **answer window** (`opens_at`, `closes_at`), previews one rendered email and approves the batch once.
- **New table** `assessment_messages (id, session_id, purpose ['invite' | 'reminder'], recipient, subject, body, approved_by, approved_at, provider_reference)`. It is separate from `communications`, which allows only one message per decision (`decision_id UNIQUE`), and reminders need more than one. Sends run as task kind `assessment_email` through the existing worker and provider, with the same retry and reconcile protection.
- **The link token is never stored in plain text.** The approved body keeps an `{assessment_link}` placeholder. The worker creates the token at send time, stores only its digest in the session, and puts the plain token only into the outgoing email. If a send ends in `reconcile` and the recruiter chooses to resend, the token is replaced, so the old link stops working.
- **Window:** new column `assessment_sessions.opens_at`. Opening the link before then shows "Opens on …". `expires_at` becomes `closes_at`.
- **Reminders:** the recruiter clicks "Remind the 137 who haven't submitted" and approves once. There are no automatic reminders, which keeps the approval rule.
- Verify how replies to invitation emails are matched (`email_records.py`). If they don't link to a case, recruiters see them in the inbox for now.

### 4.5 Local load test

- **Scenario:** 500 synthetic students against the local server (one IP, like a campus lab), 5 answers each, 30% re-recording once, identity mode `photo`. Transcription and scoring use the configured AWS services, so this run has a small real cost. It can also run with stub transcribers to test the app alone.
- Repeat it on the real host before the first real drive, since the numbers will differ.
- **Measure:**
  - share of uploads that succeed (target 100%);
  - p95 upload time;
  - SQLite write-lock errors;
  - database growth (audio and images are stored as blobs, roughly 2–4 GB for this scenario);
  - time until every answer is transcribed and scored.
- **Decide from the results:** whether storing audio in the database is still acceptable at this size, or audio moves to S3 (a separate piece of work), and the worker concurrency needed to score everything overnight.

### 4.6 Tests (`tests/test_campus.py`)

- CSV import: preview errors (bad email, CGPA 11, duplicate roll number); commit is idempotent; 3,001 rows are refused.
- Eligibility is deterministic and immutable after approval, and the bulk decision creates one decision per student.
- Eligibility decisions open the assessment gate, and resume-screening openings are unaffected.
- A batch invite creates sessions and messages, and no plain token appears in the database (search every table for the token).
- A link outside its window is refused. A reconcile followed by a resend replaces the token.
- A reminder goes only to students who haven't submitted.

### 4.7 Done when

Locally, a CSV of 500 synthetic students is imported and filtered, and 400 eligible students are invited in one approval. Synthetic answers are scored, the top 20 are approved as finalists after identity review, and the load-test numbers are recorded.

---

## 5. Questions for fresher engineers (content, not code)

There is no coding test, so the questions test understanding by voice. A suggested 4-slot set, each with 3 variants of similar difficulty, so a group chat can't share "the" questions:

| Slot | Competency | Example variants |
| --- | --- | --- |
| 1 | Project depth | "Pick a project you built. What was the hardest bug, and how did you find it?" · "What would you change in your final-year project if you rebuilt it today, and why?" · "Explain the architecture of a project you built, and one trade-off you made." |
| 2 | Explaining a concept | "Explain what happens when you type a URL into a browser, to a non-technical friend." · "Explain the difference between a process and a thread, with an everyday example." · "Explain what an index does in a database and when it hurts." |
| 3 | Problem solving | "A page that loaded in 1 s now takes 10 s. Walk through how you'd find out why." · "Users say a form sometimes saves twice. How would you investigate?" · "An app works on your laptop but not on the server. What do you check, in order?" |
| 4 | Learning and teamwork | "Tell me about something technical you taught yourself recently, and how." · "Describe a disagreement in a team project and how it was resolved." · "When were you stuck for a long time, and what got you unstuck?" |

Each variant needs a rubric with anchors for 0–100, such as "names a concrete method and the reasoning behind it" against "generic answer, no specifics". The hiring manager approves the bank. An AI draft of extra variants from the role profile can come later.

---

## 6. Decisions needed from the owner

| # | Decision | Recommendation |
| --- | --- | --- |
| D1 | Code emails sent without approving each one (template approved once per opening) | **Approved 2026-12-19** |
| D2 | Photo identity: reviewer compares images by eye, or automatic face matching | **Decided 2026-12-19: by eye for the pilot** |
| D3 | Retention of identity images | **Decided 2026-12-19: 30 days after the opening closes, and on erasure** |
| D4 | Hosting for candidate pages (P2) | **Decided 2026-12-19: not now; local development only** |
| D5 | Email ineligible students? | No, by default for campus |
| D6 | Defaults | **Decided 2026-12-19:** 2–10 questions, 2 attempts, 30 s preparation, top 3 for generalist and top 20 for campus |
| D7 | Who writes the first fresher question bank | Hiring manager, using section 5 as a starting point |

## 7. Not in this plan

Coding tests, take-homes, MCQ or aptitude tests, live-interview scheduling and scorecards, the general hiring-plan engine (Phase A in the pipeline proposal), moving audio to S3, automatic face matching, Indian-language voice rounds, and ATS integrations.
