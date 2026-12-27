# Interview Management System

The [Phase 1 plan](Phase%201%20MVP%20Implementation%20Plan.md) defines the milestones. The app includes M1 staff access and workflow, M2 job intake and approval, M3 resume intake and verification, M4 evidence-backed screening, and M5 candidate email and reply handling.

## Project layout

- `frontend/` contains the staff hiring workspace, candidate assessment portal, JavaScript, and styles.
- `backend/interview_mvp/` contains the FastAPI application, domain services, SQLite migrations, workers, and provider integrations.
- `interview_mvp/__init__.py` preserves the existing `python -m interview_mvp` command and imports from the project root. The backend can also be run from `backend/`.
- `tests/` contains the API and workflow regression suite. FastAPI serves the frontend on the same origin as the API, so one local server runs both applications.

To run the app where candidates can reach it (HTTPS origin, upload scanning, staff MFA, the dress rehearsal), see [Running the app for a hosted pilot](docs/hosted-pilot.md).

## Candidate audio assessment

After the recruiter approves an initial shortlist decision, open **Audio assessment**. Prepare two to four role-specific questions with evaluation rubrics, save the question draft, and ask the opening's hiring manager to approve and publish it. The recruiter can then create a private, seven-day candidate access link and share it with the intended candidate.

The candidate portal guides applicants through the microphone check, recording consent, each question, recording and playback, saving answers, review, and submission. Answers are saved to the backend after each question, so candidates can resume using the same link. Each response can be up to three minutes and 20 MiB. The candidate can replace a recording before final submission. Submitted recordings become available in the staff assessment workspace for authorized reviewers.

When the opening's job profile has an **evidence guide** and the `clarification` agent is on, a shortlisted candidate whose resume left a mandatory or competency criterion unknown may get up to three follow-up questions after the core questions, in the same session. The hiring manager approves the question wording with the job profile, and the recruiter confirms or removes questions for each candidate in **Approvals** before the link can be issued. Follow-up answers are shown to reviewers in a separate section. They do not change the averaged score, the Finalists tab or any decision. A candidate with no unknowns gets the same round as before. See [docs/agents.md](docs/agents.md).

Audio recording and submission use local SQLite storage and opening-scoped access controls. Deployment requires HTTPS for candidates accessing the microphone remotely. Submitted answers enter a durable transcription and evaluation queue. The staging configuration uses Amazon Transcribe for speech-to-text and Amazon Nova 2 Lite for rubric-based assessment. Reviewers can inspect each transcript, cited answer evidence and question score. The Finalists tab averages the approved question scores equally, recommends up to three candidates, and requires a hiring manager to approve the interview shortlist with a reason. The CEO interview tab displays those approved finalists. Calendar integration remains pending.

For AWS transcription, configure `INTERVIEW_ASSESSMENT_TRANSCRIBER=aws`, `INTERVIEW_ASSESSMENT_TRANSCRIBE_BUCKET`, `INTERVIEW_ASSESSMENT_TRANSCRIBE_REGION`, `INTERVIEW_ASSESSMENT_LANGUAGE` and `INTERVIEW_ASSESSMENT_MODEL_ID=us.amazon.nova-2-lite-v1:0` with the authorized AWS credential chain. The private, encrypted temporary bucket is defined in `staging/assessment-transcribe-stack.yaml`. Provider audio, transcripts and jobs are cleaned up after transcription. The application tracks cleanup and removes stored assessment data during candidate erasure.

Optional named Whisper providers are supported through `INTERVIEW_ASSESSMENT_TRANSCRIBER=whisper-api` (hosted `whisper-1` with a valid `OPENAI_API_KEY`) or `INTERVIEW_ASSESSMENT_TRANSCRIBER=whisper` (local Whisper service using `INTERVIEW_WHISPER_URL`, `INTERVIEW_WHISPER_SERVICE_TOKEN`, and `INTERVIEW_WHISPER_MODEL`). The local service uses `requirements-whisper.txt` (installed with `--require-hashes` in a Python 3.11 environment) and `staging/Start-Whisper.ps1`. The hosted credentials tested returned HTTP 401. AWS Transcribe is the active staging provider.

## Run locally

