"""Prepare the hosted PostgreSQL database. Run as root by staging/pilot-host/bootstrap.sh, and by hand after a restore:

    cd /opt/ims/app && sudo /opt/ims/venv/bin/python -m interview_mvp.prepare_database

It signs in as the database owner (the password is read from AWS Secrets Manager with the instance role), applies
pending migrations, and gives the services their own login. That login can read and write the application's tables but
cannot change the schema or rewrite the audit history. It gets a new password on every run, so stop the services first.

The services' two connection strings go to /etc/ims/db.env (root only; systemd reads it). The owner's password is never
written to disk. Agent checkpoints live in a schema of their own, because LangGraph creates its own tables there.

Settings, from the environment or /etc/ims/bootstrap.env (written by the stack):
    IMS_DB_HOST, IMS_DB_PORT, IMS_DB_NAME    the database; after a restore, put the new instance's address in IMS_DB_HOST
    IMS_DB_SECRET                            ARN of the secret holding {"username": ..., "password": ...}
    IMS_AWS_REGION                           Region of the secret
"""

import json
import os
from pathlib import Path
import re
import secrets
import sys
from urllib.parse import quote, urlencode

import psycopg
from psycopg import sql

from .postgres import PostgresDatabase

BOOTSTRAP_ENV = Path("/etc/ims/bootstrap.env")
DATABASE_ENV = Path("/etc/ims/db.env")
DATABASE_PATH = Path("/var/lib/ims/recruiting.db")      # names the data folder only; nothing is stored in this file
CERTIFICATES = "/etc/ims/rds-ca.pem"
TLS = {"sslmode": "verify-full", "sslrootcert": CERTIFICATES}
APP_ROLE = "ims_app"
AGENT_SCHEMA = "ims_agent"
REQUIRED = ("IMS_DB_HOST", "IMS_DB_PORT", "IMS_DB_NAME", "IMS_DB_SECRET", "IMS_AWS_REGION")


def load_settings(path=BOOTSTRAP_ENV, environ=os.environ):
    values = {}
    if Path(path).exists():
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator and re.fullmatch(r"IMS_[A-Z0-9_]+", key):
                values[key] = value.strip()
    values.update({key: environ[key] for key in REQUIRED if environ.get(key)})
    missing = [key for key in REQUIRED if not values.get(key)]
    if missing:
        raise SystemExit(f"Set {', '.join(missing)} in {path}")
    return values


def owner_login(settings, client=None):
    if client is None:
        import boto3
        client = boto3.client("secretsmanager", region_name=settings["IMS_AWS_REGION"])
    secret = json.loads(client.get_secret_value(SecretId=settings["IMS_DB_SECRET"])["SecretString"])
    return secret["username"], secret["password"]


def connection_url(settings, username, password, *, tls=TLS, schema=None):
    query = dict(tls)
    if schema:
        query["options"] = f"-csearch_path={schema}"
    address = (f"postgresql://{quote(username, safe='')}:{quote(password, safe='')}"
               f"@{settings['IMS_DB_HOST']}:{settings['IMS_DB_PORT']}/{quote(settings['IMS_DB_NAME'], safe='')}")
    return address + (f"?{urlencode(query, quote_via=quote)}" if query else "")


def write_private(path, text):
    """Replace the file in one step; it is never readable by anyone but its owner, not even for a moment."""
    path = Path(path)
    temporary = path.with_name(path.name + ".new")
    temporary.unlink(missing_ok=True)
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    os.replace(temporary, path)


def prepare(settings, owner, *, tls=TLS, env_path=DATABASE_ENV, database_path=DATABASE_PATH, app_role=APP_ROLE):
    """Migrate, create or refresh the services' login, check it works, then write ``env_path``. Returns the schema version."""
    owner_url = connection_url(settings, *owner, tls=tls)
    password = secrets.token_urlsafe(32)
    role = sql.Identifier(app_role)
    with psycopg.connect(owner_url, autocommit=True, connect_timeout=15) as connection:
        if connection.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (app_role,)).fetchone() is None:
            connection.execute(sql.SQL("CREATE ROLE {} LOGIN").format(role))
        # Send the salted hash, not the password, so it cannot end up in the server's log.
        hashed = connection.pgconn.encrypt_password(password.encode(), app_role.encode(), b"scram-sha-256").decode()
        connection.execute(sql.SQL("ALTER ROLE {} PASSWORD {}").format(role, sql.Literal(hashed)))
        connection.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(settings["IMS_DB_NAME"]), role))
        # Owned by the owner: on RDS the owner is not a superuser and cannot hand a schema to another role.
        agent = sql.Identifier(AGENT_SCHEMA)
        connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(agent))
        connection.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO {}").format(agent, role))

    database = PostgresDatabase(database_path, url=owner_url)
    database.migrate_url = owner_url
    database.migrate()
    database.grant_application_role(app_role)

    app_url = connection_url(settings, app_role, password, tls=tls)
    with psycopg.connect(app_url, connect_timeout=15) as connection:
        version = connection.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]
    write_private(env_path, "# Written by interview_mvp.prepare_database on every deployment. Do not edit or copy.\n"
                            f"INTERVIEW_DATABASE_URL={app_url}\n"
                            "INTERVIEW_AGENT_CHECKPOINT_URL="
                            f"{connection_url(settings, app_role, password, tls=tls, schema=AGENT_SCHEMA)}\n")
    return version


def main():
    settings = load_settings()
    try:
        version = prepare(settings, owner_login(settings))
    except psycopg.OperationalError as error:
        sys.exit(f"The database at {settings['IMS_DB_HOST']} could not be used: {error}")
    print(f"Database ready at {settings['IMS_DB_HOST']}: schema {version}; the services' login is in {DATABASE_ENV}")


if __name__ == "__main__":
    main()
