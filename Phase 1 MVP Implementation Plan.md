# Phase 1 implementation plan — Agentic Interview Management System

**Status** — Proposed engineering plan  
**Product baseline** — [Agentic Interview Management System PRD](../docs/agentic-interview-management-prd.md)  
**Scope** — Phase 1 MVP, FR-01 through FR-05  
**Audience** — Product, recruiting operations, engineering, and QA

## 1. Pilot outcome and scope

A hiring manager turns a job request into approved screening criteria. A recruiter imports a mixed batch of resumes, checks uncertain or duplicate profiles, and reviews evidence-backed screening recommendations. The recruiter approves or overrides each candidate disposition. The system sends the corresponding approved email and reports what happened. Throughout the flow, staff can see the current stage, pending actions, previous decisions, and failures that need attention.

Phase 1 covers job intake, resume parsing, screening, recruiter approvals, shortlist and rejection emails, clarification requests, replies, and workflow operations. A shortlist means the candidate passed **initial screening**. Assessments, voice recording, interview shortlisting, calendars, and hiring decisions belong to later phases. The proposed pilot uses one email provider and one model deployment behind replaceable interfaces. Multiple openings and role-based access are required from the start.

## 2. Proposed architecture and workspace fit

Keep the five logical agents within one modular backend, consistent with the PRD’s FastAPI and LangGraph recommendation. The API handles authenticated commands and queries. A background worker runs parsing, model calls, and email dispatch. LangGraph can coordinate agent steps and resume work. Persisted recruitment records govern access, approvals, workflow transitions, and external side effects. Each model task uses versioned instructions and a validated input and output schema. Candidate documents and replies enter as data, and model outputs have no authority to approve a decision, alter state directly, or send email.

| Area | Observed in the workspace | Phase 1 work |
| --- | --- | --- |
| API, data, UI | The workspace includes FastAPI routes, SQLAlchemy sessions, Alembic configuration, and a React/Vite frontend. | Decide where recruiting lives at M0. If hosted in the existing app, use a dedicated recruiting route and data boundary. Verify migration and UI integration against the existing app. |
| Identity and authorization | The backend has staff authentication and a BuilderOS workspace membership check. | Verify whether that identity boundary applies to recruiting. Enforce recruiter and hiring manager permissions and opening-level access on API, worker, and document-download paths. |
| Models | The existing backend includes a Bedrock client used by product tools. | Evaluate reuse after confirming model access, data-handling settings, cost and latency, and schema validation. Use controlled fixtures first. |
| Resume handling | The existing PDF helper validates PDFs and can encode them. | Add a dedicated ingestion path for PDF, DOCX, and agreed image formats. Pass PDFs and images directly to the configured document-capable model and preserve page or section evidence references. |
| Workflow and messaging | The above components provide API and data building blocks. | Plan recruitment workflow persistence, job execution, storage, provider adapters, email reconciliation, and audit as Phase 1 work. Validate choices in staging before the pilot. |

Workspace references — [API entry point](../backend/main.py), [database sessions](../backend/database.py), [workspace membership](../backend/builder_dependencies.py), [PDF helper](../backend/services/pdf_service.py), [model integration example](../backend/services/builder_llm.py), [frontend dependencies](../frontend/package.json).

### Agent contracts

| Agent | Inputs and outputs | Application control |
| --- | --- | --- |
| 01 — Orchestrator | Opening and application state, task results, and human commands → eligible tasks, pending actions, and execution history. | Validates transitions and the current revision, enforces approvals, manages retries, and blocks dispatch for paused or terminated work. |
| 02 — Job requirements | Free-text intake, role notes, and manager answers → a structured draft and clarification questions. | Validates criteria and weights, saves revisions, and activates a version only on hiring manager approval. |
| 03 — Resume parsing | Validated file, native document model output, or locally extracted text → candidate fields, evidence locations, ambiguity flags, and duplicate signals. | Protects file access, records per-file outcomes, and versions recruiter corrections. |
| 04 — Candidate screening | Approved criteria version and candidate profile revision → criterion findings with evidence and reasons. | Calculates score and coverage, applies review rules, and records a recommendation for a recruiter to decide. |
| 05 — Candidate communication | Approved decision, recipient, and template → proposed subject and body. Inbound reply → thread association and suggested next action. | Validates recipient, decision, and message version, sends via the worker, and records provider status and replies. |

### Records, state changes, and concurrency

| Record group | What to persist |
| --- | --- |
| Opening and requirements | Opening ID, access scope, assigned staff, lifecycle state, draft and approved criteria versions, approval actor and time. |
| Batch and candidate application | Batch ID and counts, per-file status, protected document reference, candidate identity and contact details, application per opening, profile revisions, evidence spans, and duplicate review outcome. |
| Screening and decision | Criteria and profile versions, model and instruction versions, per-criterion evidence and outcome, score and coverage, recommendation, and the human decision or override. |
| Tasks, notifications, and audit | Task identity, status, attempts and failure reason, approval and change events, rendered email version, intended recipient, send identity, provider message ID, delivery updates, and conversation history. |

