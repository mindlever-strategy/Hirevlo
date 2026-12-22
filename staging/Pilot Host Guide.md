# Pilot Host Guide

How to put the Interview Management System on one small AWS EC2 instance for the limited pilot (one opening,
10-20 consenting applicants), check it, keep it up to date and take it down again.

Everything here uses placeholders: `hiring.example.com` for the pilot address, `example.com` for the mail domain,
`i-0123456789abcdef0` for the instance. Keep your real values (domain, account id, addresses) out of this repository:
it is public. Put them in `.local/` (ignored by git).

Deploying creates billed AWS resources and needs the owner's approval first.

## What gets built

`staging/pilot-host-stack.yaml` (CloudFormation) creates:

| Resource | Notes |
|---|---|
| EC2 `t4g.small`, Amazon Linux 2023 arm64 | IMDSv2 only, no SSH key, no port 22. Administered with SSM Session Manager. |
| Root disk (gp3, 20 GiB) | Encrypted with the stack's KMS key. OS, code, virtual environment, ClamAV signatures, a 2 GiB swap file, Caddy's certificates. |
| Data volume (gp3, 20 GiB) at `/var/lib/ims` | Encrypted with the stack's KMS key. **Kept when the stack is deleted.** Holds `recruiting.db`, which on SQLite contains every uploaded file (resumes, recordings, identity photos, take-home work), and the agent checkpoint file. |
| KMS key + alias `alias/<stack>-data` | Rotation on. **Kept when the stack is deleted**, so backups stay readable. |
| Backup bucket | SSE-KMS with the stack key, public access blocked, versioning, objects and old versions expire after 30 days. The instance can put, get and list, but not delete. |
| Security group | In: 443 (from `AllowedHttpsCidr`), 80 (Let's Encrypt challenge and the redirect to HTTPS). Out: 443 and 80 only. |
| Instance role | SSM core; Bedrock `InvokeModel` for the listed model ids only; SES send from the configured identity and configuration set (plus, if given, the SES event queue and the `inbound/` reply objects); Transcribe jobs and the `assessment-audio/` prefix of the Transcribe bucket; the backup bucket; the stack key. |
| Elastic IP | The address the DNS A record points at. |
| CloudWatch alarm | Recovers the instance onto healthy hardware after a system status-check failure. |

On the instance, `staging/pilot-host/bootstrap.sh` installs Python 3.14 (the version the lock files are compiled
for), Caddy 2.11.9 (checksum-pinned), ClamAV 1.5 with `freshclam`, builds `/opt/ims/venv` from the hash-locked
`requirements-staging.txt` (and `requirements-dev.txt`, whose test tools the dress rehearsal needs), mounts the data
volume and starts:

| Unit | What it runs |
|---|---|
| `caddy.service` | HTTPS for `hiring.example.com`, proxy to `127.0.0.1:8031`, 46 MiB request limit, HTTP → HTTPS redirect, 421 for any other Host header. No access log (candidate links carry tokens). |
| `ims-api.service` | `python -m interview_mvp --db /var/lib/ims/recruiting.db serve --host 127.0.0.1 --port 8031 --external-workers` as user `ims`. |
| `ims-worker.service` | `python -m interview_mvp --db /var/lib/ims/recruiting.db worker` as user `ims` (exactly one). |
| `clamd@scan.service` | ClamAV on `127.0.0.1:3310` only (`INTERVIEW_UPLOAD_SCANNER=clamd://127.0.0.1:3310`). |
| `clamav-freshclam.service` | Signature updates every 2 hours. |
| `ims-backup.timer` | Nightly encrypted backup to the backup bucket at 02:30 UTC (`docs/Backup and Restore.md`). |

The app units run with `NoNewPrivileges`, `ProtectSystem=strict` (only `/var/lib/ims` writable), `PrivateTmp` and
the rest of the usual systemd sandboxing. Settings come from `/etc/ims/ims.env` (root-only, no secrets; template:
`staging/pilot-host/ims.env.example`).

## Before you start

1. **Code on the branch you deploy.** The host clones the repository, so `staging/pilot-host/`, `deployment.py`,
   `scanning.py`, `mfa.py`, `rehearsal.py` and migration 019 must be committed and pushed. Prefer deploying a tag
   (for example `pilot-2027-01-10`) over a branch, so you know exactly what runs.
2. **Same Region for everything.** Deploy this stack in the Region of `staging/ses-stack.yaml`,
   `staging/assessment-transcribe-stack.yaml` and the SES identity. The role's SES permissions name this Region.
3. **Bedrock model access** is enabled in that Region for every model the app will call.
4. **Tools on your computer:** AWS CLI v2 signed in to the pilot account with rights to create the resources above,
   and the Session Manager plugin for the AWS CLI.
5. **Session Manager logging.** If the account sends Session Manager transcripts to S3 or CloudWatch, the TOTP secret
   printed by `enroll-mfa` will be in those logs. Either do the enrolment step with logging off, or treat those logs
   as secrets and delete the transcript afterwards.
6. Collect the outputs you will pass in: the SES stack's `ConfigurationSet`, `InboundBucket` and queue ARN, and the
   Transcribe stack's `TranscriptionBucket`.

## 1. Create the stack

Write the parameters to `.local\pilot-host-params.json` (not committed):

```json
[
  {"ParameterKey": "DomainName", "ParameterValue": "hiring.example.com"},
  {"ParameterKey": "AcmeEmail", "ParameterValue": "ops@example.com"},
  {"ParameterKey": "VpcId", "ParameterValue": "vpc-0123456789abcdef0"},
  {"ParameterKey": "SubnetId", "ParameterValue": "subnet-0123456789abcdef0"},
  {"ParameterKey": "BedrockModelIds", "ParameterValue": "amazon.nova-lite-v1:0,amazon.nova-2-lite-v1:0"},
  {"ParameterKey": "BedrockInferenceProfileIds", "ParameterValue": "us.amazon.nova-lite-v1:0,us.amazon.nova-2-lite-v1:0"},
  {"ParameterKey": "SesIdentity", "ParameterValue": "example.com"},
  {"ParameterKey": "SesConfigurationSet", "ParameterValue": "interview-mvp-stage-outbound"},
  {"ParameterKey": "SesEventQueueArn", "ParameterValue": "arn:aws:sqs:us-east-1:111122223333:interview-mvp-stage-events"},
  {"ParameterKey": "SesInboundBucket", "ParameterValue": "the-ses-stack-inbound-bucket"},
  {"ParameterKey": "TranscribeBucket", "ParameterValue": "the-transcribe-stack-bucket"},
  {"ParameterKey": "SourceRepositoryUrl", "ParameterValue": "https://github.com/OWNER/REPOSITORY.git"},
  {"ParameterKey": "SourceRef", "ParameterValue": "pilot-2027-01-10"}
]
```

Every model id the app is configured with (`INTERVIEW_*_MODEL_ID`) must appear: inference profile ids (`us.…`) in
`BedrockInferenceProfileIds`, and the model each one routes to (the same id without the `us.` prefix) in
`BedrockModelIds`. Leave `SourceRepositoryUrl` blank to copy the code by hand instead (see "Without Git" below).

Optionally check the template first (read-only): `aws cloudformation validate-template --template-body file://staging/pilot-host-stack.yaml`.

```powershell
aws cloudformation create-stack --stack-name ims-pilot --template-body file://staging/pilot-host-stack.yaml --parameters file://.local/pilot-host-params.json --capabilities CAPABILITY_IAM
```

```powershell
aws cloudformation wait stack-create-complete --stack-name ims-pilot
```

```powershell
aws cloudformation describe-stacks --stack-name ims-pilot --query "Stacks[0].Outputs" --output table
```

Write down `ElasticIp`, `InstanceId`, `ImageId`, `BackupBucketName` and `DataVolumeId` in your local notes.

## 2. DNS

Create an `A` record `hiring.example.com → <ElasticIp>` (TTL 300) at your DNS provider. Caddy asks Let's Encrypt for
the certificate as soon as the name resolves to the instance and retries on its own until then. Check with
`Resolve-DnsName hiring.example.com`.

## 3. Watch the first boot

```powershell
aws ssm start-session --target i-0123456789abcdef0
```

In the session:

```bash
sudo tail -n 50 -f /var/log/ims-user-data.log
```

The last lines of a good run start with `[bootstrap] done.` and list `caddy`, `clamd@scan`, `clamav-freshclam`,
`ims-api` and `ims-worker` as `active running`. The first run takes about 5-10 minutes (packages, ClamAV signatures,
the virtual environment).

If it stopped with `[bootstrap] ERROR: …`, fix the cause and run it again; it is safe to repeat:

```bash
sudo bash /opt/ims/app/staging/pilot-host/bootstrap.sh
```

(Values come from `/etc/ims/bootstrap.env`, written by the stack.)

**Without Git:** leave `SourceRepositoryUrl` blank, copy a release archive of the repository to the instance (for
example through the backup bucket: `aws s3 cp` it up from your computer, then down on the instance), unpack it to
`/opt/ims/app`, and run `sudo bash /opt/ims/app/staging/pilot-host/bootstrap.sh`.

## 4. Fill in the settings

```bash
sudo nano /etc/ims/ims.env
```

Bootstrap filled in the domain, the Region, the Transcribe bucket and the backup settings
(`INTERVIEW_BACKUP_URL`, `INTERVIEW_BACKUP_KMS_KEY`). Add the model ids, keep
`INTERVIEW_SCREENING_MODE=shadow`, and leave `INTERVIEW_EMAIL_PROVIDER=disabled` until SES production access and the
controlled-inbox check are done (then set `ses` and the `INTERVIEW_SES_*` values from the SES stack). Then:

```bash
sudo systemctl restart ims-api ims-worker && systemctl --no-pager status ims-api ims-worker
```

If `ims-api` stops at once, `journalctl -u ims-api -n 30` shows the refusal message (exit code 2 = unsafe or missing
setting, for example an `http://` origin or no scanner).

## 5. Staff accounts and MFA

Run these in a Session Manager session. A small helper runs the app's commands as `ims`, with the same settings file
and directory as the services (paste it into each new session):

```bash
ims() { sudo systemd-run --quiet --pty --collect --uid=ims --gid=ims -p WorkingDirectory=/opt/ims/app -p EnvironmentFile=/etc/ims/ims.env -E PYTHONDONTWRITEBYTECODE=1 /opt/ims/venv/bin/python -m interview_mvp --db /var/lib/ims/recruiting.db "$@"; }
```

For each staff member (recruiter, hiring manager, support contact), with that person present:

```bash
ims create-user alex.recruiter        # asks for a password (12+ characters) twice
ims enroll-mfa alex.recruiter         # shows a key and an otpauth:// link; they add it to their authenticator app,
                                      # then type the current 6-digit code to finish
```

Then assign opening roles once the opening exists (`ims grant-role OPENING_ID alex.recruiter recruiter --reason "pilot"`).
MFA is required for every staff sign-in on this host; an account without an authenticator gets 403 until enrolled.
Lost phone: `ims reset-mfa USER`, then `enroll-mfa` again. Someone leaves: `ims disable-user USER` (ends all their
sessions at once).

## 6. Smoke checks

Run these after the first deployment and after every later one. From your own computer unless the line says "on the
host". Record the results in the go/no-go evidence.

**HTTPS only**

```powershell
curl.exe -sI http://hiring.example.com/assets/
```

Expect `308 Permanent Redirect` with `Location: https://hiring.example.com/assets/`.

```powershell
curl.exe -sI https://hiring.example.com/
```

Expect `200` (or a redirect to the sign-in page) with `strict-transport-security`, `content-security-policy`,
`permissions-policy` and no `server` header.

**Nothing else is reachable**

```powershell
Test-NetConnection hiring.example.com -Port 22
```

```powershell
Test-NetConnection hiring.example.com -Port 8031
```

```powershell
Test-NetConnection hiring.example.com -Port 3310
```

All three must report `TcpTestSucceeded : False`.

**Host header refusal**

```powershell
curl.exe -s -o NUL -w "%{http_code}`n" https://hiring.example.com/ -H "Host: evil.example.com"
```

Expect `421` (Caddy). Behind Caddy, the app refuses unknown hosts too; on the host:

```bash
curl -s -o /dev/null -w '%{http_code}\n' -H 'Host: evil.example.com' http://127.0.0.1:8031/
```

Expect `400`. And by bare address, `curl.exe -sk https://<ElasticIp>/` must fail the TLS handshake.

**EICAR upload refused.** On the host, through the app's own scanner code and the live clamd (the test string is the
standard harmless EICAR file, built in memory so nothing is written to disk):

