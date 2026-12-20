import argparse
import asyncio
import getpass
import json
from pathlib import Path

import os

import uvicorn

from .api import create_app
from .database import Database, WorkflowError
from .email_provider import configured_email_provider
from .operations import set_dispatch_pause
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
    for action, description in (("pause-email", "Pause outgoing candidate mail across openings"),
                                ("resume-email", "Resume eligible outgoing candidate mail")):
        command = commands.add_parser(action, help=description)
        command.add_argument("--reason", required=True)
    args = parser.parse_args()

    if args.command == "serve":
        provider = os.environ.get("INTERVIEW_EMAIL_PROVIDER", "").strip().lower() or ("resend" if os.environ.get("INTERVIEW_EMAIL_RESEND_KEY") else "none")
        print(f"Email provider: {provider}" + (" (emails are written to the outbox folder, nothing is sent)" if provider == "local_outbox" else ""), flush=True)
        uvicorn.run(create_app(args.db, secure_cookie=False, background="external" if args.external_workers else None),
                    host="127.0.0.1", port=args.port, access_log=False)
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

    database = Database(args.db)
    database.migrate()
    try:
        if args.command == "migrate":
            print(f"Database schema is at version {database.schema_version()}")
        elif args.command == "create-user":
            password = getpass.getpass("Password (at least 12 characters): ")
            if password != getpass.getpass("Confirm password: "):
                parser.error("Passwords do not match")
            print(StaffAuth(database).create_account(args.username, password))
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