Open PowerShell in this folder with Python 3.11 or newer. Use synthetic candidate documents with this local development setup.

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements-dev.txt
& .\.venv\Scripts\python.exe -m interview_mvp create-user recruiter
& .\.venv\Scripts\python.exe -m interview_mvp create-user manager
& .\.venv\Scripts\python.exe -m interview_mvp serve
```

**Dependencies are hash-pinned.** The `requirements*.in` files hold the allowed version ranges and are the only ones to edit. The `requirements*.txt` files are generated by pip-tools: they pin every package, including indirect ones, and list the SHA-256 hash of each published file, so `pip install --require-hashes` rejects anything altered or unexpected. After editing a `.in` file, or to upgrade, run `.\staging\Update-Locks.ps1` (add `-UpgradePackage <name>` or `-Upgrade`), review the diff, reinstall with `--require-hashes`, and run the tests. The app locks target Python 3.14 on Windows and the Whisper lock Python 3.11.

Open [the staff dashboard](http://127.0.0.1:8031). Sign in as the recruiter and create an opening. The ID is the value after `#` in the opening URL. The creator has recruiter access. Assign the manager from another PowerShell window in this folder.

```powershell
& .\.venv\Scripts\python.exe -m interview_mvp grant-role <opening-id> manager hiring_manager --reason "Assigned pilot hiring manager"
```

The recruiter and hiring manager on an opening must be different accounts: `grant-role` refuses to give one person both roles, and an account that already holds both cannot take role-specific actions until an operator removes one with `revoke-role <opening-id> <username> <role> --reason "..."`.

Repeated failed sign-ins are limited: 5 per account and 20 overall within 15 minutes from one client address, after which sign-in returns HTTP 429 until the window passes. Unknown candidate assessment links are limited to 30 per client address in the same window.

On the opening, enter the hiring manager's notes and select **Create draft profile**. Use **Refresh generation status** to check the draft. Leaving the notes empty creates a manual draft. Complete the job summary, responsibilities, qualifications, experience, availability, and competencies. Answer open questions, enter whole-number weights totaling 100, and save the draft. If generation fails, edit the draft directly. Sign in as the assigned hiring manager to approve it. Approval activates the opening.

**Start a revision** copies the active profile into a new draft. The current approved version continues to govern screening until the hiring manager approves its replacement. When that happens, pending recommendations under older criteria are flagged for re-screening. Notices awaiting dispatch are held until a new authorized decision. Existing decisions and provider actions that have already started remain visible in the record.

On an opening, use **Resume intake** to upload one or more PDFs, DOCX files, PNGs, or JPEGs. The limit is 20 files per batch, 10 MiB per file, and 45 MiB per request. The individual attachment form also works on an existing application. Use **Refresh resume batches** to check progress, inspect per-file errors, or retry a failed file.

Open a candidate record to inspect the original document and source page or paragraph excerpts. Make corrections, review date and relevance flags, and choose **Verify profile** to make the application eligible for screening. Relevant experience counts overlapping months once. Uncertain dates stay visible. In **Duplicate review**, record whether to link applications, keep them separate, or dismiss the match. Linked records retain their separate histories.

Use the opening controls to pause or resume work and inspect changes in the activity history. Termination is permanent and cancels queued work.

## Screen and review candidates

1. Review the **Screening policy** with the job profile. The proposed pilot values are a shortlist score of 75%, minimum evidence coverage of 80%, and a rejection recommendation allowed for an explicit mandatory gap. The hiring manager can change these before approving the profile. Older active versions without an approved screening policy route recommendations to manual review.
2. Open a verified application and choose **Queue screening**. Refresh the application or return via **Screening review queue** when the worker finishes. Open the finding groups to inspect each cited excerpt and its source document or verified profile revision.
3. Record an approval, clarification request, or override with a reason. Clarification cases can reopen resume review if the recruiter receives new evidence. The original recommendation and recorded decisions remain in the application history.

The score measures weighted competencies against their total weight. A met criterion earns full weight, a partial match earns half, and a demonstrated gap or missing evidence earns zero, so a resume that says nothing about a skill never scores above one that partly shows it. Coverage is the percentage of configured competency weight that could be assessed. Incomplete or conflicting evidence on mandatory qualifications goes to manual review, which is sorted by what it needs: check first, one question away, several things unknown, or unlikely match. The approval policy governs documented mandatory gaps. Preferred qualifications are shown separately and provide context for the recruiter.

The default screening worker uses local, conservative evidence matching. For semantic matching, install `boto3`, configure the permitted Bedrock account and region, and set `INTERVIEW_SCREENING_MODEL_ID` to a compatible Converse model. That model receives job criteria and selected evidence excerpts. The payload excludes contact fields and strips explicit personal identifiers where practical. The application validates returned references and calculates scores, coverage, and recommendations.

