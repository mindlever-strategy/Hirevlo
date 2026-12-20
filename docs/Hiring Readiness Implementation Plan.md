# Interview Management System — Hiring readiness implementation plan

**Decision at the December 19, 2026 review** — Continue with synthetic rehearsals. Real hiring requires a release decision after the workflow, candidate experience, infrastructure, email and recruiting checks below. A campus drive also requires M9 and a capacity rehearsal on the intended host.

The first engineering task is to capture the six observed failures as regression tests. The most consequential one lets a staff member mark a candidate as selected without a completed assessment. Fixing it requires separating completion of a round from the authority to hire.

**Implementation update, December 19, 2026.** Milestones 0 and 1 have progressed through the six reproduced workflow corrections, clean dependency installation, migration and recovery checks, and regression verification. See the [Milestones 0–1 verification evidence](Hiring%20Readiness%20Milestones%200-1%20Verification.md) for completed checks, the source fingerprint and remaining decisions.

## 1. Delivery sequence

The numbers below order the work in this plan. Existing project names M6, M7, M8 and M9 retain their original meanings. **P0** blocks the proposed pilot, **P1** blocks the specified expansion, and **P2** is an enhancement. Owners are proposed roles. Check off an item only when its evidence has been reviewed.

| Milestone | Priority and scope | Lead | Depends on | Exit evidence |
| --- | --- | --- | --- | --- |
| 0. Establish the release baseline | P0 | Engineering and QA | Start now | Reproducible build, six failing scenarios, migration rehearsal and agreed pilot scope |
| 1. Protect progression and approvals | P0 | Backend | 0 | All six regressions pass, including races and legacy cases |
| 2. Complete candidate access and recovery | P0 · finish M8 | Product, frontend and backend | 1 for integration | Device matrix, identity checks and interruption recovery |
| 3. Complete interviews and hiring decisions | P0 | Recruiting and engineering | 1, plus 2 for identity | Full decision and notification history for every outcome |
| 4. Prepare the hosted environment and data controls | P0 | Operations and privacy owner | 0 for preparation, hosting approval for deployment | HTTPS rehearsal, access review, restore and erasure evidence |
| 5. Qualify email and provider operations | P0 · M6 provider checks | Operations and QA | 0 for controlled inbox work, 2–4 for hosted verification | Matched reply, verified deletion and reliable candidate messages |
| 6. Validate scoring and recruiting quality | P0 · M6 quality checks | Hiring manager and recruiting | 0 for fixture design, 1–3 for final comparison | Signed scoring policy, independent evaluation and manual baseline |
| 7. Rehearse, authorize and run a supervised pilot | P0 · close M6 before inviting candidates | Product and QA | 1–6 | Go/no-go record, pilot results and expansion decision |
| 8. Deliver campus recruitment | P1 · M9, mandatory for campus | Recruiting and engineering | 1–3 and 5 contracts | Bulk eligibility, invitations, reminders and cohort results |
| 9. Qualify campus capacity | P1 · mandatory for campus | Operations and QA | 4–6 and 8, plus 7 before real expansion | Measured capacity, incident rehearsal and campus sign-off |
| 10. Extend the product | P2 | Product | Pilot evidence and specific use case | Acceptance test for each enabled capability |

**Parallel work.** Start provider paperwork, fixture selection, privacy review and deployment design during milestone 0. Run milestones 2 and 3 in parallel after the progression rules settle. M9 development can use synthetic students while the supervised pilot is being prepared. Hosting and the controlled-inbox follow-up were previously deferred. Schedule those external actions with the owner when the project moves beyond local development.

**Proposed pilot.** Use one opening, one recruiter, a separate hiring manager, a named support contact and 10–20 consenting applicants. A generalist opening is the smallest rehearsal of the existing resume path. Campus remains the first expansion target. If the first real opening is campus-based, complete milestones 8 and 9 before the live portion of milestone 7. Use an internal rehearsal in place of the earlier generalist pilot and make one combined release decision.

### Evidence baseline