- Track opening lifecycle separately from candidate progress. Example opening states are draft, awaiting approval, active, paused, and terminated. Candidate stages cover intake, parse review or ready to screen, screening review, recruiter decision, and communication. Parse failures, delivery failures, and clarification requests have visible owners and recovery actions.
- Pause prevents new work and unsent dispatches for the affected opening. Work already handed to an external provider may complete and must be reconciled. Show these in-flight actions before a recruiter confirms pause or termination. Resume rechecks prerequisites. Termination cancels pending work and retains decision history under the data policy.
- Approvals bind to a specific version. A new approved job version or corrected profile marks affected recommendations and queued notices stale before they can be used. Previously sent notices remain in history and require explicit recruiter review if the decision changes. Unapproved job drafts leave the active version in effect.
- Use a state version or equivalent database concurrency check when applying staff commands and worker results. Persist an approved state change and its queued work together. Make retries reuse the original operation ID and skip completed work.
- Use a durable email queue record tied to the approved disposition, recipient, and message version. If a provider times out after it may have accepted a message, reconcile the outcome by provider reference where possible. Hold unresolved outcomes for human review so retries cannot silently resend the same notice.

## 3. Milestones and dependencies

| Milestone | Proposed owners | Depends on | Gate |
| --- | --- | --- | --- |
| M0 — Pilot and integration decisions | Product, recruiting lead, engineering lead | PRD and access to workspace | Pilot role, access model, provider requirements, launch gates, and evaluation fixtures agreed. |
| M1 — Workflow and access foundation | Backend and frontend | M0 access and data boundary | Staff can manage two openings independently, enforce permissions, and recover queued work. |
| M2 — Job intake and approval | Backend, frontend, hiring manager | M1 identity and workflow state, model contract | An approved versioned hiring profile becomes the reference for screening. |
| M3 — Resume intake and verification | Backend, frontend, QA | M1 identity and storage, document model, and mixed-format fixtures | A mixed-format batch reaches a reviewable state, with errors and potential duplicates visible. |
| M4 — Screening and recruiter review | Backend, frontend, recruiting lead | M2 approved criteria, M3 verified profiles, pilot scoring policy | Recommendations cite valid evidence and only recruiters can approve or override candidate dispositions. |
| M5 — Candidate email and replies | Backend, frontend, recruiting operations | M1 queue, M4 approval contract, email sandbox and credentials | Only authorized notices leave the system, and outcomes and replies reach the correct case. |
| M6 — End-to-end validation and pilot | QA, engineering, recruiting lead | M1–M5, staging providers, agreed pilot policy | End-to-end and recovery checks pass. Pilot owners review the evidence and decide whether to launch. |

M2 and M3 can proceed in parallel after M1. M5 provider setup, template review, and adapter work can run alongside them using approval and event fixtures. The email approval boundary and end-to-end communication tests depend on M4. Start provider access and fixture collection in M0 to avoid putting them on the critical path late.

### M0 — Set pilot boundaries and dependencies

- Name the pilot hiring manager, recruiter, and engineering support owner. Choose the role, application volume, benchmark cases, and how to measure the manual baseline.
- Decide whether to integrate with the existing app or use a separate deployment. Confirm staff identity and opening access, staging database and private document storage, and permitted resume retention, deletion, and model access.
- Select supported image formats, upload and document model limits, and a labeled dataset that includes text PDFs, DOCX files, scanned resumes, low-quality scans, duplicates, missing information, and comparable candidates with different resume wording.
- Choose the pilot screening weights, mandatory criteria, threshold and coverage rules, and override permissions. Select a mail provider that can support sending, status reconciliation, and inbound replies, or agree on a paired inbound connector. Verify access to a test sender and controlled inboxes.

**Acceptance criteria**

- **AC-0.1** Product and recruiting record the pilot cohort, permission matrix, scoring policy, template approvers, and proposed exit thresholds. Engineering records owners and dates for any unresolved provider access.
- **AC-0.2** QA has approved fixtures, expected dispositions and evidence examples, a baseline collection method, and a test environment that uses synthetic or approved data and controlled email recipients.

### M1 — Build workflow, storage, and staff access

- Create database migrations for openings, access assignments, versions, applications, decisions, task execution, communication records, and audit. Establish private document storage and opening-scoped access.
- Implement task routing and recovery, command authorization, state guards, and append-only activity events. Put model and email calls behind worker interfaces.
- Add an opening dashboard with counts by stage, pending actions, failed tasks, and pause, resume, and terminate controls. Add an application view with its current status, recent decisions, and exceptions.

