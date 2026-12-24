import argparse
import asyncio
import getpass
import json
from pathlib import Path

import os

import uvicorn

from .api import create_app
from .database import Database, WorkflowError
from .deployment import DeploymentError, deployment_from_env, legal_from_env
from .scanning import scanner_setting_problem
from .media import recording_decoder_problem
from .email_provider import configured_email_provider
from .operations import set_agents_pause, set_dispatch_pause
from .privacy import erase_candidate
from .security import StaffAuth
from .worker import Worker
from .workflow import Workflow


async def run_background_loops(app):
    """Run the worker loops that ``create_app`` starts in its lifespan, without serving any requests."""
    async with app.router.lifespan_context(app):
        await asyncio.Event().wait()                 # until the process is stopped (Ctrl+C, SIGTERM)


def main():
    parser = argparse.ArgumentParser(description="Interview Management System — Phase 1")
    parser.add_argument("--db", type=Path, default=Path(__file__).resolve().parents[2] / ".local" / "recruiting.db")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="Run the local staff dashboard")
    serve.add_argument("--port", type=int, default=8031)
    serve.add_argument("--host", default="127.0.0.1",
                       help="Listen address (default 127.0.0.1). Hosted: keep loopback and put an HTTPS proxy in front")
    serve.add_argument("--external-workers", action="store_true",
                       help="Serve requests only; run `worker` as a separate process (same as INTERVIEW_BACKGROUND_WORK=external)")
    commands.add_parser("worker", help="Run the background loops (email, screening, assessments, retention) without a web server")
    commands.add_parser("migrate", help="Apply pending database migrations and exit (PostgreSQL: also grants INTERVIEW_DATABASE_APP_ROLE)")
    copy = commands.add_parser("copy-to-postgres", help="Copy a SQLite database into an empty PostgreSQL schema and verify it")
    copy.add_argument("--target-url", default=os.environ.get("INTERVIEW_DATABASE_URL"), help="PostgreSQL URL (default: INTERVIEW_DATABASE_URL)")
    copy.add_argument("--schema", default=None, help="Target schema (default: INTERVIEW_DATABASE_SCHEMA or the connection's default)")
    copy.add_argument("--blob-store", default=None, help="Move resumes, audio and images to this store (file:///dir or s3://bucket/prefix)")
    account = commands.add_parser("create-user", help="Provision a local staff account")
    account.add_argument("username")
    owner = commands.add_parser("create-owner", help="Create the product owner's account for /admin; then run enroll-mfa for it")
    owner.add_argument("username")
    for action, description in (("enroll-mfa", "Set up an authenticator app for a staff account (shows a secret, asks for a code)"),
                                ("reset-mfa", "Remove a staff account's authenticator (lost phone); it must enrol again"),
                                ("disable-user", "Switch a staff account off now and end its sessions"),
                                ("enable-user", "Switch a disabled staff account back on"),
                                ("revoke-sessions", "Sign a staff account out everywhere")):
        commands.add_parser(action, help=description).add_argument("username")
    grant = commands.add_parser("grant-role", help="Assign an opening-level role")
    grant.add_argument("opening_id")
    grant.add_argument("username")
    grant.add_argument("role", choices=("recruiter", "hiring_manager"))
    grant.add_argument("--reason", required=True)
    revoke = commands.add_parser("revoke-role", help="Remove an opening-level role")
    revoke.add_argument("opening_id")
    revoke.add_argument("username")
    revoke.add_argument("role", choices=("recruiter", "hiring_manager"))
    revoke.add_argument("--reason", required=True)
    reconcile = commands.add_parser("reconcile-email", help="Record provider-confirmed email acceptance")
    reconcile.add_argument("task_id")
    reconcile.add_argument("provider_reference")
    reconcile.add_argument("--reason", required=True)
    commands.add_parser("list-unmatched-email", help="Inspect locally received replies with no assigned application")
    commands.add_parser("audit-workflow", help="Read-only report of inconsistent round decisions, approvals and bookings")
    erase = commands.add_parser("erase-candidate", help="Operator-approved candidate content erasure")
    erase.add_argument("application_id")
    erase.add_argument("--confirm", required=True, help="Repeat the selected application ID to confirm erasure")
    commands.add_parser("backup", help="Copy the SQLite database and agent checkpoints to INTERVIEW_BACKUP_URL "
                                       "(verified, compressed, SSE-KMS on S3) and delete backups past retention")
    commands.add_parser("list-backups", help="List the backups in INTERVIEW_BACKUP_URL, newest first")
    restore = commands.add_parser("restore", help="Restore a backup to --db, pause outgoing email, reapply erasures "
                                                  "and report workflow exceptions")
    restore.add_argument("backup_id", nargs="?", default="latest", help="A backup id from list-backups (default: latest)")
    restore.add_argument("--force", action="store_true",
                         help="Replace an existing database; stop the ims services first (the old files are kept beside it)")
    commands.add_parser("reapply-erasures", help="Erase again every logged erasure the database still holds")
    for action, description in (("pause-email", "Pause outgoing candidate mail across openings"),
                                ("resume-email", "Resume eligible outgoing candidate mail"),
                                ("pause-agents", "Stop all new agent work; prepared proposals can still be decided"),
                                ("resume-agents", "Let the agents prepare work again")):
        command = commands.add_parser(action, help=description)
        command.add_argument("--reason", required=True)
    commands.add_parser("models", help="Show which AI model each step uses and what will not work (no AWS call, no cost)")
    args = parser.parse_args()

    if args.command == "models":
        from .models import check
        lines, problems = check()
        print("\n".join(lines))
        print("\nProblems:\n" + "\n".join(f"  - {problem}" for problem in problems) if problems else "\nNo problems found in the settings.")
        print("Not checked: whether AWS lets this account use each model, and how well the model does the work.")
        raise SystemExit(1 if problems else 0)

    if args.command == "serve":
        provider = os.environ.get("INTERVIEW_EMAIL_PROVIDER", "").strip().lower() or ("resend" if os.environ.get("INTERVIEW_EMAIL_RESEND_KEY") else "none")
        print(f"Email provider: {provider}" + (" (emails are written to the outbox folder, nothing is sent)" if provider == "local_outbox" else ""), flush=True)
        try:
            deployment = deployment_from_env(bind_host=args.host)
            legal_from_env(deployment.hosted)
        except DeploymentError as error:
            parser.exit(2, f"{error}\n")
        problem = scanner_setting_problem(deployment.hosted)
        if problem:
            parser.exit(2, f"{problem}\n")
        problem = recording_decoder_problem()
        if problem and deployment.hosted:
            parser.exit(2, f"{problem}\n")
        if problem:
            print(f"Warning: {problem}", flush=True)
        if deployment.public_origin:
            print(f"Public address: {deployment.public_origin} (links, allowed hosts and secure cookies follow it)", flush=True)
        uvicorn.run(create_app(args.db, secure_cookie=deployment.secure_cookie, allowed_hosts=deployment.allowed_hosts,
                               public_origin=deployment.public_origin or "",
                               background="external" if args.external_workers else None),
                    host=args.host, port=args.port, access_log=False,
                    proxy_headers=True, forwarded_allow_ips=deployment.trusted_proxies)
        return

    if args.command == "worker":
        print("Running background workers; stop with Ctrl+C", flush=True)
        try:
            asyncio.run(run_background_loops(create_app(args.db, secure_cookie=False, background="in_process")))
        except KeyboardInterrupt:
            pass
        return

    if args.command == "copy-to-postgres":
        from .blobs import configured_blob_store
        from .copy_to_postgres import copy_to_postgres
        from .postgres import PostgresDatabase

        if not args.target_url:
            parser.error("Give --target-url or set INTERVIEW_DATABASE_URL")
        try:
            report = copy_to_postgres(args.db, PostgresDatabase(args.db, url=args.target_url, schema=args.schema),
                                      blob_store=configured_blob_store(args.blob_store) if args.blob_store else None)
        except (WorkflowError, RuntimeError) as error:
            parser.exit(1, f"{error}\n")
        print(json.dumps(report, indent=2))
        return

    if args.command == "audit-workflow":
        from .readiness import workflow_exceptions

        try:
            print(json.dumps(workflow_exceptions(args.db), indent=2))
        except WorkflowError as error:
            parser.exit(1, f"{error}\n")
        return

    if args.command in {"backup", "list-backups", "restore", "reapply-erasures"}:
        from . import backup

        try:
            if args.command == "backup":
                result = backup.take_backup(args.db)
            elif args.command == "list-backups":
                result = backup.list_backups()
            elif args.command == "restore":
                result = backup.restore_backup(args.db, args.backup_id, force=args.force)
            else:
                database = Database(args.db)
                if database.dialect == "sqlite" and not database.path.exists():
                    parser.exit(1, f"No database at {database.path}\n")
                database.migrate()
                result = backup.reapply_erasures(database)
        except (backup.BackupError, WorkflowError) as error:
            parser.exit(1, f"{error}\n")
        print(json.dumps(result, indent=2))
        failed = result.get("failed") if args.command == "reapply-erasures" else (
            result["erasures"]["failed"] if args.command == "restore" else None)
        if failed:
            parser.exit(3, "Some logged erasures could not be reapplied (see 'failed'). Keep the services stopped, "
                           "resolve them and run reapply-erasures again.\n")
        return

    database = Database(args.db)
    database.migrate()
    try:
        if args.command == "migrate":
            print(f"Database schema is at version {database.schema_version()}")
        elif args.command in {"create-user", "create-owner"}:
            password = getpass.getpass("Password (at least 12 characters): ")
            if password != getpass.getpass("Confirm password: "):
                parser.error("Passwords do not match")
            print(StaffAuth(database).create_account(args.username, password, owner=args.command == "create-owner"))
        elif args.command == "enroll-mfa":
            from .mfa import new_secret, provisioning_uri

            secret = new_secret()
            print("Add this account to the authenticator app (scan a QR made from the URI, or type the key):")
            print(f"  key: {secret}")
            print(f"  uri: {provisioning_uri(secret, args.username)}")
            StaffAuth(database).enroll_mfa(args.username, secret, input("Code shown by the app: "))
            print("Authenticator enabled; existing sessions for this account were ended.")
        elif args.command == "reset-mfa":
            StaffAuth(database).reset_mfa(args.username)
            print("Authenticator removed; the account must enrol again before signing in where MFA is required.")
        elif args.command in {"disable-user", "enable-user"}:
            StaffAuth(database).set_disabled(args.username, args.command == "disable-user")
            print("Account " + ("disabled and signed out." if args.command == "disable-user" else "enabled."))
        elif args.command == "revoke-sessions":
            print(f"Ended {StaffAuth(database).revoke_sessions(args.username)} session(s).")
        elif args.command == "grant-role":
            Workflow(database).grant_role(args.opening_id, args.username, args.role, args.reason.strip())
        elif args.command == "revoke-role":
            Workflow(database).revoke_role(args.opening_id, args.username, args.role, args.reason.strip())
        elif args.command == "reconcile-email":
            Worker(database, {}).reconcile_email(args.task_id, args.provider_reference, args.reason.strip())
        elif args.command == "erase-candidate":
            if args.confirm != args.application_id:
                parser.error("The erasure confirmation must match the application ID")
            result = erase_candidate(database, args.application_id, f"operator:{getpass.getuser()}",
                                     provider=configured_email_provider())
            print(json.dumps(result))
        elif args.command in {"pause-agents", "resume-agents"}:
            paused = args.command == "pause-agents"
            set_agents_pause(database, paused, f"operator:{getpass.getuser()}", args.reason)
            print("Agents are paused" if paused else "Agents can prepare work")
        elif args.command in {"pause-email", "resume-email"}:
            paused = args.command == "pause-email"
            set_dispatch_pause(database, paused, f"operator:{getpass.getuser()}", args.reason)
            print("Outbound dispatch is paused" if paused else "Outbound dispatch is enabled")
        else:
            with database.connect() as connection:
                rows = connection.execute(
                    """SELECT id, provider_id, sender, subject, received_at FROM email_replies
                       WHERE application_id IS NULL ORDER BY received_at DESC LIMIT 100"""
                )
                print(json.dumps([dict(row) for row in rows], indent=2))
    except WorkflowError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