```bash
set +H   # the test string contains "!"; stop the interactive shell from treating it as history
sudo -u ims bash -c 'cd /opt/ims/app && exec /opt/ims/venv/bin/python -' <<'EOF'
from interview_mvp.scanning import configured_upload_scanner, file_problem
scanner = configured_upload_scanner({"INTERVIEW_UPLOAD_SCANNER": "clamd://127.0.0.1:3310"})
eicar = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
print("clean:", file_problem(scanner, b"%PDF-1.4 plain"))
print("eicar:", file_problem(scanner, eicar))
EOF
```

Expect `clean: None` and `eicar: The malware scan flagged this file, so it was not stored. …`. Optionally repeat
through the dashboard: upload an EICAR file as a resume from a computer whose antivirus lets you create one; the
upload must be refused and nothing appear in the opening. Then check the scanner fails closed:
`sudo systemctl stop clamd@scan`, upload a normal resume (refused: "Files can't be checked for malware right now"),
`sudo systemctl start clamd@scan`.

**Staff sign-in needs a code.** Sign in at `https://hiring.example.com` with an enrolled account: the password alone
is not enough; a wrong or reused code fails with the same message as a wrong password.

**Dress rehearsal** (on the host; runs the scenario tests with this build and these dependencies, plus the read-only
audit of the live database, and writes the evidence file):