**Acceptance criteria**

- **AC-1.1** With two active openings, pausing one blocks its next task and any unsent email dispatch while the other continues. Resuming progresses only eligible work. Termination cancels queued work, while any provider action already underway remains visible for reconciliation.
- **AC-1.2** A staff member without access to an opening cannot read its resumes, lists, decisions, or audit records or mutate any of them. A recruiter cannot approve a job profile unless assigned hiring manager authority for that opening.
- **AC-1.3** A worker restart or two concurrent update attempts produce one recorded state transition. The UI shows the candidate stage, pending action, and retry outcome. A recorded human change includes actor, timestamp, justification, and previous and updated values.

### M2 — Deliver job intake and hiring manager approval

- Build intake and editing views for the role summary, responsibilities, mandatory and preferred requirements, competencies, relevant experience, availability, and proposed weights.
- Implement structured job-profile generation and clarification questions. Validate missing or conflicting criteria and scoring configuration. Allow a hiring manager to complete or edit the structured draft when the model is unavailable.
- Approve an immutable criteria version. Show the active version on the opening and send a version-change event to screening so affected pending work can be rechecked.

**Acceptance criteria**

- **AC-2.1** An ambiguous job request produces editable draft criteria and concrete clarification questions. The hiring manager can resolve them and approve a valid profile. A failed model response leaves the draft editable and records the error.
- **AC-2.2** The API refuses screening against a draft or invalid weight configuration. After approval, the first screening run references the approved version. Editing a draft leaves that version intact.
- **AC-2.3** When a replacement version is approved, affected pending recommendations are marked for re-screening. Existing decisions and prior audit history remain reviewable, and stale queued notices are held for a new authorized decision where applicable.

### M3 — Deliver bulk resume intake and verification

- Build individual and multi-file uploads with per-file validation, asynchronous processing, and partial-batch status. Use native PDF and image inputs with the configured document-capable language model. Support local text PDFs and DOCX as well. Preserve page numbers or section and paragraph references.
- Normalize contact information, education, experience and internships, skills, projects, and certifications. Compute relevant experience from evidenced roles and dates using a consistent overlap rule. Flag ambiguous dates and missing details.
- Use file hashes to catch exact duplicates and contact or identity signals to flag likely duplicates. Let recruiters link, keep separate, or dismiss a flag with a recorded rationale. Surface parsing and processing errors with a retry action.

**Acceptance criteria**

- **AC-3.1** A mixed batch containing a valid text PDF, DOCX, image or scanned PDF, and corrupt file returns a per-file outcome. Valid files progress, and retrying a failed file leaves successful imports intact.
- **AC-3.2** Reviewers can inspect original evidence for extracted fields, correct a field, and see the new profile revision. Uncertain values remain flagged until reviewed, and the relevant experience result does not double-count overlapping periods.
- **AC-3.3** A duplicate upload flags the application for review without silently merging people or sending another notice. Resumes remain private to staff with access to the relevant opening.

### M4 — Deliver evidence-backed screening and recruiter approval

- Compare profiles with approved criteria. Return each criterion as **met**, **partially met**, **demonstrated gap**, or **insufficient evidence**, with a linked excerpt and rationale where appropriate. Keep mandatory and preferred findings distinct.
- Apply deterministic scoring and coverage rules agreed at M0. A proposed approach is to report a numeric score over assessable criteria alongside the share of configured weight supported by usable evidence. Route low coverage, unresolved uncertainty, or missing evidence on a mandatory criterion to manual review. A rejection recommendation requires documented job-relevant evidence under the approved policy.
- Give recruiters a review queue with recommendation, score, evidence coverage, unknowns, and document references. Allow approval, clarification, or an override with rationale. Preserve the recommendation and store the human disposition separately.
- Evaluate on the labeled dataset. Exclude contact details and irrelevant personal characteristics from scoring inputs where practical. Use paired examples to verify that irrelevant changes, such as names in otherwise equivalent fixtures, do not change the disposition or score.

**Acceptance criteria**

- **AC-4.1** A fixture with missing proof of a mandatory qualification enters manual review. A separate fixture with clear evidence of a demonstrated gap shows that gap with a verifiable citation and follows the approved job policy.
- **AC-4.2** Given the same validated criterion findings and scoring configuration, repeated calculations yield the same score and coverage. Malformed model output or an invalid evidence reference produces a recoverable review item.
- **AC-4.3** A recruiter can approve, request clarification, or override a recommendation with a recorded rationale. A stale or unauthorized approval is rejected. A recommendation alone generates no disposition notice.
- **AC-4.4** QA and recruiting review the labeled results for citation validity, agreement by disposition, missing-evidence handling, and consistency across paired fixtures. Any failures that breach the agreed pilot thresholds are resolved before launch.

### M5 — Deliver candidate email and reply handling