- **Verified in the review** — 105 existing tests passed, 10 JavaScript files passed syntax checks and schema 15 passed SQLite integrity and foreign-key checks. The extra API scenarios below used isolated synthetic databases. They exposed gaps outside the passing suite.
- **Staging** — Six openings and eleven applications were present. The inspected database had zero assessment sessions, round sessions, bookings and identity captures. Earlier synthetic audio evidence came from a separate demonstration. The current application serves locally through the [CLI](../backend/interview_mvp/__main__.py).
- **Provider evidence** — Controlled SES delivery and bounce passed. The reply arrived from a different sender at the wrong alias and remained unmatched. At review, outbound dispatch was paused and SES in us-east-1 had sandbox limits of 200 recipients per day and one per second. Recheck account state before release.
- **Unverified** — Host disk encryption, real-device M8 behavior, representative scoring quality, Bedrock throughput and Transcribe concurrency. The observed Transcribe start rate of 25 requests per second measures job submission only.

## 2. Milestone 0 — Establish the release baseline

- [ ] **Engineering** — Inventory the untracked project and establish a reviewed source-control baseline. Include frontend, backend, CLI compatibility package, migrations, staging templates, dependency locks and tests. Exclude credentials, local databases, outbox files, recordings, backups and candidate material. Record the release commit and dependency versions.
- [x] **QA** — Install the hash-pinned dependencies in a clean environment for the target OS. Run the existing pytest suite with temporary databases and fake providers, check every frontend script and smoke-test the staff, assessment, written-round and booking pages. Save the test report against the source fingerprint until the repository baseline is established.
- [x] **Backend** — Add the six milestone 1 cases to the regression suite. Confirm each fails for the observed reason before changing behavior. Record the initial and final status, persisted records, audit events, messages and slot ownership.
- [x] **Operations** — Rehearse migration on an isolated copy with synthetic in-flight work. Test a fresh database, a pre-M7 fixture and schema 15. Record row counts, links between records, integrity checks and restore time. Use consecutive migrations after 015, assigned in merge order. Preserve published content and existing approval evidence.
- [ ] **Product and recruiting** — Record the role, participant cap, round sequence, named decision makers, permitted data, support hours, accommodation route, assessment window, quality targets and release owner. Set response deadlines for blocked candidates, uncertain sends and disputed scores.

**Exit test.** A second engineer can reproduce the build and six failures from the recorded revision, restore the test database and run the suite with outbound delivery isolated.

## 3. Milestone 1 — Protect progression and approvals

Implement the rules in the service methods used by the API and workers. Derive candidate progress using the existing plan records. Keep authorization, version checks, writes, audit history and any queued notifications in one database transaction. The dashboard should explain which requirement is outstanding.

| Case reproduced in the audit | Implementation | Required regression result |
| --- | --- | --- |
| 1. A recruiter advanced an unstarted written test as the final round and the system returned `selected`. | In [plans.py](../backend/interview_mvp/plans.py) and [rounds.py](../backend/interview_mvp/rounds.py), require published content, a submitted or legitimately timed-out attempt and all required marks. Require evidence for manual steps and complete ratings for published scorecards. Separate a round outcome from final hiring authority. | A normal advance with missing work returns a conflict. No decision, selection or mail is created. A completed round enters final review. Declines, withdrawals and approved exceptions retain distinct reasons. |
| 2. A confirmed interview booking left the plan unlocked. Replacing the plan caused the old link to return HTTP 500. | Extend `_later_round_activity` to cover booking links, reservations and active invitations. Define safe handling of unused slots. Make `reached` handle retired round IDs and make [scheduling.py](../backend/interview_mvp/scheduling.py) return a controlled expired-link response. | Replacement after booking is blocked and the booking remains usable. A previously retired link returns a safe 404 or 410. Race plan approval against booking. Only one consistent outcome commits. |
| 3. Untimed photo mode allowed submission, a consistent review and finalist approval with zero images. | Apply the effective session mode independently of preparation time. In [assessment.py](../backend/interview_mvp/assessment.py) and [identity.py](../backend/interview_mvp/identity.py), require consent, ID and selfie before answers and recheck at submission, review and approval. Route missing answer stills to a documented recovery path. | Test timed and untimed sessions, missing or invalid images, partial capture, retry and approved accommodation. Zero photos cannot produce a consistent photo review. |
| 4. Live selection succeeded without the required identity confirmation. | Check the assigned reviewer, the correct application, live round and relevant photo session when recording confirmation. Enforce the check before advancement and again at final approval. | A missing, stale or wrong-round confirmation blocks advancement. A valid confirmation works once. A documented accommodation follows its approved alternative. |
| 5. Republishing voice questions moved a selected candidate back into the voice round. | Bind progression to the candidate’s assigned assessment and approved result. Initially block publication that would displace active or completed work. Use an explicit reassessment with a new attempt and a link to the prior decision. | Drafting and publishing revisions preserve completed outcomes, evidence and bookings. Reassessment affects only authorized candidates. Test two voice rounds and a legacy question set. |
| 6. A changed score left a stale shortlist in effect. Replacing it invalidated a booking link while keeping the slot occupied. | In [assessment_analysis.py](../backend/interview_mvp/assessment_analysis.py), extend `_started_after` to include non-voice sessions, bookings and invitations. Check approval freshness before new actions. Require explicit resolution of affected commitments before replacement. | Stale evidence suspends further advancement and sending. Existing appointments stay visible until resolved. Approved cancellation releases the slot, revokes the link and creates one notification for review. Replaying the command has no additional effect. |

