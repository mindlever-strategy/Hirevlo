# Configurable hiring pipeline and competitive analysis

**Date** — 2026-12-19
**Status** — Proposal for owner review. No code has been changed.
**Inputs** — Root `handoff.md`, `docs/security-review/handoff.md`, the current backend and frontend code, the PRD (`../docs/agentic-interview-management-prd.md`), and web research on competitors (sources at the end).

---

## 1. The problem: the flow is hard-coded

Today the product runs one fixed path: role brief → resume upload → screening → notification → 4-question audio assessment → top 3 finalists → CEO interview. That path is fixed in the schema, the workflow code and the UI, not just in the defaults:

| Hard-coded assumption | Where |
| --- | --- |
| One linear stage graph that ends at "communication sent" | `STAGE_TRANSITIONS` in `backend/interview_mvp/workflow.py`, `applications.stage` |
| Exactly one assessment per opening, linked to the screening decision | `assessment_sessions` (`UNIQUE (application_id, assessment_id)`, `decision_id NOT NULL`) in `008_audio_assessments.sql` |
| Audio is the only assessment format, with at most 4 questions | `assessment_answers.question_index BETWEEN 0 AND 3`, audio `BLOB` |
| Always exactly 3 finalists | `assessment_finalists.rank BETWEEN 1 AND 3` in `009_assessment_ai.sql`, "Three approved finalists" in `frontend/interview-journey.js` |
| The last round is always the CEO | `ceoInterviewView()` in `frontend/interview-journey.js` |
| Only two staff roles exist | `opening_staff.role IN ('recruiter', 'hiring_manager')` |
| Decisions exist only for screening | `decisions.disposition IN ('shortlist', 'reject', 'clarification')` |

Real hiring varies along these dimensions:

- **Number of rounds:** 2 for a frontline role, 3 to 5 for engineering or leadership.
- **Round types:** resume screen, knock-out questions, voice or video interview, coding test, take-home assignment, written or MCQ test, case study, panel interview, founder or CEO round, reference check, background or licence check, offer.
- **Decision style:** some rounds advance candidates one at a time as results come in; others compare a whole group at a deadline ("top N").
- **Who decides:** recruiter, hiring manager, panel interviewers, a final approver (CEO, department head).
- **Industry rules:** healthcare needs licence checks, finance needs background checks, India campus hiring needs high-volume aptitude tests, and so on.

## 2. Proposed design: a hiring plan per opening

Replace the fixed path with a **hiring plan**: an ordered list of **stages** picked from a **library of stage types**. Each stage type is a self-contained module. A small generic engine moves candidates between stages. The current flow becomes the first **template**.

### 2.1 Core concepts

```
Template (org library)       "Software engineer, 4 rounds", "Sales, 3 rounds", "Startup generalist (current)"
   │ copied into
Hiring plan version          one per opening, versioned and immutable once approved (same pattern as criteria_versions)
   │ ordered list of
Stage                        type + name + config + owner role + advancement rule + weight + deadline
   │ one per candidate per stage
Stage run                    status, submission, AI result, human review, decision
```

### 2.2 Stage-type library

Each type implements the same interface: **invite → collect → evaluate → recommend → human decision**. The engine never needs to know what's inside a stage.