The default database is `.local/recruiting.db`. Staff sessions, opening data, and uploaded files are stored there. Browser requests can download a document only through its authenticated, opening-scoped route. The CLI serves on loopback. Shared pilot hosting requires a deployment with HTTPS, authorized storage access and retention settings, and a confirmed staff identity and access model.

## Candidate email and replies

After a recruiter records a screening disposition, use **Prepare candidate email** on the application. The shortlist, rejection, and clarification templates are filled with the candidate’s name and job title. Review the recipient, subject, and body, then select **Approve and queue email**. Editing creates a new version and cancels any unsent approval for the earlier version. The worker checks the verified candidate address and current disposition again before sending.

**Refresh email history** shows queued, provider-accepted, delivered, bounced, failed, and unknown outcomes. A confirmed rate limit is retried with the original send key. When the provider may have accepted a timed-out request, verify the provider reference before using `python -m interview_mvp reconcile-email <task-id> <provider-reference> --reason "<reason>"`. The worker holds an unknown outcome for reconciliation.

Replies sent to the message’s individual reply address appear on the application after the sender and thread token match. The **Unmatched candidate replies** queue shows replies from addresses uniquely associated with the opening and lets a recruiter route them to a matching candidate. Replies without a clear opening are visible to the local operator via `python -m interview_mvp list-unmatched-email`. A recruiter can prepare an acknowledgment draft or mark a reply handled with a note.

### Configure the email provider

The selected staging email provider is AWS SES. Use the [AWS staging guide](staging/AWS%20Staging%20Guide.md) for SES identity verification, deployment of the queue and receipt resources, and the controlled inbox test.