### Cross-round rules and existing records

- [ ] Preserve recruiter control over screening and manager approval of voice shortlists. All approved knock-out rules passing may advance a candidate. A missed rule requires review. A final knock-out pass must also enter final review.
- [ ] Use expected revisions when changing criteria, marks, weights or shortlists. Record previous and new values. Distinguish a later candidate entering the pool from a correction that affects an approved result. Show affected people before a change commits.
- [ ] Recheck eligibility at link access, booking, invitation approval, worker dispatch and final decision. Cover pause, termination, duplicate resolution, rescreening and role revocation. Preserve read-only receipts according to the approved access policy.
- [ ] Produce a read-only report of historical selections lacking evidence, retired sessions, stale approvals and reserved slots without eligible owners. Queue exceptions for named staff. Preserve original records and require a reason for each resolution.

**Exit evidence.** Extend [hiring plan tests](../tests/test_hiring_plans.py), [round tests](../tests/test_round_types.py), [identity tests](../tests/test_identity.py), [analysis tests](../tests/test_assessment_analysis.py) and [booking tests](../tests/test_phase_c.py). All six cases must pass through normal API entry points. Check simultaneous staff changes, duplicate submissions, cross-opening access and retries after a simulated interruption.

## 4. Milestone 2 — Complete candidate access and recovery

**Owners** — Frontend, backend and QA, with recruiting responsible for exceptions. Extend [candidate.js](../frontend/candidate.js), [round.js](../frontend/round.js), [book.js](../frontend/book.js), [interview-journey.js](../frontend/interview-journey.js), [api.py](../backend/interview_mvp/api.py) and the identity services.

- [ ] **Access.** Apply verified browser access to sensitive written, assignment and booking actions. Bind the verification to the candidate, purpose and link. Revoke it when a link is replaced. Preserve existing link-only sessions under an explicit transition policy. Test shared lab networks, forwarded links, expired codes, multiple tabs and device changes.
- [ ] **Capture.** Test the devices before starting a timer. Validate decodable images, audio formats and actual recording duration on the server. Associate stills with the correct recording attempt. Track upload acknowledgments and retry failures. Allow short answers and technical problems to enter review without an automatic integrity penalty.
- [x] **Recovery.** Give each save a stable attempt identifier. Reconcile a lost response against the server before consuming another attempt. Display saved, uploading, failed and submitted states. Resume from the last confirmed save. Preserve server deadlines across refreshes and provide reasoned, audited extensions or replacement attempts after technical failure.
- [x] **Candidate status.** Show the current action, deadline and time zone, submission receipt, booked appointment, cancellation or change options, and a monitored support contact. Keep internal scores, rubrics, reviewer notes and other candidates private.
- [ ] **Accessibility.** Verify keyboard navigation, labels, screen-reader feedback and timer warnings. Provide a documented email-code accommodation for camera restrictions and an equivalent human-reviewed alternative for candidates unable to record audio. Record who approved the alternative and how it will be assessed.
- [x] **Staff review.** Show missing captures, tab changes, speaker flags, low confidence and reviewer history. Keep human photo comparison. Flagged work requires a documented outcome. Show opening age and the identity-image expiry date after closure. *(Staff screens verified in a browser on 2026-12-20; photo comparison is from M8.)*

