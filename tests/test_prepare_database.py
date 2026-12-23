"""The hosted database's setup step, and that the pilot host's files agree with each other."""

import json
import os
from pathlib import Path
import re
import uuid

import pytest

from interview_mvp import prepare_database as setup

HOST = Path(__file__).resolve().parents[1] / "staging" / "pilot-host"
STACK = (HOST.parent / "pilot-host-stack.yaml").read_text(encoding="utf-8")


@pytest.fixture
def server(postgres_url):
    """A database owned by a login that is not a superuser, like the owner login on RDS."""
    import psycopg
    from psycopg import sql
    from psycopg.conninfo import conninfo_to_dict

    mark = uuid.uuid4().hex[:10]
    owner, database, app = f"owner_{mark}", f"hosted_{mark}", f"app_{mark}"
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN CREATEROLE PASSWORD 'owner-only'").format(sql.Identifier(owner)))
        admin.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(database), sql.Identifier(owner)))
    address = conninfo_to_dict(postgres_url)
    settings = {"IMS_DB_HOST": address["host"], "IMS_DB_PORT": str(address.get("port", 5432)), "IMS_DB_NAME": database}
    try:
        yield settings, (owner, "owner-only"), app
    finally:
        from interview_mvp.postgres import PostgresDatabase
        PostgresDatabase.close_all()
        with psycopg.connect(postgres_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(database)))
            admin.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(app)))
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(owner)))


def read_env(path):
    return dict(line.split("=", 1) for line in path.read_text(encoding="utf-8").splitlines() if not line.startswith("#"))


def test_the_services_get_a_limited_login_that_changes_on_every_run(server, tmp_path, monkeypatch):
    import psycopg
    from interview_mvp.agents.runtime import checkpointer_scope
    from interview_mvp.postgres import PostgresDatabase

    # The whole-suite PostgreSQL run gives each database path its own schema; a hosted database has none of that.
    monkeypatch.setattr(PostgresDatabase, "schema_for_path", None)
    settings, owner, app = server
    env_path = tmp_path / "db.env"

    def run():
        version = setup.prepare(settings, owner, tls={}, env_path=env_path, database_path=tmp_path / "x.db", app_role=app)
        return version, read_env(env_path)

    version, first = run()
    again, values = run()
    assert version == again == PostgresDatabase.migration_files()[-1][0]
    assert "owner-only" not in env_path.read_text(encoding="utf-8")
    if os.name == "posix":
        assert env_path.stat().st_mode & 0o777 == 0o600
    with pytest.raises(psycopg.OperationalError):
        psycopg.connect(first["INTERVIEW_DATABASE_URL"], connect_timeout=5)

    database = PostgresDatabase(tmp_path / "x.db", url=values["INTERVIEW_DATABASE_URL"])
    database.migrate()                                   # what every service start does: nothing is pending
    with database.connect(write=True) as connection:
        connection.execute("INSERT INTO openings (id, title) VALUES ('o', 'Role')")
    for statement in ("CREATE TABLE mine (id INTEGER)", "DELETE FROM audit_events", "DROP TABLE openings"):
        with pytest.raises(psycopg.errors.InsufficientPrivilege), database.connect(write=True) as connection:
            connection.execute(statement)

    environ = {"INTERVIEW_AGENT_CHECKPOINTER": "postgres",
               "INTERVIEW_AGENT_CHECKPOINT_URL": values["INTERVIEW_AGENT_CHECKPOINT_URL"]}
    for _ in range(2):                                   # LangGraph sets up its tables on each use
        with checkpointer_scope(database, environ) as saver:
            assert saver.get_tuple({"configurable": {"thread_id": "t", "checkpoint_ns": ""}}) is None
    with database.connect() as connection:
        schemas = {row[0] for row in connection.execute(
            "SELECT table_schema FROM information_schema.tables WHERE table_name LIKE 'checkpoint%'")}
    assert schemas == {setup.AGENT_SCHEMA}


