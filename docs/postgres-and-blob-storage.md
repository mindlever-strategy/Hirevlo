# PostgreSQL and blob storage

SQLite stays the default for local use; everything here takes effect once `INTERVIEW_DATABASE_URL` is set. The AWS host always uses
PostgreSQL and S3: `python -m interview_mvp.prepare_database` migrates it and gives the services a limited login
(`staging/Pilot Host Guide.md`).

## Settings

| Variable | Meaning |
| --- | --- |
| `INTERVIEW_DATABASE_URL` | `postgresql://…` selects PostgreSQL (the application's login role). Unset: SQLite file as before. |
| `INTERVIEW_DATABASE_MIGRATE_URL` | Optional owner/DDL connection used only by `migrate` and start-up migration. Defaults to the URL above. |
| `INTERVIEW_DATABASE_SCHEMA` | Schema to use (default: the role's search path). |
| `INTERVIEW_DATABASE_POOL_MAX` | Pool size per process (default 10). |
| `INTERVIEW_DATABASE_APP_ROLE` | After migrating, grant this role read/write on the tables, **no UPDATE/DELETE on `audit_events` or `release_control_events`**, and execute on `ims_redact_audit_event` (how erasure redacts the audit trail). |
| `INTERVIEW_DATABASE_SERIALIZE_WRITES=1` | Safety valve: one writer at a time (advisory lock), SQLite-like. Off by default. |
| `INTERVIEW_BLOB_STORE` | Empty: resumes, audio, identity images and uploads stay in table columns. `file:///dir` (dev/tests) or `s3://bucket/prefix` (SSE-KMS; `INTERVIEW_BLOB_KMS_KEY_ID` names the key). Only used with PostgreSQL. |
| `INTERVIEW_BACKGROUND_WORK` | `in_process` (default: the API runs the worker loops) or `external` (the API only serves requests; run `worker` processes). |

## Commands

(`--db` names the SQLite file and goes before the command; with PostgreSQL it holds no data (the local outbox folders beside it are still used if you enable them).)

```powershell
python -m interview_mvp migrate                   # apply pending PostgreSQL migrations (idempotent, advisory-locked)
python -m interview_mvp serve --external-workers  # stateless API, no background loops
python -m interview_mvp worker                    # one worker process; run as many as you like (FOR UPDATE SKIP LOCKED)
python -m interview_mvp --db path\to\recruiting.db copy-to-postgres --target-url postgresql://… --schema ims [--blob-store s3://bucket/prefix]
```

`copy-to-postgres` is one-off. It refuses a non-empty target, copies in one transaction, then reads every table (and every
blob) back and compares row counts and an order-independent checksum. Any mismatch rolls the copy back and deletes the
objects it uploaded. Stop the SQLite application first; the source must be at the latest SQLite schema version.

## How it fits together

- `Database.connect(write=)` is the only seam. `PostgresDatabase` (psycopg 3 + pool) translates the application's SQLite-flavoured SQL
  (`?` placeholders, `COLLATE NOCASE`, `json_extract`) and returns rows that read like `sqlite3.Row`.
- Migrations: `migrations/postgres/NNN_name.sql`, numbered like the SQLite ones. `017_baseline.sql` equals SQLite migration 17;
  later SQLite migrations need a same-numbered PostgreSQL file (start-up refuses to run otherwise). Applied versions and checksums are in
  `schema_migrations`; editing an applied file is an error. Do not renumber SQLite migrations.
- `rowid`: tables keep an identity column named `rowid` so the existing `ORDER BY rowid` works. Result rows hide it, like SQLite's `SELECT *`.
- `tasks.payload/result`, `screening_results.result` and `agent_results.result` are JSONB; they are read back as text so code is unchanged.
  JSON key order and whitespace are therefore normalised by PostgreSQL.
- Case-insensitive uniqueness uses an ICU collation named `nocase`. Nondeterministic collations do not support `LIKE` before PostgreSQL 18.
- Concurrency: SQLite's global write lock is replaced by READ COMMITTED plus row locks. `opening_for` and `application_for` lock the
  opening/application row in write transactions (`connection.row_lock`), which serialises staff and candidate actions per record. Slot booking
  locks the slot. The worker claims with `FOR UPDATE SKIP LOCKED`. `audit_events` stays append-only (triggers plus the role grants).
- Blobs: the table keeps `blob_key` (`<kind>/<row key>/<sha256>`) and the digest; objects are immutable, reads verify the digest, downloads
  still go through the authenticated opening-scoped routes. Erasure and identity-image expiry delete the objects inside the transaction, so
  a failed delete aborts the erasure.
- Sign-in and invalid-link throttles are counted in `failure_counters` on PostgreSQL so several API instances share them (SQLite keeps them in memory).

## Running the tests

```powershell
docker compose up -d --wait postgres                       # 127.0.0.1:55432, user/db/password ims_test, data in memory
python -m pytest -q tests                                   # SQLite; PostgreSQL-specific tests also run if the server is reachable
$env:INTERVIEW_TEST_BACKEND = "postgres"; python -m pytest -q tests                      # the whole suite on PostgreSQL
$env:INTERVIEW_TEST_BACKEND = "postgres"; $env:INTERVIEW_TEST_BLOBS = "disk"; python -m pytest -q tests   # ...with files in a blob store
python tools/run_tests.py both                              # both databases, in parallel groups
docker compose down
```

Each test gets a private schema on PostgreSQL (dropped afterwards). Tests marked `sqlite_only` inspect SQLite internals and are skipped there.
A PostgreSQL run stops with an error when the server can't be reached.
`INTERVIEW_TEST_POSTGRES_URL` points the tests at another server. Nothing in the tests calls AWS: the S3 store is tested with a fake client.