**Exit test.** On desktop Chrome, Edge and Safari, Android Chrome and iPhone Safari, run the enabled flows with real devices and consenting testers using mock IDs. Include denied permissions, a dropped connection, an interrupted upload, a timed-out question, session expiry, resumption and staff playback. Record browser and OS versions, pass/fail, support route and unresolved defects. Every supported path must end in a saved receipt or a recoverable state with a responsible person.

## 5. Milestone 3 — Complete interviews and hiring decisions

**Owners** — Recruiting defines permissions and outcomes. Engineering implements the controls in [workflow.py](../backend/interview_mvp/workflow.py), [plans.py](../backend/interview_mvp/plans.py), [scheduling.py](../backend/interview_mvp/scheduling.py), [candidate_email.py](../backend/interview_mvp/candidate_email.py), [dashboard.js](../frontend/dashboard.js) and [round-work.js](../frontend/round-work.js).

### 3A. Interview ownership and scheduling

- [x] Bind interviewers to staff accounts and assigned rounds. Retain legacy display names for history. Allow assigned interviewers to manage availability and submit their own feedback. Test least-privilege access across openings, especially evidence, identity photos and exports.
- [x] Give interviewers a briefing with relevant experience, earlier evidence, unresolved concerns, approved questions and scorecard. Store individual feedback, submission time and revision history. Show differences between panel members to the hiring manager.
- [x] Check availability by interviewer across openings, including buffers, blocked dates, time zones and the two-hour change cutoff. Revalidate in the booking transaction. Offer only bookable slots and require interviewer confirmation. Expire unconfirmed holds and release them safely.
- [x] Support booking, rescheduling, cancellation and no-show recovery. Retain downloadable calendar files and manually supplied meeting links for the pilot. Assign a coordinator to check external calendars and record confirmation. Queue changes for both parties and show delivery failures. *(External calendar check is recorded by the coordinator; no automatic calendar sync.)*

### 3B. Final decisions and closure

- [x] Add a versioned final decision record referencing the plan, scoring policy, evidence snapshot, reviewer, timestamp, rationale and prior decision. Use a dedicated manager-only approval action. A completed plan is ready for review. Preserve historical selections and distinguish any that still need explicit approval.
- [x] Show screening, scoring coverage, assignments, interviews, outstanding flags and exceptions in one view. Support hire, reject, hold with a review date, additional interview and reassessment. Capture withdrawal separately. A candidate-specific extra round must preserve the cohort’s approved plan.
- [x] Bind final notices to the exact approved decision and verified recipient. Extend the existing versioned mail flow for assessment receipts, booking events, reminders and final outcomes. Keep recruiter approval of outbound content, except for the already approved verification-code template policy.
- [x] Before closing an opening, list pending candidates, booked interviews, unsent messages and unresolved provider work. Resolve or assign each one, stop new invitations, record the close time and start retention. Keep normal closure distinct from emergency termination.

**Exit test.** Run one case per outcome through staff and candidate screens. Race two bookings for the same interviewer in different openings. Confirm a single reservation, consistent calendar updates and one approved notification per intended recipient and change. Verify a recruiter or interviewer cannot approve a hire, corrections invalidate stale drafts and withdrawal stops pending invitations.

## 6. Milestone 4 — Prepare the hosted environment and data controls

**Owners** — Operations, engineering and the designated privacy reviewer. Start from the [AWS staging guide](../staging/AWS%20Staging%20Guide.md) and [security review](security-review/handoff.md).