| Stage type | Config examples | AI role | Build or integrate |
| --- | --- | --- | --- |
| `resume_screen` (exists) | criteria version, thresholds | screening with cited evidence (exists) | Exists: wrap M1–M5 as-is |
| `knockout_questions` | yes/no or numeric questions, e.g. notice period, location, licence | none (rules only) | Build, small |
| `async_voice` (exists) | **N questions** (not 4), prep and recording time, language, retakes | transcribe + rubric scoring (exists); optional on-screen follow-up question later (PRD FR-08) | Exists: lift limits into config |
| `async_video` | same as voice | same; no facial analysis | Build later |
| `take_home_assignment` | brief, attachments, deadline, file or link submission, rubric | rubric-based review draft with injection check | Build, medium |
| `written_test` | MCQ and short answers, time limit, pass mark | auto-mark MCQs; rubric for short answers | Build, medium |
| `coding_assessment` | provider, test ID, pass mark | provider's score + summary | **Integrate** (HackerRank, CodeSignal, CoderPad, HackerEarth), don't build a code sandbox |
| `live_interview` | title (Technical, Panel, **CEO**), interviewers, duration, scorecard, focus areas | briefing pack before the call; notes → scorecard draft after (with consent) | Build: replaces the CEO preview |
| `reference_check` | number of referees, questionnaire | summarise replies | Build later |
| `external_check` | background, licence, credential | none | Manual result entry first, integrations later |
| `offer` | template, approver | draft letter | Build later |
| `manual_step` | free text, owner | none | Build, tiny: the escape hatch for anything else |

### 2.3 Advancement rules (per stage)

| Rule | Behaviour | Replaces |
| --- | --- | --- |
| `manual` | A reviewer decides each candidate | Today's screening decision |
| `threshold` | Score ≥ X → *recommended* to advance | — |
| `top_n` | At a deadline, or when everyone has finished, recommend the best **N** | The hard-coded top 3 |
| `all_complete` | Advance once the submission is in (no scoring), e.g. knock-outs passed | — |

Keep the current principle: **AI recommends, a person approves**. A rule only fills the "recommended" column. Moving a candidate forward or rejecting them is still a recorded human decision, with justification, in the append-only audit log. The only exception is knock-out questions, where an admin approves the *rule* once per opening and the system applies it. That keeps the product on the right side of the EU AI Act and NYC Local Law 144 (section 4.4).

### 2.4 Flexibility without a workflow-builder trap

- **Linear plans with optional stages.** Don't build a drag-and-drop graph editor (BPMN). Most hiring is linear, and branching graphs make candidate state, reporting and audit much harder.
- **Per-candidate exceptions.** A hiring manager can **add an extra round** for one candidate (PRD FR-12: "additional interview / additional assessment"), **skip** a stage with a justification, or **send someone back** for reassessment. All of this is audited.
- **Rolling or group decisions** per stage (`decision_mode: rolling | cohort`).
- **Final ranking** is a weighted sum of stage scores, with weights in the plan (the PRD already proposes 25 / 40 / 25 / 10). The plan also says how missing evidence is handled.
- **Plan changes mid-opening** create a new plan version. Candidates already in progress keep the version they started on unless someone migrates them explicitly, the same way `rescreen_required` works today.

### 2.5 Data model sketch

```sql
pipeline_templates   (id, name, industry, role_family, stages JSON, created_by, ...)
pipeline_versions    (id, opening_id, revision, stages JSON, approved_by, approved_at)   -- immutable after approval
pipeline_stages      (id, pipeline_version_id, position, type, name, config JSON,
                      owner_role, advance_rule, advance_config JSON, weight, deadline_days, optional)
stage_runs           (id, application_id, stage_id, status, invited_at, submitted_at,
                      result JSON, score, recommendation, requires_review, decided_by, decided_at, justification)
stage_decisions      (id, stage_run_id, decision, approved_by, approved_at, justification)  -- advance/reject/hold/redo
opening_staff.role   -> add 'interviewer', 'approver', 'coordinator'
```

- `applications` gains `current_stage_id` and `pipeline_version_id`.
- The existing fine-grained states (`parse_pending`, `parse_review`, `ready_to_screen`, `screening_review`, …) **stay as internal sub-steps of the `resume_screen` stage**, so the tested M1–M5 code doesn't need rewriting.
- `assessment_*` tables gain a `stage_run_id`. Both the `question_index ≤ 3` and `rank ≤ 3` limits move into stage config. SQLite can't change a `CHECK` constraint in place, so that migration rebuilds those tables.
- `tasks.expected_stage` becomes `expected_stage_run_id`, so the stale-work guard keeps working.
- Each stage type gets a Pydantic config schema, so an invalid plan can't be approved.

