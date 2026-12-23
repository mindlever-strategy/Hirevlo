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
| `INTERVIEW_CONTACT_EMAIL` | The address behind "Book a demo". Without it, a hosted site sends `/`, `/pricing` and `/trial` to `/app`, so a placeholder address is never published. |
| `INTERVIEW_COMPANY_ADDRESS`, `INTERVIEW_LEGAL_DATE` | The registered address, and the date (`YYYY-MM-DD`) the owner approved `frontend/terms.html` and `frontend/privacy.html`. Set both or neither. Without them a hosted site has no `/terms`, `/privacy` or trial sign-up. A local site shows both pages marked as drafts. |

`serve --host 0.0.0.0` (or any non-loopback address) refuses to start without an HTTPS `INTERVIEW_PUBLIC_ORIGIN`.
Unsafe settings stop the server with exit code 2 and a message before anything listens.

## Staff accounts

```powershell
python -m interview_mvp --db DB create-owner USERNAME    # the product owner's account for /admin; asks for a password
python -m interview_mvp --db DB enroll-mfa USERNAME      # prints a key and an otpauth:// link, asks for the first code
python -m interview_mvp --db DB reset-mfa USERNAME       # lost phone: the account must enrol again
python -m interview_mvp --db DB disable-user USERNAME    # ends all of the account's sessions at once
python -m interview_mvp --db DB enable-user USERNAME
python -m interview_mvp --db DB revoke-sessions USERNAME
```

Sign-in failures (wrong password, wrong or reused code, unknown or disabled account) all return the same message.
A code can be used once; codes from the previous and next 30-second step are accepted for clock drift. With MFA
required, an account that has not enrolled gets 403 and a message to ask an administrator to enrol it.

## Database, files and backups

A hosted site uses PostgreSQL (`INTERVIEW_DATABASE_URL`) and keeps uploaded files in S3 (`INTERVIEW_BLOB_STORE`). The pilot
host sets both up: see `staging/Pilot Host Guide.md` and `docs/Backup and Restore.md`. SQLite is the default for local use
only; there, uploaded files are stored inside the database file.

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

## Customers, offers and the admin screens

| Address | Who it is for |
|---|---|
| `/`, `/pricing` | Visitors. Someone signed in goes from `/` to their own screens; `/home` always shows the landing page |
| `/app` | Hiring teams |
| `/admin` | The product owner. Always needs an authenticator, whatever `INTERVIEW_STAFF_MFA` says |
| `/terms`, `/privacy` | Linked from the public, trial and candidate pages once approved (see Settings) |
| `/trial` | A visitor asks for a free trial. The emailed `/trial/...` link works once, for 24 hours, and sets up the account |
| `/setup/...` | A new person's one-time setup link: works once, for 72 hours, 12-character password and authenticator |

- **Start:** run `create-owner`, then `enroll-mfa` for the same username. Use a separate account: an owner cannot do hiring work.
- **Trials from the website** need email sending. The company and its first person are created only when the emailed link is used.
  One trial per company email domain; personal and throwaway addresses are refused. Per day: 3 requests per address, 5 per network,
  50 in all (constants in `trials.py`). While email is off or paused, `/trial` shows the contact address instead.
- **Add a customer** in `/admin` and send them the setup link yourself. That link is not emailed. A new link also resets a lost password or phone.
- **Team:** each opening needs a recruiter and a different hiring manager. The customer creates the opening; assign the second person with "Change team".
- **Offers:** a customer's first opening is a trial. Later openings can't invite candidates until you choose an offer. The agreed
  price is stored with the opening, so changing the list prices (`offers.py` and `frontend/prices.js`, kept equal by a test) does not alter it.
- **Resumes on a trial:** 50 per company, over all its openings, because the AI reads each one (`TRIAL_RESUMES` in `offers.py`, `resumes` in
  `prices.js`). Replaced files count, and erasing a candidate doesn't give the place back. The cap ends when any opening gets a paid offer;
  to lift it for free, set Single opening at $0 with a reason.
- **Screenings on a trial:** each uploaded resume can be screened 3 times (`SCREENINGS_PER_RESUME`), for example after the criteria change.
  Running a failed screening again doesn't count. The limit ends with a paid offer too.
- **Teammates:** an opening's recruiter invites people on its Overview tab, under Team (`team.py`). The setup link goes only to the invited
  person's inbox; the recruiter never sees it. Only addresses at the company's own email domains are accepted, 20 emails a day per company.
  You can still add anyone from `/admin`.
- **Upgrades:** the opening's recruiter asks on its Overview tab, at list price. It shows under "Needs you" in `/admin`. Approve it at that
  price or lower, or decline it with a reason the team sees. It starts on approval; collect the payment yourself. The app doesn't email you about requests.
- **What counts:** a candidate counts once per opening, on first submitting a voice, written or take-home round, or booking an
  interview. Eligibility questions and resume screening are free. At a limit only new invitations stop.
- **Accounts from before this change** belong to the "Internal" company, with no limit and no charge.
- **Privacy:** the admin screens show counts and staff accounts, never candidate details.