| Work | Implementation and proof |
| --- | --- |
| Hosting | Add a production entry point with explicit allowed hosts, HTTPS, secure cookies, trusted proxy settings, restricted staff access and a configured public candidate origin. Test emailed links from an external network. Reject loopback URLs in production. Keep local development available. |
| Accounts and secrets | Use named accounts, MFA through the approved identity provider or equivalent controls, recovery, immediate disablement and session revocation. Separate runtime and deployment permissions. Rotate credentials, restrict operator commands and test offboarding. |
| Files and links | Enforce size, format and complexity limits. Quarantine and scan uploaded resumes and assignments before processing or staff download. Fail safely during scanner outages. Remove private URLs, verification codes and candidate content from logs. Restrict exports and audit sensitive access. |
| Data policy | Inventory resumes, email, recordings, transcripts, scores, IDs, stills, logs, exports and backups. Document purpose, access, provider, region, expiry and deletion owner for each. Obtain review of applicable Indian privacy obligations, US-region AWS processing, candidate notices, withdrawal, correction, grievances and any underage applicant procedures. Record the notice version and consent before capture. |
| Retention | Implement the approved 30-day identity-image expiry after hiring closes, plus erasure on request under the approved process. Cover normal closure as well as termination. Define the remaining retention periods with the owner. Extend [privacy.py](../backend/interview_mvp/privacy.py) to new tables and storage. Verify deletion of linked data, replay suppression and minimal audit history. |
| Storage and recovery | Verify encryption on the actual database, media volumes and backups. Confirm BitLocker if local storage will hold real data. Automate encrypted backups, set recovery time and acceptable data-loss objectives, restore into isolation and reapply erasures before restoring service. Measure both objectives. |
| Deployment and workers | Build a versioned artifact, rehearse a staged deployment and rollback. Add application readiness, worker heartbeats, supervised restart and bounded retries. Extend [operations.py](../backend/interview_mvp/operations.py) with assessment backlog, failed cleanup, verification delivery, stale approvals, oldest waiting task, disk usage and provider errors. Alert a named responder. |

**Exit test.** Deploy to a clean host with synthetic data. Test a worker crash, failed migration, disk-pressure alert, interrupted provider call, access removal, erasure and full recovery. Demonstrate that restored jobs reconcile before sending and that erased data stays inaccessible. Record the actual response and restore times.

**Storage decision.** A small single-host pilot may retain SQLite on encrypted persistent storage if volume, restore and failure tests pass. Measure write contention, database growth and worker backlog before campus use. If targets fail, move media to private encrypted object storage and qualify a managed relational database or separate workers where needed. Verify object checksums, references, permissions and deletion before retiring any prior copies.

## 7. Milestone 5 — Qualify email and provider operations

**Owners** — Operations and QA. Reuse [invitations.py](../backend/interview_mvp/invitations.py), [email_records.py](../backend/interview_mvp/email_records.py), [worker.py](../backend/interview_mvp/worker.py), [ses_email.py](../backend/interview_mvp/ses_email.py) and the existing [M6 evidence](../M6%20Release%20Validation.md).

1. **Finish the controlled reply.** Preserve the delivered synthetic case. Have the controlled inbox owner reply from the verified address to the case-specific Reply-To alias. Confirm exactly one matched thread, recruiter handling and the corresponding raw object. Keep the previous off-address message unmatched.
2. **Prove live storage erasure.** After recording minimal evidence and obtaining the operator’s authorization for that synthetic case, run the existing erasure procedure. Verify the exact raw object is absent, candidate endpoints are inaccessible, unrelated cases remain intact and delayed events cannot recreate the case.
3. **Enable candidate delivery.** Obtain regional SES production access and capacity for invitations, codes, reminders and outcomes. Verify the sender domain, reply routing, bounce and complaint handling, suppression policy and alarms. Keep staging allowlisted. Introduce a capped production cohort and a preflight check for queued mail before enabling dispatch.
4. **Fix verification-code delivery.** [send_code](../backend/interview_mvp/assessment.py) currently records a sent event before contacting the provider. Persist request, acceptance, delivery failure and uncertainty separately. Retain the approved template, ten-minute expiry, five attempts and three sends per hour. Give codes priority over bulk mail. Prevent old queued codes from superseding a later one and keep usable codes out of persistent logs.
5. **Protect links and retries.** Bind approval to the recipient, purpose, approved message, session and allowed substitution. Replace stored bearer links with placeholders for new messages. Use a stable send key, a digest for token validation and explicit reconciliation on an uncertain send. Recheck pause, expiry, eligibility and submission before handing work to the provider. Rotate outstanding legacy links with an approved communications plan.
6. **Verify the deployed integrations.** Run real synthetic audio through the current Transcribe policy with speaker labels and the configured evaluation model. Check temporary files and jobs are removed. Exercise signed SES events, late delivery, duplicate events, provider throttling and a worker restart. Inspect the dead-letter queue and document the disposition of old messages.

