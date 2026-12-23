# Backup and Restore

On AWS the app uses PostgreSQL (RDS) and keeps uploaded files in S3. Backups hold candidate data: treat them with the same
care as the live database. Backups of a local SQLite database work differently; see the last section.

Setup: `staging/pilot-host-stack.yaml`. Code: `backend/interview_mvp/prepare_database.py`, `backup.py` (the erasure log).

## What is backed up

| What | How | Kept |
|---|---|---|
| Database | RDS does it by itself: any second of the last 30 days, up to about 5 minutes ago | `BackupRetentionDays` (30, at most 35) |
| Uploaded files | The files bucket keeps a deleted or replaced file as an old version | `BackupRetentionDays` after deletion |
| Erasure log | One small JSON object per erasure in the backup bucket, and a line on the host | `ErasureLogRetentionDays` (180) |
| Manual and final snapshots | Only when you take one, or delete the stack | **Until you delete them** |

The instance has no RDS rights and cannot delete old file versions or erasure-log entries, so someone who takes over the
host cannot remove the backups.

**An erased candidate's data stays in backups for up to 30 days.** The privacy notice promises 60 at most, so delete every
manual snapshot within 30 days.

Check now and then that `LatestRestorableTime` is a few minutes ago:

```powershell
aws rds describe-db-instances --db-instance-identifier <DatabaseId> --query "DBInstances[0].[LatestRestorableTime,BackupRetentionPeriod]"
```

## Erasure and restore

`erase-candidate` records each erasure outside the database, holding **only application ids and the time**. It is written
inside the erasure's transaction: if the log cannot be written, the erasure rolls back and can simply be run again.

After a restore, `reapply-erasures` erases every logged application the restored database still holds. The raw inbound
messages were already deleted at the provider, so it does not call the provider again.

If an application cannot be erased again (for example a task was `running` at that moment), the command exits with status 3
and lists it under `failed`. Keep the services stopped, resolve it, and run it again until it reports no failures.

## Restoring the live database

RDS never overwrites a database: it creates a new one beside the old one. The names in `<...>` are stack outputs.

1. On the host, stop the app: `sudo systemctl stop ims-worker ims-api`. Visitors see "The hiring site is restarting".
2. From your computer, create the restored database (10 to 30 minutes) and get its address:

   ```powershell
   aws rds restore-db-instance-to-point-in-time --source-db-instance-identifier <DatabaseId> --target-db-instance-identifier ims-restored-20270124 --restore-time 2027-01-24T09:55:00Z --db-subnet-group-name <DatabaseSubnetGroup> --vpc-security-group-ids <DatabaseSecurityGroupId> --no-publicly-accessible --deletion-protection --copy-tags-to-snapshot
   ```

   ```powershell
   aws rds wait db-instance-available --db-instance-identifier ims-restored-20270124
   ```

   ```powershell
   aws rds describe-db-instances --db-instance-identifier ims-restored-20270124 --query "DBInstances[0].[Endpoint.Address,BackupRetentionPeriod]"
   ```

3. On the host, put that address in `IMS_DB_HOST` in `/etc/ims/bootstrap.env`, then prepare the restored database. **Do not
   run bootstrap yet: it starts the worker, which could send old emails again.**

   ```bash
   cd /opt/ims/app && sudo /opt/ims/venv/bin/python -m interview_mvp.prepare_database
   ```

4. With the `ims` helper from the Pilot Host Guide (step 5), hold all email, erase again, and look for problems:

   ```bash
   ims pause-email --reason "restored to 2027-01-24 09:55 UTC"
   ims reapply-erasures
   ims audit-workflow
   ```

   `failed` must be empty. The audit can list a stale approval when an erased candidate was on an approved shortlist:
   that shortlist needs approving again.
5. Start the app: `sudo systemctl start ims-api ims-worker`, and check the dashboard. Open a resume: a file deleted between
   the restore time and now is missing until you restore its old version in the files bucket. Never do that for a candidate
   who was erased.
6. Email stays paused, because the restored database does not know what was sent after that time. Compare queued and recent
   email with the provider's sending records, then `ims resume-email --reason "..."`.
7. The restored database is outside the stack. Keep the old one until the restore is accepted, then plan how to bring the
   new one under the stack (CloudFormation resource import) or keep managing it by hand. Until then, don't change database
   parameters in the stack.

## Restore drill (before the first real candidate, then every few months)

Do steps 2 to 4 with a restore time of an hour ago, in a quiet hour with the app stopped, then put the original address back
in `IMS_DB_HOST`, run `prepare_database` again and start the app. (Both databases use the same erasure log. The drill leaves
the live database unchanged except for a new password for the services' login.) Check that `failed` is empty and that
candidates erased in the last hour are gone. Then turn off deletion protection on the drill database and delete it without a final
snapshot. Record the date and result in the pilot log.

This sequence was rehearsed locally on PostgreSQL 16 on 23 December 2026 with made-up data. It has not been run on AWS yet.

## Local SQLite databases

`python -m interview_mvp --db FILE backup`, `list-backups` and `restore` cover SQLite only, and refuse to run when
`INTERVIEW_DATABASE_URL` is set. A backup is a checked, compressed copy of the database (which on SQLite includes every
uploaded file) and the agent checkpoints, in the folder or bucket named by `INTERVIEW_BACKUP_URL` (`file:///directory`, or
`s3://bucket/prefix` with `INTERVIEW_BACKUP_KMS_KEY`). A folder store keeps `INTERVIEW_BACKUP_RETENTION_DAYS` (30).
`restore` needs `--force` to replace an existing database, keeps the old files as `*.pre-restore-<time>`, pauses email and
reapplies erasures by itself. Tests: `tests/test_backup.py`.