The previous Resend connector is also available. Set `INTERVIEW_EMAIL_PROVIDER=resend`, `INTERVIEW_EMAIL_RESEND_KEY`, `INTERVIEW_EMAIL_FROM`, `INTERVIEW_EMAIL_REPLY_DOMAIN`, and `INTERVIEW_EMAIL_WEBHOOK_SECRET`. Connect its HTTPS webhook route at `/api/email/provider-webhook` to the supported delivery and receiving events. [Resend receiving and webhooks](https://resend.com/docs/dashboard/receiving/introduction)

Without provider configuration the worker leaves approved messages queued. M5 tests use a controlled inbox. Live sender, domain, and webhook verification belong to the M6 staging run.

## Worker and provider boundary

The local server runs the job draft worker. By default, it builds drafts locally, recognizes notes labeled **Role**, **Responsibilities**, **Required**, **Preferred**, **Competencies**, **Experience**, and **Availability**, and asks about missing or conflicting details. To use Amazon Bedrock, install `boto3` in the project environment, configure AWS credentials and region for an approved account, and set `INTERVIEW_BEDROCK_MODEL_ID` to a compatible model or inference profile before starting the server. [AWS Bedrock Converse reference](https://docs.aws.amazon.com/boto3/latest/reference/services/bedrock-runtime/client/converse.html)

The resume worker reads DOCX paragraphs and can read the text layer of a PDF locally. To enable native PDF and PNG/JPEG inputs, install `boto3` and set `INTERVIEW_RESUME_MODEL_ID` to a compatible Bedrock multimodal model. Staging uses Amazon Nova Lite for job description generation and resume processing, and Amazon Nova 2 Lite for screening. Claude PDF attachments enable citations for visual reading, and Nova attachments use native document inputs. This setting authorizes the app to send uploaded PDFs and images to the configured model, including candidate information in the files. The app's shared attachment limits are 4.5 MB per PDF and 3.75 MB per image. [Nova Lite model card](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-lite.html) · [Bedrock Converse reference](https://docs.aws.amazon.com/boto3/latest/reference/services/bedrock-runtime/client/converse.html)

`Worker(database, handlers)` executes only task kinds with registered handlers. Handlers receive a `Work` record with a stable operation ID and return a `WorkResult`. Screening jobs pin the approved job version and verified resume revision. Email jobs pin an approved message version, recipient, and screening decision.

The worker checks an email again before provider dispatch. After dispatch begins, the worker records either confirmed acceptance or an outcome that requires reconciliation. A handler can report a retryable error only when it has established that the provider never accepted the operation. A timed-out send with an unknown outcome goes to reconciliation and is ineligible for the normal retry control. For a provider-confirmed acceptance, the operator can use `reconcile-email <task-id> <provider-reference> --reason "<reason>"`.

## PostgreSQL and S3 (optional)

SQLite remains the default. To run on PostgreSQL, store files in S3, run separate workers, copy an existing database, or run the tests against PostgreSQL, see [docs/postgres-and-blob-storage.md](docs/postgres-and-blob-storage.md).

## Verify the milestone

```powershell
& .\.venv\Scripts\python.exe -m pytest -q tests
& .\.venv\Scripts\python.exe tools\run_tests.py sqlite      # the same tests in parallel; or postgres, or both
```

| Criterion | Coverage |
| --- | --- |
| AC-1.1 | Two concurrent openings, pause and resume, stale task cancellation, termination, and email claim and dispatch race coverage with controlled handlers. |
| AC-1.2 | Opening-scoped reads and writes, private document downloads, and hiring manager authority for job approval. |
| AC-1.3 | Worker recovery, rejection of stale worker results, concurrent update guards, dashboard state, retry outcomes, and append-only audit history. |
| AC-2.1 | Ambiguous intake, conflicting qualifications, editable generated drafts, manual recovery from model failure, and manager approval. |
| AC-2.2 | Draft and invalid-weight screening guards, immutable approval, and screening tied to the approved profile version. |
| AC-2.3 | Re-screening flags, cancellation of stale work and unsent notices, and preservation of past decisions and audit history. |
| AC-3.1 | Mixed-format batch, native PDF/image model request fixtures, format and parse failures, and isolated retry. |
| AC-3.2 | Page and paragraph evidence, immutable correction history, uncertainty review, and non-overlapping month totals. |
| AC-3.3 | Exact and likely duplicate checks, recorded reviewer decisions, scoped downloads, and blocked communications for linked duplicates. |
| AC-4.1 | Labeled examples for missing proof and explicit mandatory gaps, cited resume excerpts, and the hiring manager’s approved policy. |
| AC-4.2 | Repeatable scores and coverage, invalid and malformed model output held for retry, and successful recovery of the same task. |
| AC-4.3 | Recruiter approval, clarification and override, scoped access, stale-approval guards, and zero generated communications. |
| AC-4.4 | Synthetic labeled cases for disposition agreement, citation validity, missing evidence, and paired candidates with different names and ages. Recruiting sign-off on real pilot fixtures and thresholds remains a release gate. |
| AC-5.1 | Controlled shortlist and rejection delivery, version-bound approval, paused opening and changed recipient guards, and a single recorded provider reference. |
| AC-5.2 | One delivery across a known transient retry, unknown status after ambiguous acceptance, and duplicate and out-of-order delivery event handling. |
| AC-5.3 | Accepted, bounced, failed, and unknown outcomes, signed replies, unmatched routing, and manual handling and acknowledgment drafts. |

## M6 release operations

The opening's **Operations** panel summarizes task status, oldest eligible queued task, pending approval ages, resumes processed in the previous hour, model-call metrics, and email delivery outcomes. It is scoped to assigned staff. The support operator can pause or resume outgoing email across all openings while retaining message and reply history.

```powershell
python -m interview_mvp pause-email --reason "Investigating provider delivery"
python -m interview_mvp resume-email --reason "Provider checks complete"
```

## Agents and the approval inbox

Agents can prepare each step of the hiring flow and put it in **Approvals**, where a recruiter or hiring manager approves, edits or discards it. They never change a record or send an email by themselves. Every agent is off until `INTERVIEW_AGENTS` switches it on, for example `INTERVIEW_AGENTS=communication=propose,scheduling=propose`. See [docs/agents.md](docs/agents.md) for what each agent prepares, the settings, the evals and the optional MetricAI usage reporting. To stop all new agent work at once:

```powershell
python -m interview_mvp pause-agents --reason "Checking a wrong suggestion"
python -m interview_mvp resume-agents --reason "Checked"
```

The evidence guide and follow-up questions have a billed eval of their own, run only with the owner's approval: `python -m interview_mvp.evals.guide --model MODEL_ID --runs 3 --max-usd 0.25`.

Model cost estimates use the optional `INTERVIEW_MODEL_PRICING_JSON` setting. Supply the agreed per-million input and output token rates keyed by model ID. Usage and prices are displayed when available. For example, the configuration shape is `{"model-id":{"input_per_million_usd":0,"output_per_million_usd":0}}`, using the actual agreed rates in place of the example values.

See the [M6 pilot operating guide](M6%20Pilot%20Operating%20Guide.md) for staging preparation, verification, recovery, and pilot sign-off. The [M6 release validation report](M6%20Release%20Validation.md) records test results, the acceptance-criteria matrix, and the remaining release gates.