**Exit evidence.** Keep redacted records showing matched reply and erasure, each approved message and its provider outcome, successful code verification, zero duplicate or unauthorized deliveries in tested failure cases, and a working pause/resume drill. Record quotas and measured latency separately. A local outbox run proves application behavior only.

## 8. Milestone 6 — Validate scoring and recruiting quality

**Owners** — Hiring manager, independent recruiting reviewers and QA. Use [screening_rules.py](../backend/interview_mvp/screening_rules.py), [scores.py](../backend/interview_mvp/scores.py), [assessment_ai.py](../backend/interview_mvp/assessment_ai.py) and [model_telemetry.py](../backend/interview_mvp/model_telemetry.py).

- [ ] **Freeze the role policy before evaluation.** Approve mandatory criteria, weights, minimum evidence coverage, pass marks, question variants, scoring anchors, alternatives, ties and shortlist size. Record whether resume screening is a prerequisite or a weighted component. The current aggregate excludes resume scores and normalizes over completed weights. Label partial scores clearly and rank comparable candidates together.
- [ ] **Handle uncertainty.** Distinguish missing evidence, technical failure, genuine timeouts and demonstrated gaps. Permit an audited transcript correction, re-evaluation against the same rubric and a human override. Preserve original evidence and recheck dependent approvals. Resolve cutoff ties and allow a manager to hold an undersized shortlist with a reason.
- [ ] **Prepare representative cases.** Use permitted, minimized examples spanning job fit, nontraditional experience, scanned resumes, uncertain dates, borderline cases, varied speech, devices, noise and all question variants. Use synthetic materials until the data handling process is approved. Separate calibration examples from a held-out evaluation set.
- [ ] **Establish an independent reference.** Two reviewers label cases without seeing model scores. Record disagreement, adjudicate differences and compare human agreement with model agreement. Capture model, prompt, rubric and policy versions. Repeat the evaluation when these change materially.
- [ ] **Assess fairness.** Use matched cases that vary irrelevant details while holding job evidence fixed. Review differences by question version, recording conditions and accommodation path. Obtain appropriate approval for any demographic analysis. Keep accent, vocal characteristics, suspected assistance and identity signals outside merit scoring.

| Measure | Evidence to record | Release decision |
| --- | --- | --- |
| Parsing and screening | Correct fields / reviewed fields by format, valid citations, dispositions, missed qualified applicants, false advances and reasons | Investigate every missed qualified case. Screening recommendations require human review. |
| Audio and scores | Transcription errors that change meaning, score differences from adjudicated ratings, repeated-run variation, review and override rates | Recalibrate weak rubrics or variants. Hold scoring where evidence is unreliable. |
| Ranking | Scored weight coverage, tie cases, shortlist overlap with reviewers, unresolved cases and rankings before and after corrections | Verify deterministic totals and trace every recommendation to its evidence. |
| Recruiting effort | Median staff minutes per equivalent batch, elapsed time to approved shortlist, approval wait and correction time | Compare with a manual baseline for the same role and batch size. |

**Exit evidence.** Recruiting signs the fixture scope, sample sizes and tolerances before the held-out run. Report counts, denominators, material errors, uncertainty and corrective actions. Re-run affected tests after changes. Five labeled synthetic screenings and the earlier four-candidate audio demonstration are useful integration checks. The proposed small pilot also has limited statistical power. Retain human review throughout.

## 9. Milestone 7 — Rehearse, authorize and run the pilot

### Before the first real invitation