### 2.6 Rollout plan

| Phase | Scope | Proof it works |
| --- | --- | --- |
| **A. Engine, no new features** | Pipeline tables and engine. Wrap `resume_screen`, `async_voice` and `live_interview`. Move the 4-question and 3-finalist limits into config. The CEO round becomes a `live_interview` with an assigned interviewer. Migrate existing openings to the "Startup generalist (current)" template. | All 90 existing tests still pass. A new test runs the same opening with 6 questions and 5 finalists. |
| **B. Common round types** | `knockout_questions`, `take_home_assignment`, `written_test`, `manual_step`, interview scorecards, calendar scheduling for any live round (already on the roadmap for the CEO round) | A 4-round engineering plan and a 2-round frontline plan both run end to end on synthetic data |
| **C. Templates and AI plan suggestion** | Industry and role templates. From the role brief, the AI proposes a hiring plan (stages, questions, rubrics, weights) for the hiring manager to edit and approve. | The hiring manager approves a generated plan with fewer than N edits |
| **D. Integrations and analytics** | Coding-provider webhooks, calendar and meeting links, per-stage funnel, time in stage, pass rate, adverse-impact report | Data matches a manually checked opening |

### 2.7 Phase A — built (2026-12-19)

**Done.** 97 tests pass. Staging is on schema 12.

- **Plans and rounds:** migration `012_hiring_plans.sql` adds `hiring_plans`, `hiring_rounds` and `round_decisions`, plus `openings.active_plan_id` and `assessment_versions.round_id`. The code is in `backend/interview_mvp/plans.py`.
- **Round types:** resume screen (always round 1), voice round (the audio assessment, any number of them) and live interview (any number). A plan has 2–8 rounds.
- **Templates:** current flow, startup generalist, software engineer, sales, campus. A draft can start from any template and then change, add or remove rounds.
- **Approval:** the hiring manager approves a plan, which then locks its order and round types. Round names and interviewers stay editable and are audited.
- **Where a candidate stands** is worked out from existing records: the screening decision, the voice round's approved shortlist, and recorded interview outcomes. Nothing is stored twice.
- **Moving on is always a person's decision:** approving a voice-round shortlist moves those candidates on. A live-interview outcome (advance or reject, with a reason) is recorded by the round's decider. A shortlist can't be re-approved if that would drop someone who has already started the next round.
- **Existing openings** moved to the "current flow" plan (resume screen → voice round → CEO interview), carrying over M7's final-round name and interviewer. New openings start on the same plan, so nothing changes until someone picks another plan.

**Differences from the design above:**
- Stage runs are not stored. Progress is derived instead, which avoids a second record that could drift.
- Weights, deadlines, per-candidate skip or extra rounds, and the extra staff roles (interviewer, approver) are left to phase B.
- A plan can't change once any candidate has started round 2. Moving candidates onto a new plan version is also phase B.
- The `/final-round` endpoint from M7 is replaced by `POST /rounds/{id}/details`. The `openings.final_round_*` columns are no longer used.

### 2.8 Phase B — built (2026-12-19)

**Done.** 99 tests pass. Staging is on schema 13.

