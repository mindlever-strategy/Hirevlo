# Running the app for a hosted pilot

The local defaults stay as they were: `python -m interview_mvp serve` binds `127.0.0.1` and needs none of this. These
settings apply once the app is reachable by candidates.

## Settings

| Setting | Meaning |
|---|---|
| `INTERVIEW_PUBLIC_ORIGIN` | The address candidates and staff use, e.g. `https://hiring.example.com`. Must be HTTPS unless it is a loopback address, with no path. Emailed links use it, cookies become secure, HSTS is sent. |
| `INTERVIEW_ALLOWED_HOSTS` | Extra comma-separated Host names to accept. The origin's host is always accepted; other hosts get 400. `*` is refused. |
| `INTERVIEW_TRUSTED_PROXIES` | Addresses whose `X-Forwarded-*` headers are trusted. Default `127.0.0.1` (Caddy on the same machine). `*` is refused. |
| `INTERVIEW_UPLOAD_SCANNER` | `clamd://127.0.0.1:3310` to scan every upload with ClamAV before it is stored, or `disabled`. A hosted start refuses to run without this setting. Flagged files are rejected; when the scanner cannot answer, uploads fail with 503 and nothing is stored. |
| `INTERVIEW_STAFF_MFA` | `required` or `optional`. Unset means required when the origin is a non-loopback HTTPS address. |
| `INTERVIEW_SCREENING_MODE` | `shadow` for the pilot: recruiters see the single-call screening; the agent's result is stored and compared (see `docs/screening-agent.md`). |
| `INTERVIEW_AGENTS` | Which agents prepare work for the approval inbox. Empty (the default) keeps them all off. See `docs/agents.md`. |
| `INTERVIEW_WORKING_HOURS` | When the scheduling agent may offer interviews, e.g. `10:00-18:00+05:30`. |
| `INTERVIEW_METRICAI`, `METRICAI_API_KEY` | `usage` and a key report model usage (never content) to MetricAI. Off by default; the privacy review must list it first. |

`serve --host 0.0.0.0` (or any non-loopback address) refuses to start without an HTTPS `INTERVIEW_PUBLIC_ORIGIN`.
Unsafe settings stop the server with exit code 2 and a message before anything listens.

## Staff accounts

```powershell
python -m interview_mvp --db DB enroll-mfa USERNAME      # prints a key and an otpauth:// link, asks for the first code
python -m interview_mvp --db DB reset-mfa USERNAME       # lost phone: the account must enrol again
python -m interview_mvp --db DB disable-user USERNAME    # ends all of the account's sessions at once
python -m interview_mvp --db DB enable-user USERNAME
python -m interview_mvp --db DB revoke-sessions USERNAME
```

Sign-in failures (wrong password, wrong or reused code, unknown or disabled account) all return the same message.
A code can be used once; codes from the previous and next 30-second step are accepted for clock drift. With MFA
required, an account that has not enrolled gets 403 and a message to ask an administrator to enrol it.

## Files and backups on SQLite

With SQLite, uploaded files (resumes, recordings, identity photos, take-home work) are stored inside the database
file. The object store (`INTERVIEW_BLOB_STORE`) is available only with PostgreSQL. On a SQLite pilot host, the
encrypted data volume holds all candidate data, and a database backup is a backup of the files too.

## Dress rehearsal

```powershell
python -m interview_mvp.rehearsal --out rehearsal-evidence.md --db PATH_TO_PILOT_DB
```

Runs the scenario tests behind each pilot control (access scope, MFA, approvals and duplicate sends, pauses, worker
restarts, duplicates, model failures, identity codes, failed recordings, accommodations, bookings, decisions,
erasure, verification-code delivery, backup and restore, shadow screening), plus the read-only workflow audit of the database, and writes one evidence file. Exit
code 0 only when every scenario passed and the audit found nothing. The owner checks at the end (devices, SES, privacy
review, labels, restore drill, sign-off) stay unticked until people confirm them. `--backend postgres` swaps the SQLite-only
backup tests for the tests that only apply to PostgreSQL.