```bash
sudo -u ims bash -c 'cd /opt/ims/app && PYTHONDONTWRITEBYTECODE=1 /opt/ims/venv/bin/python -m interview_mvp.rehearsal --db /var/lib/ims/recruiting.db --out /var/lib/ims/rehearsal-evidence.md'; echo "exit=$?"
```

Expect `exit=0` and "N/N scenario tests passed". Copy the evidence off the host with `sudo cat /var/lib/ims/rehearsal-evidence.md`.
(`sudo -u` starts from a clean environment, so the tests do not see the pilot settings.)

**From a phone on mobile data:** open `https://hiring.example.com` and, once email is on, a candidate link.

## Deploying a new version

1. Take a backup first (same as the nightly one, encrypted to the backup bucket), with the `ims` helper from step 5:

   ```bash
   sudo systemctl start ims-backup.service && ims list-backups | head -n 5
   ```

2. Check out the new tag and run bootstrap (it stops the app, rebuilds the virtual environment if a lock file
   changed, migrates and starts again; about a minute of "The hiring site is restarting" for visitors):

   ```bash
   sudo git -C /opt/ims/app fetch --tags origin && sudo git -C /opt/ims/app checkout --detach pilot-2027-01-24
   sudo bash /opt/ims/app/staging/pilot-host/bootstrap.sh
   ```

