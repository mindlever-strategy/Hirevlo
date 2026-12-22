# Backup and Restore

The pilot runs on one EC2 host with SQLite on an encrypted volume. With SQLite every uploaded file (resumes, audio,
identity images, take-home uploads) is stored inside the database file, so **a backup of the database is a backup of
all candidate data**. Treat backups with the same care as the live database.

Code: `backend/interview_mvp/backup.py`. Units: `staging/pilot-host/ims-backup.service` and `ims-backup.timer`.
Tests: `tests/test_backup.py`.

## What a backup is

Every night `python -m interview_mvp --db /var/lib/ims/recruiting.db backup`:

1. Takes an online copy of the database with SQLite's backup API while the web and worker services keep running.
   The copy is one consistent committed state. Writers wait for the copy (their busy timeout is 15 s), so it runs at
   night.
2. Copies the screening agent's checkpoint store (`agent-checkpoints.sqlite`, or `INTERVIEW_AGENT_CHECKPOINT_PATH`)
   the same way, if it exists. The two files are copied one after the other, not atomically together; a checkpoint
   only lets an interrupted agent run resume, so a small gap between them is harmless.
3. Checks each copy (`PRAGMA integrity_check`; the database's schema version must be one this release knows) and
   records its SHA-256.
4. Compresses each copy (gzip) and uploads it, then writes `manifest.json` last. A backup without a manifest is
   incomplete and is never restored.
5. Copies any erasure-log entries the store lacks (see below). On S3, retention is the bucket's lifecycle rule; a
   folder store is pruned here.

The working copies are made in a temporary folder beside the database (same encrypted volume) and deleted at the end.

Layout in the store:

```
<prefix>/backups/20261220T023000Z-1a2b3c/database.sqlite.gz
<prefix>/backups/20261220T023000Z-1a2b3c/agent-checkpoints.sqlite.gz
<prefix>/backups/20261220T023000Z-1a2b3c/manifest.json
<prefix>/erasures/20261221T101500Z-<entry id>.json
```

## Settings

Put these in `/etc/ims/ims.env` (root-only, read by systemd for every ims unit). Operator commands must run with the
same settings: `erase-candidate` writes to the erasure log in the store, so it needs them too. Run them as the ims
user with the file loaded, for example:

```sh
sudo systemd-run --uid=ims --gid=ims --pty --wait --collect -p EnvironmentFile=/etc/ims/ims.env \
  -p WorkingDirectory=/opt/ims/app /opt/ims/venv/bin/python -m interview_mvp --db /var/lib/ims/recruiting.db list-backups
```

An erasure run without `INTERVIEW_BACKUP_URL` is still written to the local log, and the next nightly backup copies it
to the store.

| Setting | Value |
|---|---|
| `INTERVIEW_BACKUP_URL` | `s3://<BackupBucket>/pilot` in production (the pilot-host stack output). `file:///path` only for tests and drills (no encryption of its own). |
| `INTERVIEW_BACKUP_KMS_KEY` | The stack's DataKey ARN. Required for `s3://`: every object is written with SSE-KMS under it, and the backup fails if S3 does not report `aws:kms`. |
| `INTERVIEW_BACKUP_RETENTION_DAYS` | Default `30`. Prunes a folder store; on S3 keep it equal to the stack's `BackupRetentionDays`. |
| `INTERVIEW_ERASURE_LOG_PATH` | Default `erasure-log.jsonl` beside the database. |

The backup covers the SQLite pilot. With `INTERVIEW_DATABASE_URL` set (PostgreSQL) `backup` and `restore` refuse;
use RDS snapshots there. `reapply-erasures` works on both.

### S3 bucket and permissions

`staging/pilot-host-stack.yaml` creates the bucket: public access blocked, default SSE-KMS under the stack's key,
TLS-only policy, versioning on, and a lifecycle rule that expires objects (and noncurrent versions) after
`BackupRetentionDays` (default 30). The instance role can put, get and list, **but not delete**: a compromised host
cannot remove earlier backups. So on S3 the backup command never deletes anything; the lifecycle rule enforces
retention. The role also needs `kms:GenerateDataKey` and `kms:Decrypt` on the key.

## Retention: 30 days

- Backups are kept for 30 days. On S3 the lifecycle rule expires each object 30 days after it was written (and its
  noncurrent versions 30 days later). With a folder store, `backup` deletes backups older than
  `INTERVIEW_BACKUP_RETENTION_DAYS` (never the newest complete one) and incomplete ones older than a day.
- A stopped timer on S3 means backups keep expiring with none replacing them: watch for failed runs (below).
- **An erased candidate's data stays in backups taken before the erasure until those backups age out: at most 30
  days.** The privacy notice must say so. A restore never brings an erased candidate back (next section).
- Erasure-log entries expire on the same 30-day lifecycle on S3 (32 days in a folder store). An entry is always
  written after every backup that predates its erasure, so it outlives them. The local log holds only application ids
  and times and is not pruned.

## Erasure and restore

`erase-candidate` records each erasure outside the database: one small JSON object per erasure in
`<prefix>/erasures/` and one line in the local log, holding **only application ids and the time** — never names,
emails or other candidate content. It is written inside the erasure's transaction: if the log cannot be written, the
erasure rolls back and can simply be run again (it fails closed when S3 is unreachable).

`restore` runs `reapply-erasures` automatically: every logged application that the restored database still holds is
erased again (local log and store entries together). The raw inbound messages were deleted at the provider by the
first erasure, so the re-erasure does not call the provider. The re-erasure is not logged again.

If an application cannot be erased again (for example a task that was `running` when the backup was taken), the
command exits with status 3 and lists it under `erasures.failed`. Keep the services stopped, resolve it, and run
`python -m interview_mvp --db ... reapply-erasures` until it reports no failures.

## Checking that backups run

```sh
systemctl list-timers ims-backup.timer          # next and last run
journalctl -u ims-backup.service --since -2d    # the manifest is printed as JSON on success
# list-backups, run as shown under Settings (systemd-run with /etc/ims/ims.env)
```

A failed backup leaves the service in the `failed` state (`systemctl --failed`). The timer has `Persistent=true`, so
a night missed while the host was off runs at the next boot.

## Restore drill (monthly, and before the pilot starts)

Restore into a scratch path on the host; the live database is not touched. Run each command as shown under Settings
(as the ims user, with `/etc/ims/ims.env` loaded).

1. `list-backups` and pick last night's backup id.
2. Restore into a scratch folder on the encrypted volume:
   ```sh
   python -m interview_mvp --db /var/lib/ims/drill/recruiting.db restore <backup-id>
   ```
   The output shows the backup id, schema version, the files restored, `email_paused: true`, the erasures reapplied,
   and the `workflow_exceptions` report (same as `audit-workflow`).
3. Check: the command exited 0; `erasures.failed` is empty; every application erased since the backup appears under
   `erasures.erased_again` (compare with the erasure log); the workflow report has no new findings.
4. Optionally start a web process on another port against the drill copy and sign in to look at one opening.
5. Delete the drill folder: `rm -rf /var/lib/ims/drill`. Record the date, backup id and result in the pilot log.

The automated version of this drill is `tests/test_backup.py` (restore round trip, consistency under writes,
corruption refused, overwrite refused, erasure reapplied, checkpoints included, stubbed S3 with SSE-KMS).

## Restoring the live database

1. Stop the services and the timer: `systemctl stop ims-backup.timer ims-worker ims-api`.
2. Load the settings and run:
   ```sh
   python -m interview_mvp --db /var/lib/ims/recruiting.db restore <backup-id> --force
   ```
   Without `--force` the restore refuses to touch an existing database. With `--force` it still refuses while
   anything holds the database. It downloads and verifies everything **before** replacing anything; a corrupted or
   altered backup (checksum, integrity or schema mismatch) is refused and nothing changes.
3. The current files (database, its `-wal`/`-shm`/`-journal`, agent checkpoints) are kept beside it as
   `*.pre-restore-<time>`. They hold candidate data: delete them once the restore is accepted.
4. The restore **pauses all outgoing candidate email**: the restored database does not know what was sent after the
   backup was taken. Before `resume-email`, reconcile queued and recent email tasks against the provider's sending
   records so nothing is sent twice.
5. Start the services (`systemctl start ims-api ims-worker ims-backup.timer`) and check the dashboard.