- Create approved templates for initial shortlist, rejection, clarification, and routine acknowledgments. Support personalization and recruiter edits. The send authorization references the exact recipient and message version. Changing either before dispatch requires renewed authorization.
- Add a provider adapter for sending, delivery and bounce events or polling, and inbound replies. Process repeated or out-of-order events without losing status history. Label provider acceptance separately from confirmed delivery. Link replies by verified thread metadata and send unmatched replies to a recruiter queue.
- Show message previews, delivery history, and candidate replies on the application. Route exceptions to recruiters. Routine replies may receive a template-based draft for recruiter review during the pilot.

**Acceptance criteria**

- **AC-5.1** In a controlled inbox, an authorized shortlist or rejection produces the approved email and records the disposition, message version, recipient, and provider reference. Missing or stale approval, a changed recipient, or a held opening prevents dispatch.
- **AC-5.2** Retry after a known transient failure eventually sends one email. A simulated timeout after provider acceptance enters reconciliation and is not automatically resent. Duplicate and late provider events preserve the correct message history.
- **AC-5.3** Provider-accepted, delivered, bounced, failed, and unknown outcomes are distinguishable when supported by provider evidence. A reply is shown in the correct case or enters the unmatched-reply queue. A recruiter can handle an exceptional query manually.

### M6 — Verify release and run a limited pilot

- Run the full workflow in staging with separate recruiter and hiring manager accounts, two openings, a representative mixed batch, reviewed dispositions, and controlled candidate inboxes. Verify real provider behavior alongside deterministic integration tests.
- Exercise pause and resume, version changes, document reading failures, model failures, worker restarts, duplicate submissions, stale approval attempts, provider timeouts, and bounces. Validate data access and deletion using the agreed pilot policies.
- Give recruiting an operating guide for approvals, correction, retries, reply routing, and pausing outbound email. Publish an operations view for failed tasks, stalled approvals, parsing throughput, model latency and cost, and email status. Exclude candidate content from routine telemetry.

**Acceptance criteria**

- **AC-6.1** Every FR-01–FR-05 scenario in the release matrix below passes. The staging run verifies native document reading, model, and email providers with controlled inputs. Simulated tests are recorded separately from provider results.
- **AC-6.2** Test runs record zero unauthorized resume-access successes, zero unapproved disposition sends, and zero duplicate messages across the tested retry paths. Every tested approval and override has an audit record.
- **AC-6.3** Recruiting can run the full workflow and recover common failures using the operating guide. The support owner can pause dispatch while keeping the history needed to reconcile existing sends. Product, QA, and recruiting sign off on the agreed pilot thresholds and unresolved risks.

## 4. Release verification matrix

| PRD requirement | Scenarios to demonstrate | Evidence to retain |
| --- | --- | --- |
| FR-01 — Orchestration | AC-1.1–1.3, AC-6.2. Concurrent openings, access boundaries, state recovery, and complete audit. | Authorization test results, task history, and audit records. |
| FR-02 — Job requirements | AC-2.1–2.3. Clarification, authorized approval, and safe version change. | Approved version records and a screening run linked to each tested version. |
| FR-03 — Resume parsing | AC-3.1–3.3. Mixed batch, partial failure, source evidence, correction, and duplicate review. | Fixture manifest, batch report, profile revisions, and duplicate outcome. |
| FR-04 — Screening | AC-4.1–4.4. Evidence quality, deterministic scoring, unknowns, review and overrides, and paired-fixture consistency. | Scoring test results, reviewed sample, and approval audit trail. |
| FR-05 — Communication | AC-5.1–5.3, AC-6.2. Approval-bound sending, retries, reconciliation, delivery, and inbox handling. | Controlled mailbox evidence, provider event history, and outbound authorization records. |

## 5. Pilot measures and decisions

| Measure | How to collect it |
| --- | --- |
| Recruiter effort | Compare median active recruiter minutes per batch with equivalent manual batches. Include corrections, review, and communications. Report batch size and sample count. |
| Time to approved screening shortlist | Measure elapsed time from batch receipt to hiring team completion of shortlist approval. Record approval wait time so processing delays can be investigated separately. |
| Screening quality | Compare recommendations with independently reviewed dispositions and correct source citations. Report disagreement, override reasons, and cases routed to review for insufficient evidence. |
| Reliability | Report uploads by format, parsing failures and recoveries, work queue age, model latency and cost, provider acceptance and confirmed delivery, and inbound reply routing exceptions. |

The M0 owners must settle the pilot cohort, hosting boundary, retry and upload limits, model and email providers, permitted data handling, and scoring thresholds. Use the manual baseline and labeled fixture run to set improvement and quality targets. Treat zero unauthorized sends, zero duplicate sends in tested retry paths, and complete approval audit coverage as proposed release gates. Pilot exit requires a documented decision to expand, iterate, or pause based on the observed results.