3. Run the smoke checks again.

**Stack updates** (changing a parameter): always pass the `ImageId` output as `PinnedAmiId`. Otherwise CloudFormation
picks up the newest Amazon Linux image and tries to replace the instance, which fails while the data volume is still
attached to the old one. Patch the operating system on the instance instead, in a quiet hour:
`sudo dnf upgrade --releasever=latest -y && sudo reboot` (every unit starts again on boot).

## Rolling back

**A bad app version.** Check out the previous tag and run bootstrap again (step 2 above). If the bad version changed
the database schema, the old code may refuse the newer database; then also restore the pre-deploy backup
(`docs/Backup and Restore.md` has the details):

```bash
sudo systemctl stop ims-worker ims-api
ims restore BACKUP_ID          # from `ims list-backups`; moves the current database aside, pauses outgoing email
sudo bash /opt/ims/app/staging/pilot-host/bootstrap.sh
```

Anything candidates submitted between the backup and the rollback is then only in the `*.pre-restore-…` file that
`restore` set aside; note it in the incident record before anything is deleted. Outgoing email stays paused until
someone checks what was already sent and runs `ims resume-email --reason "…"`.

**A bad setting.** Edit `/etc/ims/ims.env` back and `sudo systemctl restart ims-api ims-worker`.

**A failed stack update.** CloudFormation rolls back on its own. If it hangs, `aws cloudformation cancel-update-stack --stack-name ims-pilot`.