- [ ] Run a synthetic dress rehearsal on the intended host with two openings and separate staff. Include a correction, duplicate, rejected case, accommodation, failed recording, changed shortlist, cancellation, disputed score, withdrawal, final notice and erasure. Check the entire history for a sample of each outcome.
- [ ] Require zero unauthorized access successes, unapproved or duplicate sends, consent-required captures without consent, conflicting reservations and lost accepted submissions in the tested scenarios. Require a complete approval trail for every consequential decision. Resolve all six milestone 1 regressions.
- [ ] Close M6 AC-0.1, AC-0.2, AC-4.4, AC-6.1 and AC-6.3 with evidence and rerun AC-6.2 on the expanded workflow. Update the [pilot operating guide](../M6%20Pilot%20Operating%20Guide.md), [staging status](../staging/Staging%20Status.md) and [handoff](../handoff.md) with current results and exception procedures.
- [ ] Capture one release record containing the build, schema, environment, scope, evidence links, approved thresholds, remaining risks, owners, date and decision. Product approves scope, recruiting approves the process and scoring, QA signs the scenarios, operations signs capacity and recovery, and the privacy owner signs the data handling process.

### During and after the pilot

1. Start with a small first group within the approved cap. Verify receipt, access, completion and staff review before inviting the rest. A staff member verifies every consequential outcome and contacts candidates who need help.
2. Review daily counts for invited, delivered, started, submitted, awaiting review, booked, withdrawn and closed. Track completion as submitted / started, booking success as confirmed / attempted, time to shortlist, overrides, support incidents, provider costs and unresolved cases.
3. **Stop conditions.** Pause affected work for unexplained progression changes, candidate data exposure, missing consent, duplicate notices, lost work, conflicting bookings or a backlog that threatens deadlines. Use the global email pause if needed. Assign each incident, preserve minimal evidence, arrange human follow-up and protect candidate deadlines.
4. **Recovery.** Reconcile in-flight messages and reservations, restore or roll back only after checking data compatibility, rerun the failing scenario and obtain the release owner’s approval before resuming. Record affected candidates and corrective actions.
5. At close, compare results against the agreed baseline and document **expand, repeat or pause**. Account for every candidate’s outcome and applicable retention date. The release owner records any scope changes and the next review date.

## 10. Milestone 8 — Deliver campus recruitment (M9)

Follow the [campus plan](Campus%20and%20Generalist%20Hiring%20Implementation%20Plan.md) with the newer per-round workflow and invitation services. The current campus template still begins with resume screening. A roster-based drive needs a distinct entry path.

| Work package | Implementation | Acceptance |
| --- | --- | --- |
| Opening and intake | Add an explicit campus track. Keep a manager-approved role profile. Use eligibility as the first stage for roster intake. Keep the standard resume flow for other openings. | An existing opening retains its plan and history. A roster candidate reaches the intended first assessment without a fabricated resume result. |
| CSV preview and commit | Require name, email, roll number, branch and graduation year. Validate optional academic fields, limits of 3,000 rows and 2 MB, and duplicates in the file and opening. Bind commit to the preview and upload key. | Line-level errors, accepted counts and audit summary match. Repeat commit creates zero duplicates. Reject oversized files and conflicting retries. |
| Eligibility | Version approved branch, graduation year, CGPA and backlog rules. Record deterministic results and reasons per applicant. Route incomplete data to staff. Obtain recruiter batch approval with a decision per student. | A rule revision invalidates stale previews. Only approved eligibility decisions permit progression. A missed rule never produces an automatic rejection notice. |
| Bulk outreach | Reuse versioned invitations and the dispatch queue. Approve a frozen recipient set, template and opening/closing window. Generate one traceable send per person and purpose. Recheck outstanding submissions at dispatch. | Early or expired access is blocked. Reminders reach eligible non-submitters only. Duplicate clicks, partial failures and restarts preserve progress. |
| Cohort review | Provide a funnel by stage, review exceptions, assessment completion and comparable scores. Prepare a manager-approved fresher question bank with equivalent variants. Apply photo review and the configured top-N policy. | Import 500 synthetic students, invite 400 eligible students in one approval and review the top 20 with supporting evidence. Validate ties, accommodations, erasure and access controls. |

**Decisions to record before the drive.** Recruiting selects who writes the first question bank and whether ineligible students receive an approved message. Confirm the permitted ID type, participation window, candidate support coverage and any additional eligibility questions. Use the agreed defaults of two attempts and 30 seconds of preparation where applicable.

## 11. Milestone 9 — Qualify campus capacity

**Owners** — Operations and QA. Keep the 400-invite functional rehearsal separate from the 500-participant capacity test.