- **Four new round types:** knock-out questions, written test, take-home assignment and manual step (such as a reference check). A live interview can now have a scorecard.
- **Migration** `013_round_types.sql` widens the round types and adds four things: `round_content` (each round's questions, brief, scorecard or instructions), `round_sessions` (a candidate's private link and answers), `round_reviews` (a person's marks) and `round_decisions.scorecard`. The code is in `backend/interview_mvp/rounds.py`; the screens are `frontend/round-work.js` for staff and `frontend/round.html` with `round.js` for candidates.
- **Content works like voice-round questions:** either role drafts it, the hiring manager publishes it, and published content can't be edited (a database trigger enforces this). A changed draft becomes a new version.
- **Knock-out questions** are yes/no or number questions with a rule. If a candidate meets every rule, they move on automatically, because the hiring manager approved those rules when publishing them. If they miss a rule, they wait for a person; nobody is rejected automatically. Candidates never see the rules.
- **Written test:** the questions stay hidden until the candidate presses Start, and the timer then runs on the server. Multiple-choice answers are marked automatically, and a person marks short answers against a rubric. If time runs out without a submission, the answers saved in time are marked. The test also has a pass mark.
- **Take-home assignment:** a brief, a rubric and a due date. The candidate sends notes, an https link or a PDF (up to 10 MB, checked to be a real PDF), and a person gives a 0–100 score.
- **Manual step:** written instructions; a person records the outcome.
- **Scorecards:** once a live round's scorecard is published, recording an outcome needs a 1–5 rating for every focus area.
- **Templates:** campus is now Knock-out → Aptitude test → Voice → Panel. Engineer gains a take-home. A new frontline template is Knock-out → Manager interview.
- **Who acts:** each round's decider (set in the plan) marks the work and records the outcome. The recruiter sends candidate links. Every step is in the audit trail, and erasing a candidate removes their round work.
- **Fixed along the way:** pages and scripts are now revalidated on every load. An upgrade had left a browser with an old page and new scripts, which broke the dashboard.

**Still to do (phase C or later):** calendar scheduling, weights across rounds, per-candidate skips, moving candidates onto a new plan version, proctoring for written tests, and email for round links (links are copied by hand for now, as with voice rounds).

### 2.9 Phase C — built (2026-12-19)

**Done.** 102 tests pass. Staging is on schema 14.

- **Round weights:** the hiring manager gives each scored round a weight from 0 to 100. That covers voice rounds, written tests, take-homes and live interviews with a scorecard (1–5 ratings count as 0–100). The plan screen then shows each round's score and an overall weighted score, and sorts candidates by it. Rounds without a score are left out rather than counted as zero, and the screen says how much of the weight has been scored. Weights can change at any time (audited) and never move anyone on. The code is in `scores.py`.
- **Interview scheduling** (`scheduling.py`) uses no outside calendar service:
  - Staff offer times for a live round, each with a meeting link or place; overlapping times are refused. Times are stored in UTC and shown in each viewer's local time zone.
  - The recruiter sends a private booking link (`/book/<link>`). The candidate picks a free time and can change it until two hours before. The recruiter can also book a time for a candidate.
  - Cancelling a time frees the candidate to pick again. Calendar files (`.ics`) are offered for each time and for the candidate's booking.
- **Emailed round links** (`invitations.py`):
  - From any voice, knock-out, written-test, take-home or live round, the recruiter can draft an invitation email. Drafting issues a fresh link, which replaces any earlier one, and writes it into the draft.
  - The draft then follows the normal email path: edit, recruiter approval, and the dispatch queue. The dispatch pause still applies.
  - An invitation is sent only while it is current: the candidate is still in that round, the link hasn't been replaced or expired, and the round isn't submitted. Otherwise it is held, and the screen says it's out of date.
  - The audit trail never records the link. The link does sit in the email body, because it must reach the candidate; erasure removes it.
- **Migration** `014_scheduling_weights_invitations.sql` adds `hiring_rounds.weight`, `interview_slots`, `interview_bookings` and four `invite_*` columns on `email_messages`. It also narrows the one-outcome-email-per-decision rule so invitations don't count towards it.
- **Fixed along the way:** pages now load scripts and styles from addresses that include a content hash. A browser that had cached old scripts kept using them after an upgrade.

**Not done:** two-way sync with Google or Outlook calendars, which needs an outside account and hosting. Automatic reminders before interviews, per-candidate round skips, and moving candidates onto a new plan version are also not done.

Phase A changes no behaviour, so it is safe to do before the M6 pilot sign-off. That said, M6 is still open, so start it only after M6 closes or on a separate branch.

---

## 3. Competitive landscape

### 3.1 Who builds what

| Segment | Players | What their flow looks like | Notes |
| --- | --- | --- | --- |
| **ATS with structured hiring** | Greenhouse, Ashby, Lever, Workable | **Per-job interview plans** built from stages, with **shared templates** or job-specific plans. Activities (interviews, take-homes, questionnaires, booking links) can be **automated on stage entry**, and Ashby supports **conditional activities**. Greenhouse has auto-advance and auto-reject rules based on application answers, and AI that drafts interview stages, questions and scorecard attributes from the job. | Ashby's AI Interviewer is an **activity you add inside a stage**, not a fixed step, and it **never rejects**: people decide. Greenhouse says its AI never assigns ratings, and it holds ISO 42001 certification with monthly third-party bias audits. |
| **AI interviewers** | Alex (formerly Apriora), micro1 Zara, Mercor, HeyMilo, Ribbon, Hyring | Live **conversational** first-round voice interviews with adaptive follow-ups and a scored write-up, sold standalone or plugged into an ATS | Alex reports more than 1M interviews. Zara's availability as a product was unclear in October 2026. Critics point to opaque anti-cheat signals, such as flagging response timing. |
| **Technical assessment** | HackerRank (Chakra), CodeSignal, Codility, HackerEarth, CoderPad | Coding tests plus their own **AI interviewers**, with native ATS integrations; added to a plan as a stage activity (e.g. HackerRank Chakra inside Ashby) | Mature question libraries and anti-cheat that would take years to replicate, which is why section 2 says integrate rather than build |
| **High-volume and frontline** | Paradox (now Workday), HireVue, Fountain | Chat-based screening → **instant self-scheduling** against the manager's calendar → interview. HireVue's builder recommends assessment content from O*NET job analysis. | Speed is the selling point (one HireVue customer reports going from 60 to 7 days). A review of HireVue says "rigid workflows add friction". |
| **Interview intelligence** | Metaview, BrightHire | Record human interviews → notes → **auto-filled scorecards** in the ATS | Metaview keeps the rating and recommendation for the interviewer to fill in |
| **India** | Hyring, Equip, Mercer Mettl, iMocha, HackerEarth | AI interviews plus assessments. Some bundle a light ATS (Hyring, Equip); Mettl and iMocha are assessment-only. | Priced **per assessment**, roughly ₹500–2,000. Mettl supports Hindi. Campus and bulk hiring are big use cases. |

### 3.2 What the market has converged on

1. **A plan made of stages, configured per job, reusable as templates.** Every serious ATS does this. A fixed flow reads as a demo, not a product.
2. **AI as an activity inside a stage**, not the whole pipeline.
3. **Automation on stage entry:** invitations, booking links and assignments go out automatically when a candidate enters a stage.
4. **Self-service scheduling** for any live round.
5. **Structured scorecards for human interviews**, increasingly drafted from the transcript.
6. **Integrations over rebuilding:** coding providers and calendars plug into stages.
7. **Human ownership of decisions plus published governance** (bias audits, ISO 42001) as a sales argument.

### 3.3 Where this product already stands out

These are real strengths. Keep them, and put them in the pitch:

- **Every AI score cites evidence** from the resume or transcript, with coverage and confidence. Many AI interviewers give a score with little reasoning.
- **Defence against prompt injection** in resumes and answers (`injection.py`): flagged items go to manual review. Few competitors talk about this.
- **Approval gates, immutable records and an append-only audit log** at every outward action (`approved_*_immutable`, `audit_events_no_update`).
- **Candidate erasure** with provider-side deletion and replay suppression, plus short retention on raw audio and email.
- **Low running cost:** a live run cost about $0.0024 in inference for three screened candidates, which supports aggressive per-assessment pricing in India.

### 3.4 Gaps compared with competitors

| Gap | Who has it | Priority |
| --- | --- | --- |
| Fixed pipeline (section 1) | Everyone | **P0** |
| No scheduling or meeting links | Paradox, Ashby, Greenhouse | P0 (already on the roadmap for the CEO round; make it generic) |
| No scorecards or feedback for human rounds | Greenhouse, Ashby, Metaview, BrightHire | P0 |
| No coding, take-home or written tests | HackerRank, CodeSignal, Ashby take-homes | P1 |
| No follow-up question after a recorded answer (by design there are no live calls) | Alex, Zara, HackerRank Chakra, CodeSignal do this live | P2 (PRD FR-08, on screen only) |
| English only (`en-US`) | Mettl (Hindi) | P1 for India: Amazon Transcribe supports `hi-IN` and other Indian languages |
| No candidate status page or self-service | Paradox, most ATS | P1 |
| No funnel or stage analytics, no adverse-impact report | Greenhouse, Ashby | P2 |
| No ATS integration | AI-interviewer vendors integrate with Greenhouse, Ashby and others | P2 (see positioning question below) |

---

## 4. Recommended improvements, in priority order

1. **Configurable hiring plan** (section 2). This is the prerequisite for selling across industries.
2. **AI-suggested hiring plan from the role brief.** The product already turns a brief into a role profile. Extend that so it also proposes the stages, questions, rubrics and weights, and the hiring manager edits and approves. Greenhouse ships a version of this. Doing it with rubrics and cited evidence would be a differentiator.
3. **Generic live-interview stage** with interviewer assignment, self-service scheduling, a briefing pack (profile, earlier answers, gaps, suggested questions: PRD FR-12) and a structured scorecard. After consent, transcript notes can draft the scorecard, but the interviewer gives the rating, as Metaview and Greenhouse do.
4. **Final decision view:** one screen that combines every stage's evidence, the weighted composite score and the interviewers' scorecards for the final approver (CEO or department head), with hire / hold / extra round / reject.
5. **Integrate coding assessments**, starting with one provider through webhooks, rather than building a sandbox.
6. **Optional follow-up question in the voice stage** (PRD FR-08), within configured limits, shown on screen after an answer and recorded the same way. **The product makes no phone or AI calls** (owner decision, 2026-12-19): candidates sign in on the platform and record their answers there. That lets them pick the time, gives everyone the same questions, avoids calling costs, and lets reviewers replay any answer. This is a deliberate contrast with the live-call AI interviewers.
7. **Indian languages** for voice stages (Hindi first) and **per-assessment pricing**. This is the clearest angle against global players in the India market.
8. **Treat compliance as a feature.** Give candidates an AI-use notice, keep people in charge of every rejection, export a per-stage adverse-impact report, and publish a short model and governance card. Recent reporting says the EU AI Act's high-risk obligations for recruitment moved to 2 December 2027, while transparency duties already apply. NYC Local Law 144 requires an annual independent bias audit. The audit trail you already have is most of the evidence these rules ask for.
9. **Candidate experience:** a status page, reminders, deadline extensions, accommodation requests and a clear retake policy. Be cautious with integrity signals: prefer flags for review over automatic penalties, given the criticism Zara gets over timing-based flags.
10. **Stage analytics:** funnel, pass rate per stage, time in stage, agreement between AI and human scores, and drop-off. These tell customers which rounds to cut, which is what an "agile flow" needs.

### 4.1 Decisions for the owner

1. **Positioning:** a standalone light ATS for startups and SMBs (this design), or an AI layer that plugs into Greenhouse, Ashby, Zoho Recruit or Keka? I recommend standalone first for India startups and SMBs, with ATS export later, because the approval and audit model depends on owning the workflow.
2. **Timing of Phase A:** after the M6 sign-off, or on a branch now?
3. **First coding provider** to integrate (HackerRank, CodeSignal, CoderPad or HackerEarth), which depends on what target customers already use.
4. **Second language** after English.

---

## Sources

Vendor pages and vendor-written comparisons make up most of these. Treat capability and usage numbers as the vendors' own claims.

- Ashby: [Interview plans](https://docs.ashbyhq.com/interview-plans) · [Automated activities](https://docs.ashbyhq.com/automated-activities) · [Take-home activities](https://docs.ashbyhq.com/take-home-activities) · [Conditional activities](https://www.ashbyhq.com/product-updates/streamline-your-hiring-process-with-conditional-activities) · [AI Interviewer release](https://www.ashbyhq.com/product-updates/ai-interviewer) · [Ashby One 2026 keynote](https://www.ashbyhq.com/blog/culture/ashby-one-2026-keynote) · [HackerRank Chakra in Ashby](https://hackerrank-knowledge-base.help.usepylon.com/articles/8472393759)
- Greenhouse: [AI launch for structured hiring](https://www.greenhouse.com/newsroom/greenhouse-launches-new-ai-capabilities-built-to-strengthen-structured-hiring-not-shortcut-it) · [AI recruiting](https://greenhouse.com/ai-recruiting) · [Auto-advance](https://support.greenhouse.io/hc/en-us/articles/360044105651-Auto-advance) · [Interview intelligence platforms](https://www.greenhouse.com/blog/interview-intelligence-platforms)
- AI interviewers: [AI Interviewers 2026 ranked](https://www.hireaiscore.com/analysis/ai-interviewers) · [Top AI recruiting startups USA](https://www.secondtalent.com/resources/top-ai-recruiting-startups-usa/) · [micro1 alternatives](https://thecognitive.io/alternatives/micro1) · [Zara review](https://www.aceround.app/blog/zara-ai-interview-micro1/)
- Technical: [TechCrunch on HackerRank's AI interviewer](https://techcrunch.com/2026/10/05/hackerranks-ai-interviewer-offers-a-glimpse-into-what-job-interviews-could-become/) · [CodeSignal Interviewer Agents](https://codesignal.com/newsroom/press-releases/codesignal-launches-interviewer-agents-agentic-interviewers-that-scale-with-your-hiring-plans/) · [HackerEarth coding platforms 2026](https://webflow.hackerearth.com/blog/top-coding-interview-platforms-2026)
- High volume: [HireVue Assessment Builder](https://www.hirevue.com/solutions/assessments) · [HireVue review](https://www.willo.video/blog/hirevue-review) · [Paradox hourly hiring](https://paradox.ai/demo/hourly-hiring) · [Paradox for Workday Recruiting](https://forms.workday.com/content/dam/web/en-us/documents/datasheets/paradox-for-workday-recruiting.pdf)
- Interview intelligence: [Metaview scorecards](https://www.metaview.ai/resources/blog/video-interviewing-scorecards-metaview-ai-notetaker) · [Interview intelligence buyer guide](https://www.selectsoftwarereviews.com/buyer-guide/interview-intelligence-platforms)
- India: [AI interview platforms India 2026](https://www.thehirehub.ai/blog/ai-interview-platforms-india-2026) · [UnoJobs buyer guide](https://www.unojobs.com/in/employers/compare/best-ai-interview-tools-india-2026) · [YourStory on Equip](https://yourstory.com/2026/06/equip-ai-hiring-platform-recruitment-india-jayanth-neelakanta) · [SHRM India: the rise of AI interviewers](https://www.shrm.org/in/topics-tools/news/talent-acquisition/the-rise-of-the-ai-interviewers)
- Regulation: [pin.com on the EU AI Act in recruiting](https://pin.com/blog/eu-ai-act-recruiting) · [Morgan Lewis on the EU AI Act deadline changes](https://www.morganlewis.com/ru/pubs/2026/06/changes-to-eu-ai-act-deadlines-what-it-means-for-employers-and-hr-technology-providers) · [AI hiring laws 2026–2027](https://www.metaview.ai/resources/blog/ai-hiring-laws-2026-2027) · [NYC LL144 overview](https://resources.rework.com/libraries/ai-for-hr/ai-hiring-laws)