**Stop the pilot now** (incident, wrong emails going out):

- Stop outgoing mail only (with the `ims` helper from step 5): `ims pause-email --reason "…"` (`ims resume-email --reason "…"` later).
- Take the site offline but keep everything: `sudo systemctl stop ims-api ims-worker`. Visitors see "The hiring site
  is restarting". Start again with `sudo systemctl start ims-api ims-worker`.
- Shut out the internet entirely: update the stack with `AllowedHttpsCidr` set to your own address (`x.x.x.x/32`) and
  the same `PinnedAmiId`.

**Remove the pilot host.**

1. Final backup to the bucket (as in "Deploying a new version", step 1), and download what the retention policy
   requires you to keep.
2. `aws cloudformation delete-stack --stack-name ims-pilot`. The instance, address, security group, role and alarm
   go. The **data volume, KMS key and backup bucket stay** (DeletionPolicy Retain), so nothing with candidate data is
   lost by accident.
3. When the retention period allows it and the owner has approved erasure: delete the data volume
   (`aws ec2 delete-volume --volume-id <DataVolumeId>`), empty and delete the backup bucket (all versions), then
   schedule the KMS key for deletion (`aws kms schedule-key-deletion --key-id <DataKeyArn> --pending-window-in-days 7`).
   Deleting the key makes every snapshot and backup encrypted with it unreadable. None of this can be undone.

A new stack always creates a new, empty data volume; to continue with old data, restore a backup into it.

## Known limits

- One instance in one Availability Zone. The alarm recovers from AWS host failures; anything else (a bad deploy, a
  full disk) needs a person. No CloudWatch agent: logs are in the journal (`journalctl -u ims-api`, `-u ims-worker`,
  `-u caddy`, `-u clamd@scan`).
- `t4g.small` has 2 GiB of memory. ClamAV's signatures take about 1 GiB; bootstrap adds swap and clamd does not
  double its memory during signature reloads (scans wait a few seconds instead, and the app answers 503 if they wait
  too long). If `journalctl -k` shows the out-of-memory killer, update the stack to `t4g.medium` (swap is then optional:
  a new host can skip it with `IMS_SWAP_SIZE=0` when running bootstrap).
- Backups run nightly once `INTERVIEW_BACKUP_URL` is set; the restore drill (restore the latest backup on a copy,
  check it, before the first real candidate) is described in `docs/Backup and Restore.md` and still needs doing once.
  Backups live in the same Region and account as the host.
- Caddy's certificate lives on the root disk and is issued again if the instance is ever rebuilt.
- Only TCP 443 is open, so HTTP/3 is switched off in Caddy.
- Bedrock streaming (`InvokeModelWithResponseStream`) is not allowed; the app's Converse calls do not use it.