1. **Define the peak.** Agree on concurrent starts, window length, upload latency target, acceptable queue age, deadline for completed scoring and maximum cost per completed candidate. Verify regional SES daily and burst rates, concurrent Transcribe jobs and applicable Bedrock request and token quotas.
2. **Run the workload.** Simulate 500 participants behind a shared network, five questions each, photo mode and one additional recording for 30% of answers. This yields 2,500 final answers and about 3,250 audio uploads before network retries. Budget for 2,500 transcriptions and evaluations plus retries. One invitation, one code and one reminder each would total 1,500 messages before resends or outcomes.
3. **Test in stages.** First use the local outbox and controlled providers. Repeat on the target host with an approved provider budget and controlled recipients. Record which results are simulated. Include shared-IP throttling, synchronized starts, slow connections, unavailable cameras, provider throttling, worker loss, stale links and a restart during bulk dispatch.
4. **Measure the result.** Record attempted and completed uploads, p50 and p95 upload and code-delivery times, peak backlog, oldest work, time to finish scoring, database growth, write-lock errors, storage cleanup, retries, duplicate sends, cost and staff review hours. Count recovered failures separately.
5. **Decide capacity.** Target 100% recoverable or successfully persisted valid uploads with zero lost acknowledged work, unresolved lock failures or conflicting reservations. Require all pilot safety checks and pre-agreed latency, cost and completion thresholds. Fix bottlenecks and repeat the workload. Cap the drive at the demonstrated volume and concurrency.

**Exit evidence.** Operations supplies the load report, quota snapshot, staffing plan, incident contacts and fallback schedule. Recruiting signs the cohort and question bank. Product authorizes the drive only after reviewing the measured results.

## 12. Milestone 10 — Extend the product after pilot evidence

| Candidate enhancement | Trigger and acceptance test |
| --- | --- |
| Google Calendar or Outlook sync, Meet or Teams links | When manual coordination becomes a bottleneck, integrate one provider first. Verify external conflicts, revoked access, reschedule, cancellation and duplicate webhook recovery. |
| Question and rubric assistance | Let staff draft from the approved role and a question library. Preserve locked questions, scoring anchors and version history. Require manager publication and repeat the quality evaluation. |
| Adaptive on-screen follow-ups | Enable per role with a strict cap and a common competency rubric. Show why each prompt was asked. Demonstrate comparable scoring for candidates receiving different follow-up counts. |
| Coding assessments and ATS integrations | Select a provider only for a role or customer that needs it. Verify permission scope, result mapping, event replay and deletion propagation. |
| Additional languages and interview assistance | Qualify each language with representative recordings and reviewers. Require participant consent before any supported live transcription. Keep interviewer ratings and hiring authority human. |
| Analytics and governance | Add stage conversion, time in stage, drop-off, score disagreement and approved fairness reports. Reconcile counts against the decision history and restrict access to small cohorts. |

## 13. Traceability for release review

| Source or requirement | Where to verify completion |
| --- | --- |
| [Product requirements](../../docs/agentic-interview-management-prd.md) FR-01 through FR-04 | Milestones 0, 1, 4, 6 and 7 cover orchestration, job setup, intake and screening |
| FR-05 candidate communication | Milestones 2, 3, 5 and 8 cover notices, approvals, receipts, replies and bulk outreach |
| FR-06 through FR-10 assessments | Milestones 1, 2 and 6 cover required assessment controls. Milestone 10 covers optional generation and follow-ups |
| FR-11 and FR-12 interviews and decisions | Milestone 3 covers the supervised workflow. Milestone 10 covers calendar and live assistance integrations |
| [Phase 1 plan](../Phase%201%20MVP%20Implementation%20Plan.md) and M6 | Milestones 0, 4–7 cover release criteria, evidence, rehearsal and sign-off |
| [Flexible pipeline phases A–C](Configurable%20Hiring%20Pipeline%20and%20Competitive%20Analysis.md), M7 and M8 | Milestones 1–3 and 6 cover progression, identity, settings, scoring, scheduling and outcomes |
| M9 and campus expansion | Milestones 8 and 9 cover the roster path, batch approval and measured capacity |

For each completed item, record the responsible person, release revision, environment, test or review date, evidence location, result and outstanding exception. Store sensitive evidence in restricted storage. Keep this plan and the release record free of credentials, candidate details and private links.
