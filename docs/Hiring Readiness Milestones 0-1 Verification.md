# Hiring readiness implementation evidence — Milestones 0 and 1

December 19, 2026. Scope follows the [Hiring Readiness Implementation Plan](Hiring%20Readiness%20Implementation%20Plan.md).

## 1. Workflow fixes

All six review scenarios were reproduced before the code changes. The first regression run confirmed five defects. Its sixth fixture had a duplicate-name issue, which was corrected and then reproduced the stale-shortlist defect independently.

| Defect | Implemented behavior | Regression coverage |
| --- | --- | --- |
| Advancement without completed written work | An advance requires a submitted or legitimately timed-out assessment and a complete score where marking is required. A manual step requires published instructions. The completed plan enters `ready_for_final_review`. | Unstarted, unsubmitted, unmarked and marked tests; existing timed-out, knock-out, assignment and manual-step scenarios |
| Hiring plan replacement after booking | Booking activity locks the plan. Retired links are handled safely and unused slots are retired with the old plan. | Confirmed reservation and concurrent plan approval versus link issuance |
| Missing photo evidence in untimed mode | Consent, ID and selfie are required before answers and submission, regardless of the timer. Photos lock when work begins. Missing stills are shown for human review. Consistent identity review and finalist approval require identity evidence. | Untimed and timed sessions, capture checks, accommodation and submitted-session review |
| Missing live identity confirmation | Advance requires the authorized round decider's confirmation linked to the relevant earlier approved photo session and the live round. A subsequent identity review invalidates an earlier confirmation. | Refused advance before confirmation and successful advance after confirmation |
| Republishing displaces completed rounds | An assessment with sessions under the current criteria is kept as the published cohort. Drafts remain available. Existing unused published revisions from older behavior cannot displace a cohort with sessions. | Republish attempt after a completed round, simulated legacy publication and two voice rounds |
| Stale shortlist and stranded booking | Stale approval holds new advancement, link actions and invitation dispatch. Existing appointments remain visible. Shortlist replacement requires resolution of downstream commitments. Recruiters can revoke a booking, release its slot and prepare a cancellation notice for approval. | Score correction, blocked advance and booking mutation, refusal to drop a booked finalist, idempotent revocation, cancellation draft and refreshed approval |

Existing advance history is retained. Incomplete historical advances place subsequent decisions on hold and are surfaced by the read-only workflow exception report. Score and weight edits also carry expected previous values to prevent overwriting another reviewer’s changes. Completed round marks remain protected after a decision.

Primary implementation files are [plans.py](../backend/interview_mvp/plans.py), [rounds.py](../backend/interview_mvp/rounds.py), [assessment.py](../backend/interview_mvp/assessment.py), [identity.py](../backend/interview_mvp/identity.py), [assessment_analysis.py](../backend/interview_mvp/assessment_analysis.py), [scheduling.py](../backend/interview_mvp/scheduling.py) and [invitations.py](../backend/interview_mvp/invitations.py). Regressions are in [test_readiness_workflow.py](../tests/test_readiness_workflow.py) and the existing hiring-plan, round-type and phase-C test modules.

## 2. Milestone 0 verification

| Check | Evidence |
| --- | --- |
| Clean dependency installation | Fresh Python 3.14 virtual environment, `pip install --require-hashes -r requirements-dev.txt` succeeded. `pip check` found no broken requirements. |
| Targeted workflow verification | 20 tests passed in the initial focused run. |
| Full regression suite | Final post-revision run passed **113 tests** in 162.12 seconds. One dependency deprecation warning reports that Starlette's TestClient is moving away from httpx. |
| Frontend syntax | All 10 JavaScript files passed `node --check` after the final source changes. |
| Page entry points | Local TestClient returned HTTP 200 for the staff, assessment, written-round and booking pages. Real browser and media-device testing remains part of Milestone 2. |
| Fresh and legacy schemas | Tests create a fresh database and exercise the existing schema-10 migration fixture. Current schema remains 15, with no new migration required for these fixes. |
| Isolated restore | Schema-15 synthetic fixture with two queued assessment jobs was backed up and restored in about 0.039 seconds. Nine key tables were compared row-for-row. Integrity and foreign-key checks passed. This measures one small fixture. |
| Staging exception report | Read-only inspection returned zero incomplete advances, retired sessions, stale approvals and booking exceptions on the existing staging database. The previous staging baseline contained zero assessment sessions and bookings. |

### Reproduce

From the Interview Management System directory, use a dedicated PowerShell session and an unused virtual environment path.

```powershell
$reviewVenv = Join-Path ([System.IO.Path]::GetTempPath()) ('ims-readiness-venv-' + [guid]::NewGuid().ToString('N'))
python -m venv $reviewVenv
$reviewPython = Join-Path $reviewVenv 'Scripts\python.exe'
& $reviewPython -m pip install --require-hashes -r requirements-dev.txt
& $reviewPython -m pip check
Get-ChildItem Env: | Where-Object Name -Like 'INTERVIEW_*' | ForEach-Object { Remove-Item -LiteralPath ('Env:' + $_.Name) }
$env:PYTHONDONTWRITEBYTECODE = '1'
$testBase = Join-Path ([System.IO.Path]::GetTempPath()) ('ims-readiness-tests-' + [guid]::NewGuid().ToString('N'))
& $reviewPython -m pytest tests -q -p no:cacheprovider --basetemp $testBase
Get-ChildItem -LiteralPath 'frontend' -Filter '*.js' -File | ForEach-Object {
    node --check $_.FullName
    if ($LASTEXITCODE -ne 0) { throw "Invalid JavaScript in $($_.Name)" }
}
```

The environment-variable removal is local to the test shell. The tests use synthetic data, temporary databases and controlled providers.

### Source identity

- Parent repository HEAD at verification was `9fad6bb`. The Interview Management System directory remains untracked.
- Final source fingerprint for 104 files was `4e132fc51887749824fe86506d6e181b747cfc864dab8faa9fe5b0d1f437cdcc`. It identifies the current working source.
- Development dependency lock SHA-256 was `b74ed8077b4821b335bb217715ec13a3beb02f9a118844855e7acea294701003`.

The fingerprint combines UTF-8 relative paths, a null separator and the SHA-256 bytes of each file, in ascending path order. Included paths are `backend`, `frontend`, `interview_mvp`, `tests` and `staging`, with source extensions `.py`, `.js`, `.css`, `.html`, `.sql`, `.ps1`, `.json` and `.yaml`, plus the root requirements inputs and locks. Hidden files and Python cache directories are excluded.

## 3. Operator workflow exception report

The new command opens the specified SQLite database in read-only mode without migrating it.

```powershell
python -m interview_mvp --db .local/staging/recruiting.db audit-workflow
```

It returns aggregate counts and opaque record identifiers for incomplete advances, retired sessions, stale approvals and booking exceptions. Restrict the full output to authorized operators. Resolve each historical case using its recorded evidence and approval process.

## 4. Remaining decisions and release boundary

- A reviewed source-control baseline and pilot owner decisions are still open under Milestone 0. The parent repository contains other projects, so the repository location and initial commit need to be established deliberately.
- The six confirmed workflow regressions have implementation coverage. The dedicated final hire approval, explicit candidate reassessment and individual interviewer accounts are Milestone 3 work. Completed rounds enter final review. Voice question publication is blocked for active cohorts to protect their existing decisions.
- Real-device photo and recording behavior and full media validation remain Milestone 2 work. Provider delivery, hosted environment, representative recruiting evaluation and the pilot release gates remain open.

Verification was performed in isolated local environments. No live email was dispatched and no staging database records were altered.