def test_a_failed_run_keeps_the_previous_file(server, tmp_path):
    import psycopg

    settings, owner, app = server
    env_path = tmp_path / "db.env"
    env_path.write_text("before", encoding="utf-8")
    with pytest.raises(psycopg.OperationalError):
        setup.prepare(settings, (owner[0], "wrong"), tls={}, env_path=env_path, app_role=app)
    assert env_path.read_text(encoding="utf-8") == "before"


def test_connections_check_the_servers_certificate_and_survive_odd_passwords():
    from psycopg.conninfo import conninfo_to_dict

    settings = {"IMS_DB_HOST": "db.example.com", "IMS_DB_PORT": "5432", "IMS_DB_NAME": "ims"}
    parsed = conninfo_to_dict(setup.connection_url(settings, "ims_app", "p@ss/w:rd?%", schema="ims_agent"))
    assert parsed["password"] == "p@ss/w:rd?%" and parsed["host"] == "db.example.com"
    assert parsed["sslmode"] == "verify-full" and parsed["sslrootcert"] == setup.CERTIFICATES
    assert parsed["options"] == "-csearch_path=ims_agent"


def test_settings_come_from_the_file_and_the_environment_wins(tmp_path):
    path = tmp_path / "bootstrap.env"
    path.write_text("IMS_DB_HOST=old.example.com\nIMS_DB_PORT=5432\nIMS_DB_NAME=ims\nIMS_AWS_REGION=us-east-1\nPATH=/bad\n", encoding="utf-8")
    with pytest.raises(SystemExit, match="IMS_DB_SECRET"):
        setup.load_settings(path, {})
    settings = setup.load_settings(path, {"IMS_DB_SECRET": "arn", "IMS_DB_HOST": "restored.example.com"})
    assert settings["IMS_DB_HOST"] == "restored.example.com" and "PATH" not in settings


def test_the_owner_login_comes_from_secrets_manager():
    class Client:
        def get_secret_value(self, SecretId):
            assert SecretId == "arn"
            return {"SecretString": json.dumps({"username": "ims_owner", "password": "p"})}

    assert setup.owner_login({"IMS_DB_SECRET": "arn"}, Client()) == ("ims_owner", "p")


# ---- the pilot host's files agree ------------------------------------------------------------------------------------

def test_the_stack_hands_bootstrap_every_setting_it_requires():
    script = (HOST / "bootstrap.sh").read_text(encoding="utf-8")
    written = set(re.findall(r"^ +(IMS_[A-Z_]+)=\$?", STACK, re.M))
    assert set(setup.REQUIRED) <= written
    known = set(re.findall(r"^  (IMS_[A-Z_]+)=\$\{", script, re.M))
    written -= {"IMS_GIT_URL", "IMS_GIT_REF"}            # used by the user data itself, kept for reference
    assert written <= known, "the stack writes settings bootstrap.sh never reads"


def test_the_services_need_the_database_login_and_nothing_uses_sqlite():
    for unit in ("ims-api.service", "ims-worker.service"):
        assert "\nEnvironmentFile=/etc/ims/db.env\n" in (HOST / unit).read_text(encoding="utf-8")
    example = (HOST / "ims.env.example").read_text(encoding="utf-8")
    assert "\nINTERVIEW_AGENT_CHECKPOINTER=postgres\n" in example
    script = (HOST / "bootstrap.sh").read_text(encoding="utf-8")
    for name in re.findall(r'-e "s\|\^(INTERVIEW_[A-Z_]+)=', script):
        assert re.search(rf"^{name}=", example, re.M), f"bootstrap.sh fills in {name}, which ims.env.example lacks"
    for path in [*HOST.iterdir(), HOST.parent / "pilot-host-stack.yaml"]:
        assert "sqlite" not in path.read_text(encoding="utf-8").lower(), path.name


def test_the_database_is_private_encrypted_and_backed_up():
    database = STACK.split("\n  Database:\n", 1)[1].split("\n  InstanceRole:\n", 1)[0]
    for line in ("DeletionPolicy: Snapshot", "StorageEncrypted: true", "PubliclyAccessible: false",
                 "BackupRetentionPeriod: !Ref BackupRetentionDays", "DeletionProtection: !Ref DatabaseDeletionProtection"):
        assert line in database
    assert "rds:" not in STACK.split("\n  InstanceRole:\n", 1)[1]
