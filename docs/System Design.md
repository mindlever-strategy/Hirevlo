# Interview Management System — system design

**Status** — Phase 1 (M1–M5) built, M6 release validation open, audio assessment slice built for demonstration  
**Diagrams** — [system-design.drawio](system-design.drawio) (open in draw.io desktop or app.diagrams.net)  
**Sources** — `handoff.md`, `README.md`, `Phase 1 MVP Implementation Plan.md`, `backend/interview_mvp/`, `frontend/`, `staging/`

This document explains how the system works and why it is built the way it is. It reads alongside the three diagram pages:

| Diagram page | Read it with |
| --- | --- |
| 1 · Hiring workflow | [§3 End-to-end workflow](#3-end-to-end-workflow) |
| 2 · Technical architecture | [§4 Technical architecture](#4-technical-architecture) and [§5 Data model](#5-data-model) |
| 3 · State machines | [§6 State machines](#6-state-machines) |

---

## 1. What the system does

The system takes one job opening from a hiring manager's rough notes to a short list of candidates for a CEO interview. AI does the reading and the first-pass judgement. People make every decision that affects a candidate.

1. A hiring manager's notes become an approved, weighted job profile.
2. A recruiter uploads a batch of resumes, which are parsed into profiles with cited evidence.
3. Each verified profile is screened against the approved profile. The system recommends shortlist, manual review or reject, and the recruiter decides.
4. The recruiter approves a candidate email. The system sends it and tracks delivery and replies.
5. Shortlisted candidates record spoken answers to 2–4 questions. The answers are transcribed and scored against a rubric.
6. The system ranks candidates and recommends up to three finalists. The hiring manager approves the interview shortlist, which appears in the CEO interview tab.

**The core design rule:** a model output can never approve a decision, change state directly or send an email. Models propose. The application validates what they return. A named person approves, and that approval is tied to the exact version they saw.

## 2. System at a glance

| Aspect | Choice |
| --- | --- |
| Shape | One Python process. Uvicorn runs the FastAPI app, serves the static frontend from the same origin, and runs the background workers as asyncio tasks. |
| Language and frameworks | Python 3.11+, FastAPI, Pydantic. Plain HTML, CSS and JavaScript frontend with no build step. |
| Data | One SQLite file with 10 numbered migrations. Uploaded resumes and audio recordings are stored as BLOBs in the database. |
| AI | Amazon Bedrock Converse API: Nova Lite for job intake and resume reading, Nova 2 Lite for screening and answer evaluation. Amazon Transcribe for speech-to-text. |
| Email | Amazon SES for sending and receiving, with delivery events and replies arriving through SNS → SQS and raw messages stored in S3. Resend is kept as a fallback adapter. |
| Users | Staff (recruiter, hiring manager) with local accounts. Candidates use a private link and have no account. An operator uses the command-line tool. |
| Environments | Development on `127.0.0.1:8031` with `.local/recruiting.db`. Staging on `127.0.0.1:8032` with `.local/staging/recruiting.db` and live AWS in `us-east-1`. |

## 3. End-to-end workflow

*Diagram page 1.* Each phase lists who acts, what the system does, and the approval gate that ends it.

### 3.1 Job intake and approval (M2)

- **Recruiter** creates the opening and becomes its recruiter. The operator assigns the hiring manager with `grant-role`.
- **Recruiter** enters the hiring manager's notes and selects *Create draft profile*.
- **DraftWorker** turns the notes into a structured profile (summary, responsibilities, mandatory and preferred requirements, competencies, experience, availability) plus clarification questions. It uses Bedrock when `INTERVIEW_BEDROCK_MODEL_ID` is set and a local parser of labelled notes otherwise. If generation fails, the draft stays editable by hand.
- **Recruiter / hiring manager** edits the draft, answers open questions and sets whole-number competency weights that total 100. The screening policy is set here too: by default, shortlist at a score of 75 or more, require 80% evidence coverage, and allow a reject recommendation for an explicit mandatory gap.
- **Gate — hiring manager approves the profile and policy.** The approved version is immutable. Approval moves the opening from `draft` to `active`.

A later revision is drafted as a new version. The current approved version keeps governing screening until the replacement is approved. At that point, pending recommendations made under the old criteria are flagged for re-screening, and unsent notices are held for a new decision.

### 3.2 Resume intake and verification (M3)

- **Recruiter** uploads a batch: PDF, DOCX, PNG or JPEG, up to 20 files, 10 MiB per file, 45 MiB per request.
- **`parse_resume` task** validates each file, hashes it to catch exact duplicates, and extracts fields with page or paragraph references. Native PDF and image reading uses Bedrock (Nova Lite). DOCX paragraphs and PDF text layers can be read locally. Each file gets its own outcome, so one failure can be retried without touching the rest.
- **System** builds a profile revision with evidence, flags uncertain dates, counts overlapping months of experience once, and flags likely duplicates by email, phone or name.
- **Gate — recruiter verifies the profile.** The recruiter inspects the source, corrects fields (every correction is a new revision) and resolves duplicate flags as link, keep separate or dismiss. Verification moves the application to `ready_to_screen`.

### 3.3 Evidence-backed screening (M4)

- **Recruiter** queues screening. The task pins the approved criteria version and the verified profile revision.
- **`screen_candidate` task** sends the criteria and selected evidence excerpts, not the whole resume, to Nova 2 Lite. Contact fields are excluded, and statements about the person, such as a stated age, are removed (`personal_details.py`) while the rest of the line stays. The recruiter sees which kinds of detail were hidden and where. The model returns one finding per criterion: `met`, `partially_met`, `demonstrated_gap` or `insufficient_evidence`, each citing evidence IDs.
- **Validation.** The application rejects unknown or duplicate criteria, invalid or missing evidence references, and a "demonstrated gap" that the cited excerpt does not actually show. A rejected result goes back for retry and is never used.
- **Deterministic scoring.** This step runs in code, not in the model:
  - *Score* = weighted points over the total weight (met = full weight, partially met = half, gap or no evidence = zero), on a 0–100 scale. A resume that is silent about something never scores above one that partly shows it.
  - *Coverage* = the percentage of total weight that could be assessed.
  - The recommendation is **manual review** when coverage is below policy, a mandatory criterion lacks clear evidence, cited evidence conflicts, or the profile predates policy approval. Otherwise it is **reject** for a documented mandatory gap (if the policy allows it), **shortlist** at or above the threshold, and **manual review** below it.
  - A manual review also says what it needs: *check first* (instruction-like text, an unfinished run, or only a policy reason), *one question away* (one confirmed answer would meet the policy), *several things unknown*, or *unlikely match* (it would not meet the policy even if every open point were confirmed). This orders the list and never changes the recommendation.
- **Gate — recruiter approves, requests clarification or overrides, with a reason.** The recommendation and the human decision are stored separately. A recommendation alone never produces an email.

### 3.4 Candidate email and replies (M5)

- **Recruiter** prepares an email from the shortlist, rejection or clarification template and reviews the recipient, subject and body.
- **Gate — recruiter approves and queues.** The approval is tied to the recipient, the message version and the screening decision. Editing creates a new version and cancels any unsent approval of the old one.
- **`candidate_email` task** re-checks before sending: the opening is active, the global email pause is off, and the recipient and decision are still current. It sends through SES with a stable send key.
- **Delivery tracking.** SES publishes events to SNS, which feeds an encrypted SQS queue that the app polls. Statuses are accepted, delivered, delayed, bounced, failed and complained. If the worker crashes after dispatch started, the task goes to `reconcile` and is **never resent automatically**. The operator confirms the outcome with `reconcile-email`.
- **Replies.** Each message has its own reply address. SES receives the reply, stores the raw MIME in S3 and notifies SQS. The app matches it by thread token and sender. Unmatched replies go to a recruiter queue (or the operator's `list-unmatched-email`), and the recruiter can route a reply, mark it handled, or draft an acknowledgement.

### 3.5 Audio assessment (shortlisted candidates only)

- **Recruiter** drafts 2–4 questions, each with an evaluation rubric.
- **Gate — hiring manager approves and publishes** the question set as a version.
- **Recruiter** creates a private candidate link that is valid for 7 days.
- **Candidate** checks the microphone, gives recording consent, and records each answer (up to 3 minutes and 20 MiB). The candidate can play back and replace an answer, then submits. Answers are saved after each question, so the link can be reopened to resume.
- **AssessmentWorker** processes each answer in three phases:
  1. *Transcribe* — upload to the temporary encrypted S3 bucket and run an Amazon Transcribe job, polling every 3 s.
  2. *Cleanup* — delete the temporary audio and the transcription job.
  3. *Evaluate* — Nova 2 Lite scores the transcript against the rubric and must quote the answer as evidence.

  A transcript with confidence below 0.80, an empty transcript, or a model result that asks for review is flagged for a person to score.
- **Recruiter** reviews transcripts, cited quotes and scores, listens to recordings, and sets the score wherever review is required.

### 3.6 Finalists and CEO interview

- **System** averages the question scores equally for each candidate with a complete, reviewed set. It ranks the candidates and recommends the top three, holding back when there is a tie at the cut-off. The ranking is captured as a snapshot hash.
- **Gate — hiring manager approves the interview shortlist** with a reason. The approval is tied to the snapshot. If scores change afterwards, the approval is shown as out of date.
- **CEO interview tab** shows the approved finalists. Calendar availability and invitations are **not built yet**.

### 3.7 Controls that apply in every phase

- **Opening controls.** Pause stops new work and unsent email for that opening. Resume re-checks prerequisites. Terminate is permanent and cancels queued work. Work already handed to a provider stays visible for reconciliation.
- **Global email pause.** The operator can pause or resume all outbound email with `pause-email` and `resume-email`.
- **Audit log.** Every human and worker change records the actor, time, justification, and the previous and new values. The log is append-only.
- **Candidate erasure.** This is operator-only (see [§8](#8-security-and-privacy)).

## 4. Technical architecture

*Diagram page 2.*

### 4.1 Clients

| Client | Files | Notes |
| --- | --- | --- |
| Staff hiring workspace | `frontend/index.html`, `dashboard.js`, `resumes.js`, `screening.js`, `email.js`, `operations.js`, `interview-journey.js`, `style.css` | Single-page app with hash routing. Calls the JSON API with the session cookie. |
| Candidate assessment portal | `frontend/candidate.html`, `candidate.js`, `candidate.css` | Served at `/assessment/{token}`. Records with the browser's MediaRecorder. No login. Remote use needs HTTPS for microphone access. |
| Operator CLI | `python -m interview_mvp` (`backend/interview_mvp/__main__.py`) | `serve`, `create-user`, `grant-role`, `reconcile-email`, `erase-candidate`, `pause-email`, `resume-email`, `list-unmatched-email`. Opens the database directly; there is no HTTP hop. |

The root `interview_mvp/` package is a compatibility shim, so `python -m interview_mvp` keeps working from the project root.

### 4.2 API layer — `api.py`

`create_app()` builds every service, starts the workers in the app's lifespan hook and registers the routes. The route groups are:

| Group | Main routes |
| --- | --- |
| Session | `POST/GET/DELETE /api/session` |
| Openings | `/api/openings`, `/api/openings/{id}/actions/{pause\|resume\|terminate}` |
| Job criteria | `/api/openings/{id}/criteria`, `…/criteria/{cid}/approve` |
| Resume intake | `…/resume-batches`, `…/applications/{aid}/resume`, `…/documents/{did}`, `…/resume-profile`, `…/duplicates/{fid}` |
| Screening | `…/applications/{aid}/screening`, `…/screening/decision`, `…/screening/reopen`, `/api/openings/{id}/screening` (review queue) |
| Candidate email | `…/email/messages`, `…/messages/{mid}/approve`, `…/email/replies/{rid}/handle`, `/api/openings/{id}/email/unmatched` |
| Provider webhook | `POST /api/email/provider-webhook` (signed; Resend only) |
| Assessment (staff) | `…/assessment`, `…/assessment/drafts`, `…/versions/{vid}/publish`, `…/assessment/link`, `…/assessment/evaluation`, `…/answers/{q}/review`, `…/answers/{q}/retry`, `…/finalists/approve` |
| Assessment (candidate) | `/api/assessment/{token}`, `…/consent`, `…/answers/{q}` (PUT audio), `…/submit` |
| Operations and audit | `…/operations`, `…/audit`, `…/tasks/{tid}/retry` |

All request bodies are strict Pydantic models with `extra="forbid"` and length limits. State-changing commands carry an expected `version` and a `justification`.

### 4.3 Domain services

These are plain classes over the database. Each command runs in one write transaction (`BEGIN IMMEDIATE`) that checks the expected version, applies the change, queues any follow-on work and writes the audit event together.

| Service | Module(s) | Responsibility |
| --- | --- | --- |
| Workflow | `workflow.py` | Opening state, application stage transitions, roles, `enqueue_task`, document attachment |
| JobIntake | `job_intake.py`, `profile_schema.py`, `profile_generator.py` | Versioned criteria, validation, approval, stale-work flagging |
| ResumeIntake | `resume_intake.py`, `resume_documents.py`, `resume_profile.py`, `resume_duplicates.py`, `resume_model.py` | File validation, extraction, evidence, revisions, duplicate detection |
| ScreeningReview | `screening.py`, `screening_rules.py`, `screening_model.py` | Evidence selection, model contract, validation, deterministic scoring, human decisions |
| CandidateEmail | `candidate_email.py`, `email_records.py` | Templates, versioned drafts, approvals, delivery history, reply threading |
| AudioAssessments | `assessment.py` | Question versions, publication, private links, consent, audio storage |
| AssessmentAnalysis | `assessment_analysis.py`, `assessment_ai.py` | Transcription and evaluation jobs, score review, ranking, finalist approval |
| Operations | `operations.py` | Task and delivery metrics, global dispatch pause |
| Privacy | `privacy.py` | Candidate erasure |
| Model telemetry | `model_telemetry.py` | Records latency, tokens and estimated cost for every model call, without candidate content |
| Security | `security.py` | Accounts, password hashing, sessions |

### 4.4 Background workers

All workers run inside the server process. The three database workers poll every 0.5 s when idle, and the SES poller checks SQS every second.

| Worker | Handles | Reliability mechanics |
| --- | --- | --- |
| `DraftWorker` | Job profile generation | Generation timeout of 120 s. On failure the draft stays manual and editable. |
| `Worker` (task queue) | `parse_resume`, `screen_candidate`, `candidate_email` | Claims a task with a 120 s lease and allows 3 attempts. Only claims tasks for active openings (resume parsing is also allowed in draft). Skips email while dispatch is paused. Cancels tasks whose inputs are no longer current. Results are accepted only with the matching lease token. An email task that dies after dispatch started goes to `reconcile`. |
| `AssessmentWorker` | Transcribe → cleanup → evaluate, per answer | 180 s lease. Backoff of min(60, 3ⁿ) s, failing after 3 tries. Waits while the opening is paused. Cancels the work if the opening is no longer active, the shortlist decision changed, or the criteria changed, but always finishes cleanup of provider storage. |
| SES event poller | Delivery events and inbound replies from SQS | Started only when the SES queue is configured. Duplicate and out-of-order events keep the history consistent. |

### 4.5 Provider adapters

Each external dependency sits behind a small adapter chosen by environment variables, so tests can inject fakes and providers can be swapped.

| Adapter | Active in staging | Alternatives |
| --- | --- | --- |
| `profile_generator.py` | Bedrock Nova Lite | Local labelled-notes parser |
| `resume_model.py` | Bedrock Nova Lite (native PDF/image documents) | Local DOCX and PDF text extraction |
| `screening_model.py` | Bedrock Nova 2 Lite | Local conservative evidence matcher |
| `assessment_ai.py` | `AwsTranscriber` + `BedrockAnswerEvaluator` (Nova 2 Lite) | `LocalWhisperTranscriber` (`backend/whisper_service.py`, faster-whisper on :8036), `HostedWhisperTranscriber` (OpenAI `whisper-1`; the tested keys returned 401) |
| `ses_email.py` | `SESEmail` (send, poll SQS, read and delete S3 MIME, staging recipient allowlist) | — |
| `email_provider.py` | — | `ResendEmail` with signed webhook |

### 4.6 AWS resources (`us-east-1`)

| Resource | Defined in | Purpose |
| --- | --- | --- |
| Bedrock runtime | — (account access) | Converse calls for all four model tasks |
| Amazon Transcribe | — | Speech-to-text, en-US |
| Temporary audio bucket | `staging/assessment-transcribe-stack.yaml` | Private, encrypted; emptied after each job |
| SES configuration set and event destination | `staging/ses-stack.yaml` | Outbound events → SNS outbound topic |
| SNS outbound and inbound topics | `staging/ses-stack.yaml` | Fan events into the queue |
| SQS event queue + dead-letter queue | `staging/ses-stack.yaml` | Encrypted; polled by the app |
| SES receipt rule set and rule | `staging/ses-stack.yaml` | Receives replies for `reply.example.com` |
| S3 inbound bucket | `staging/ses-stack.yaml` | Raw reply MIME under `inbound/` |

DNS for the sending and reply domain is at GoDaddy: three DKIM CNAMEs and an MX record pointing to `inbound-smtp.us-east-1.amazonaws.com`. Credentials come from the existing AWS credential chain; no keys are stored in settings.

## 5. Data model

All state is in one SQLite database. Migrations in `backend/interview_mvp/migrations/` are applied in order on start-up and tracked with `PRAGMA user_version`. The app refuses to run against a newer schema. Foreign keys are enforced.

| Group | Tables | Introduced by |
| --- | --- | --- |
| Identity and access | `staff`, `staff_sessions`, `opening_staff` | 001 |
| Openings and criteria | `openings`, `criteria_versions` | 001, 002 |
| Applications and resumes | `applications`, `documents` (file BLOBs), `resume_batches`, `resume_batch_files`, `resume_profile_versions`, `resume_duplicates` | 001, 003 |
| Screening and decisions | `screening_results`, `decisions` | 001, 004 |
| Email | `communications`, `email_messages`, `email_versions`, `email_sends`, `email_provider_events`, `email_replies`, `erased_email_identifiers` | 001, 005, 007 |
| Workflow and operations | `tasks`, `audit_events`, `release_controls`, `release_control_events`, `model_calls` | 001, 006 |
| Assessments | `assessment_versions`, `assessment_sessions`, `assessment_answers` (audio BLOBs), `assessment_analysis`, `assessment_answer_reviews`, `assessment_finalist_approvals`, `assessment_finalists` | 008, 009, 010 |

**Versioning pattern.** Anything a person approves is versioned, and the approval records the version it covers: criteria, profile revisions, email versions, assessment question versions and finalist snapshots. Downstream work pins those versions, so a later edit can never silently change what was approved.

## 6. State machines

*Diagram page 3.*

**Opening** (`openings.state`): `draft` → `active` on hiring-manager approval of the criteria; `active` ↔ `paused`; any of these → `terminated`, which is final.

**Application stage** (`STAGE_TRANSITIONS` in `workflow.py`):

```
intake → parse_pending → parse_review → ready_to_screen → screening_review → decision_recorded → communication_complete
                      └──── clean parse ────┘
ready_to_screen / screening_review / decision_recorded → parse_review   (reopen, clarification, new evidence)
```

**Task** (`tasks.status`): `queued` → `running` → `succeeded` | `failed` | `cancelled` | `reconcile`. An expired lease returns the task to `queued` unless it was an email already being dispatched, which goes to `reconcile`. Staff can retry a failed task. `reconcile` is resolved only by the operator's `reconcile-email`.

**Email outcome:** approved and queued → accepted by the provider → delivered, bounced, complained or failed. A timeout with an unknown outcome goes to reconciliation.

**Assessment answer** (`assessment_analysis.phase`): `transcribe` → `cleanup` → `evaluate` → `done`. Providers that need no cleanup (Whisper) skip that phase. Status runs separately as `queued` / `running` / `completed` / `failed` / `cancelled`.

## 7. Reliability design

| Risk | How the design handles it |
| --- | --- |
| Two people or workers change the same record | An expected version is checked inside a `BEGIN IMMEDIATE` transaction. Exactly one change wins. |
| Worker crash mid-task | Leases expire and the task is retried up to 3 times. Results from an old lease are rejected. |
| Duplicate email after a timeout | A stable send key is used. An ambiguous outcome goes to `reconcile`, which is never retried automatically. Only confirmed "provider never accepted" errors are retryable. |
| Criteria change while work is queued | Old recommendations are flagged for re-screening. Stale tasks are cancelled at claim time. Unsent notices are held. |
| Model returns bad output | Pydantic schema validation and evidence-reference checks run first. Failures become a retryable review item and are never used. |
| Late, duplicate or out-of-order provider events | Events are stored with provider IDs and applied idempotently. Hashes of erased identifiers suppress events that arrive after erasure. |
| Need to stop all outbound email | A global dispatch pause, set by the operator. Message and reply history are kept. |
| Investigating incidents | The append-only audit log, plus the Operations panel: task status, oldest queued task, approval ages, resumes per hour, model latency and cost, and delivery outcomes. |

## 8. Security and privacy

- **Staff authentication.** Passwords of 12–256 characters are hashed with scrypt. Sessions last 8 hours; the token is stored only as a SHA-256 hash. Accounts are created through the CLI.
- **Authorization.** Access is scoped to each opening. Only staff assigned to an opening can read or change its resumes, decisions, email or audit records. Only the assigned hiring manager can approve criteria, assessment questions and the interview shortlist. Documents and audio download only through authenticated, opening-scoped routes.
- **Browser protections.** Every non-GET request must carry `X-Workflow-Request: 1` (CSRF guard); the signed webhook is the only exception. Responses set CSP, `nosniff`, `no-referrer` and `no-store`. TrustedHost limits hosts to localhost. OpenAPI docs are disabled.
- **Candidate access.** Each candidate gets a private, time-limited token (7 days) for one assessment session, and must give explicit recording consent.
- **Data sent to models.** Screening sends only criteria and selected excerpts, without contact fields. Resume reading does send the full document to Bedrock; setting `INTERVIEW_RESUME_MODEL_ID` authorizes that. Routine telemetry excludes candidate content. The read-only check found no Bedrock invocation logging configured in `us-east-1`.
- **Staging email safety.** SES is in sandbox mode (200 messages a day, 1 per second). The app also enforces an exact recipient allowlist (`INTERVIEW_SES_ALLOWED_RECIPIENTS`).
- **Erasure** (`privacy.py`, `erase-candidate --confirm <id>`). The operator's command deletes files, profiles, communications, audio, assessment data and identifying audit content for the application and any confirmed linked duplicates. It also deletes provider copies, such as the S3 reply objects. Minimal non-identifying history is kept. The command refuses to run while work is running, while a send is unreconciled, or while temporary transcription storage has not been cleaned up. It rolls back if provider deletion fails.

## 9. AI models and cost

| Task | Model | Price (USD per million tokens, input / output) |
| --- | --- | --- |
| Job intake | `us.amazon.nova-lite-v1:0` | $0.06 / $0.24 |
| Resume processing | `us.amazon.nova-lite-v1:0` | $0.06 / $0.24 |
| Screening | `us.amazon.nova-2-lite-v1:0` | $0.30 / $2.50 |
| Assessment answer evaluation | `us.amazon.nova-2-lite-v1:0` | $0.30 / $2.50 |

A live synthetic run of the two-model workflow made seven model calls for an estimated $0.0024. Cost estimates in the Operations panel use `INTERVIEW_MODEL_PRICING_JSON`.

## 10. Configuration

| Area | Environment variables |
| --- | --- |
| Models | `INTERVIEW_BEDROCK_MODEL_ID`, `INTERVIEW_RESUME_MODEL_ID`, `INTERVIEW_SCREENING_MODEL_ID`, `INTERVIEW_ASSESSMENT_MODEL_ID`, `INTERVIEW_AGENT_MODEL_ID`, `INTERVIEW_AGENT_MODELS`, `INTERVIEW_MODEL_PRICING_JSON`, `AWS_REGION` |
| Transcription | `INTERVIEW_ASSESSMENT_TRANSCRIBER` (`aws`, `whisper` or `whisper-api`), `INTERVIEW_ASSESSMENT_TRANSCRIBE_BUCKET`, `INTERVIEW_ASSESSMENT_TRANSCRIBE_REGION`, `INTERVIEW_ASSESSMENT_LANGUAGE`, `INTERVIEW_WHISPER_URL`, `INTERVIEW_WHISPER_SERVICE_TOKEN`, `INTERVIEW_WHISPER_MODEL`, `INTERVIEW_WHISPER_LANGUAGE`, `INTERVIEW_WHISPER_PORT`, `OPENAI_API_KEY` |
| Email (SES) | `INTERVIEW_EMAIL_PROVIDER`, `INTERVIEW_EMAIL_FROM`, `INTERVIEW_EMAIL_REPLY_DOMAIN`, `INTERVIEW_SES_REGION`, `INTERVIEW_SES_CONFIGURATION_SET`, `INTERVIEW_SES_QUEUE_URL`, `INTERVIEW_SES_OUTBOUND_TOPIC`, `INTERVIEW_SES_INBOUND_TOPIC`, `INTERVIEW_SES_INBOUND_BUCKET`, `INTERVIEW_SES_INBOUND_PREFIX`, `INTERVIEW_SES_ALLOWED_RECIPIENTS` |
| Email (Resend) | `INTERVIEW_EMAIL_RESEND_KEY`, `INTERVIEW_EMAIL_WEBHOOK_SECRET` |

Staging values live in the Git-ignored `.local/staging/settings.json`. The template is `staging/settings.example.json`. `staging/Start-Staging.ps1` starts the staging server, and `staging/Configure-Ses.ps1` sets up SES.

## 11. Testing and current status

- **Tests:** `tests/test_m1.py`–`test_m6.py`, `test_privacy.py`, `test_ses.py`, `test_audio_assessment.py` and `test_assessment_analysis.py`. Run them with `python -m pytest -q tests`. According to the handoff, the latest full run passed 50 tests.
- **Verified live with synthetic data:** Bedrock document reading and screening; an SES send to the AWS bounce simulator, with the `sent` and `bounced` events received through SQS; and a full audio-assessment run (eight spoken answers, four candidates, ranking and approval) with every Transcribe job and temporary object cleaned up.
- **Still open (M6 release gate):**
  - The controlled inbox identity must be verified before real-inbox delivery, reply matching and live S3 erasure can be tested.
  - A representative recruiting evaluation, a manual baseline and pilot thresholds are needed.
  - Product, QA and recruiting sign-off.
  - CEO calendar integration.

## 12. Design limits to address before a wider pilot

These are observations from the current design, not decisions that have been made.

- **Single process, loopback only.** The server binds to `127.0.0.1` and the workers share its process, so a shared pilot needs a hosted deployment with HTTPS. HTTPS is also required for remote microphone access.
- **SQLite with BLOB storage.** This is simple and transactional, and fine for a pilot. Resumes and audio inside the database grow it quickly, however, and one file limits write concurrency and backup options. Moving files to private object storage would be the natural next step.
- **Local staff accounts.** These are created through the CLI. A pilot needs a confirmed identity model, such as single sign-on or the existing workspace's authentication.
- **Polling workers.** Fine at pilot volume. A higher volume would justify a real queue or separate worker processes.
- **SES sandbox.** Production sending needs SES production access, and the recipient allowlist must be removed deliberately.
