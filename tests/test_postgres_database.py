"""PostgreSQL back end: SQL translation, migrations, schema parity with SQLite, roles, and parallel workers.

Tests that need a server ask for ``postgres_backend`` or ``postgres_url`` and skip when none is reachable (see conftest).
"""

from concurrent.futures import ThreadPoolExecutor
import sqlite3
import threading
import uuid

import pytest

from interview_mvp.database import MIGRATIONS_DIRECTORY, SqliteDatabase
from interview_mvp.postgres import POSTGRES_MIGRATIONS, PostgresDatabase, translate
from interview_mvp.security import SharedFailureLimiter, failure_limiter
from interview_mvp.worker import Worker, WorkResult
from test_m1 import active_opening, application, environment, upload  # noqa: F401


# -- the SQL shim (no server needed) ------------------------------------------------------------------------------------

@pytest.mark.parametrize("statement, has_parameters, expected", [
    ("SELECT * FROM t WHERE a = ? AND b = ?", True, "SELECT * FROM t WHERE a = %s AND b = %s"),
    ("SELECT '?' , ? FROM t", True, "SELECT '?' , %s FROM t"),                                  # a ? in a literal stays
    ("SELECT 'it''s ?' || ?", True, "SELECT 'it''s ?' || %s"),
    ("SELECT * FROM t WHERE a LIKE '%x%' AND b = ?", True, "SELECT * FROM t WHERE a LIKE '%%x%%' AND b = %s"),
    ("SELECT * FROM t WHERE a LIKE '%x%'", False, "SELECT * FROM t WHERE a LIKE '%x%'"),       # no params: nothing to escape
    ("SELECT 1 FROM t WHERE email = ? COLLATE NOCASE", True, 'SELECT 1 FROM t WHERE email = %s COLLATE "nocase"'),
    ("SELECT json_extract(payload, '$.kind') FROM tasks", False, "SELECT (payload::jsonb ->> 'kind') FROM tasks"),
])
def test_translate(statement, has_parameters, expected):
    assert translate(statement, has_parameters) == expected


# -- migrations -----------------------------------------------------------------------------------------------------------

@pytest.fixture
def fresh(postgres_url):
    import psycopg

    schemas = []

    def make():
        schema = "t_pg_" + uuid.uuid4().hex[:10]
        schemas.append(schema)
        return PostgresDatabase(url=postgres_url, schema=schema)

    yield make
    PostgresDatabase.close_all()
    with psycopg.connect(postgres_url, autocommit=True) as connection:
        for schema in schemas:
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


def test_the_chain_covers_every_sqlite_migration():
    numbers = [number for number, _ in PostgresDatabase.check_chain()]
    sqlite = {int(path.name.split("_", 1)[0]) for path in MIGRATIONS_DIRECTORY.glob("*.sql")}
    assert max(numbers) == max(sqlite) and sqlite - set(numbers) <= set(range(1, numbers[0]))


def test_a_sqlite_migration_without_a_translation_is_refused(monkeypatch, tmp_path):
    (tmp_path / "017_baseline.sql").write_text("SELECT 1;")
    monkeypatch.setattr("interview_mvp.postgres.POSTGRES_MIGRATIONS", tmp_path)
    with pytest.raises(RuntimeError, match="no PostgreSQL translation"):
        PostgresDatabase.check_chain()


def test_migrate_is_idempotent_and_records_checksums(fresh):
    database = fresh()
    database.migrate()
    database.migrate()
    with database.connect() as connection:
        rows = connection.execute("SELECT version, name, checksum FROM schema_migrations ORDER BY version").fetchall()
    assert [row["version"] for row in rows] == [number for number, _ in PostgresDatabase.migration_files()]
    assert all(len(row["checksum"]) == 64 for row in rows) and database.schema_version() == rows[-1]["version"]


def test_a_changed_migration_is_detected(fresh):
    database = fresh()
    database.migrate()
    with database.connect(write=True) as connection:
        connection.execute("UPDATE schema_migrations SET checksum = 'tampered' WHERE version = 17")
    with pytest.raises(RuntimeError, match="changed after it was applied"):
        database.migrate()


def test_a_newer_schema_is_refused(fresh):
    database = fresh()
    database.migrate()
    with database.connect(write=True) as connection:
        connection.execute("INSERT INTO schema_migrations (version, name, checksum) VALUES (999, 'future', 'x')")
    with pytest.raises(RuntimeError, match="newer"):
        database.migrate()


def test_concurrent_migrations_apply_each_file_once(fresh):
    database = fresh()
    errors = []

    def run():
        try:
            database.migrate()
        except Exception as error:                      # pragma: no cover - the assertion below reports it
            errors.append(error)

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    with database.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM schema_migrations").fetchone()[0] == len(PostgresDatabase.migration_files())


# -- the schema is the SQLite schema --------------------------------------------------------------------------------------

POSTGRES_ONLY = {"schema_migrations", "failure_counters"}
POSTGRES_ONLY_COLUMNS = {"rowid", "blob_key"}


def test_every_sqlite_table_and_column_exists_in_the_same_order(fresh, tmp_path, monkeypatch):
    monkeypatch.delenv("INTERVIEW_DATABASE_URL", raising=False)
    lite = SqliteDatabase(tmp_path / "parity.db")
    lite.migrate()
    with lite.connect() as connection:
        expected = {}
        for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'").fetchall():
            expected[row[0]] = [column[1] for column in connection.execute(f'PRAGMA table_info("{row[0]}")')]
    database = fresh()
    database.migrate()
    with database.connect() as connection:
        actual = {}
        for row in connection.execute("""SELECT table_name, column_name FROM information_schema.columns
                                         WHERE table_schema = current_schema() ORDER BY table_name, ordinal_position"""):
            if row["column_name"] not in POSTGRES_ONLY_COLUMNS:
                actual.setdefault(row["table_name"], []).append(row["column_name"])
    for name in POSTGRES_ONLY:
        actual.pop(name, None)
    assert actual == expected


def test_rows_read_like_sqlite_rows_and_hide_rowid(fresh):
    database = fresh()
    database.migrate()
    with database.connect(write=True) as connection:
        connection.execute("INSERT INTO staff (id, username, password_digest) VALUES ('s', 'Ada', 'x')")
        row = connection.execute("SELECT * FROM staff WHERE id = 's'").fetchone()
        assert row["username"] == "Ada" and row[1] == "Ada" and "rowid" not in row.keys()
        assert dict(row)["id"] == "s" and tuple(row)[0] == "s"
        assert connection.execute("SELECT rowid AS position FROM staff").fetchone()[0] >= 1                 # still addressable on purpose


def test_usernames_are_unique_ignoring_case(fresh):
    from interview_mvp.database import INTEGRITY_ERRORS

    database = fresh()
    database.migrate()
    with database.connect(write=True) as connection:
        connection.execute("INSERT INTO staff (id, username, password_digest) VALUES ('a', 'Ada', 'x')")
    with pytest.raises(INTEGRITY_ERRORS), database.connect(write=True) as connection:
        connection.execute("INSERT INTO staff (id, username, password_digest) VALUES ('b', 'ADA', 'x')")
    with database.connect() as connection:
        assert connection.execute("SELECT id FROM staff WHERE username = ? COLLATE NOCASE", ("aDa",)).fetchone()["id"] == "a"


# -- roles: the audit trail is append-only for the application ---------------------------------------------------------------

def test_the_application_role_can_append_but_not_rewrite_the_audit_trail(fresh, postgres_url):
    import psycopg
    from psycopg import sql

    database = fresh()
    database.migrate()
    with database.connect(write=True) as connection:
        connection.execute("INSERT INTO openings (id, title) VALUES ('o', 'Role')")
    role = "ims_app_" + uuid.uuid4().hex[:8]
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD 'app_only'").format(sql.Identifier(role)))
    try:
        database.grant_application_role(role)
        restricted = PostgresDatabase(url=postgres_url.replace("ims_test:ims_test", f"{role}:app_only"), schema=database.schema)
        with restricted.connect(write=True) as connection:
            connection.execute("""INSERT INTO audit_events (opening_id, application_id, actor, action, occurred_at, justification,
                                  previous_value, updated_value) VALUES ('o', NULL, 'x', 'test.event', 'now', 'because', 'null', 'null')""")
            event = connection.execute("SELECT id FROM audit_events").fetchone()["id"]
        for statement in ("UPDATE audit_events SET actor = 'y'", "DELETE FROM audit_events", "TRUNCATE audit_events"):
            with pytest.raises(psycopg.errors.InsufficientPrivilege), restricted.connect(write=True) as connection:
                connection.execute(statement)
        with pytest.raises(psycopg.errors.InsufficientPrivilege), restricted.connect(write=True) as connection:
            connection.execute("DELETE FROM schema_migrations")
        with restricted.connect(write=True) as connection:                   # erasure's redaction still works, by function
            connection.execute("SELECT ims_redact_audit_event(?)", (event,))
            assert connection.execute("SELECT actor FROM audit_events WHERE id = ?", (event,)).fetchone()["actor"] == "x"
        restricted.close()
    finally:
        database.close()
        with psycopg.connect(postgres_url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP OWNED BY {}").format(sql.Identifier(role)))
            admin.execute(sql.SQL("DROP ROLE {}").format(sql.Identifier(role)))


# -- the application's own concurrency ---------------------------------------------------------------------------------------

def test_parallel_workers_never_claim_the_same_task(postgres_backend, environment):  # noqa: F811
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Parallel claims")
        for number in range(6):
            upload(recruiter, base, application(recruiter, base, f"Candidate {number}"))
    handlers = {"parse_resume": lambda _: WorkResult(next_stage="parse_review")}
    claimed, barrier = [], threading.Barrier(6)

    def claim():
        barrier.wait()
        work = Worker(environment.db, handlers).claim()
        claimed.append(work)

    with ThreadPoolExecutor(max_workers=6) as executor:
        for future in [executor.submit(claim) for _ in range(6)]:
            future.result()
    ids = [work.task_id for work in claimed if work is not None]
    assert len(ids) == 6 and len(set(ids)) == 6


def test_the_shared_limiter_counts_across_instances_and_expires(postgres_backend, environment):  # noqa: F811
    now = [1000.0]
    first = SharedFailureLimiter(environment.db, "sign_in", 3, 60, clock=lambda: now[0])
    second = SharedFailureLimiter(environment.db, "sign_in", 3, 60, clock=lambda: now[0])
    other_scope = SharedFailureLimiter(environment.db, "links", 3, 60, clock=lambda: now[0])
    for _ in range(3):
        (first, second)[_ % 2].record("ada")
    assert first.retry_after("ada") == second.retry_after("ada") == 60
    assert first.retry_after("grace") == 0 and other_scope.retry_after("ada") == 0
    now[0] += 61
    assert second.retry_after("ada") == 0
    second.record("ada")
    first.clear("ada")
    assert second.retry_after("ada") == 0
    with environment.db.connect() as connection:                     # the table never holds the readable key
        assert "ada" not in " ".join(str(value) for row in connection.execute("SELECT * FROM failure_counters") for value in row)
    assert isinstance(failure_limiter(environment.db, "x", 1, 1), SharedFailureLimiter)


def test_sqlite_keeps_the_in_memory_limiter(tmp_path, monkeypatch):
    from interview_mvp.security import FailureLimiter

    monkeypatch.delenv("INTERVIEW_DATABASE_URL", raising=False)
    database = SqliteDatabase(tmp_path / "limits.db")
    assert isinstance(failure_limiter(database, "x", 1, 1), FailureLimiter)


def test_external_mode_leaves_queued_work_to_a_separate_worker(postgres_backend, environment):  # noqa: F811
    from fastapi.testclient import TestClient

    from interview_mvp.api import create_app

    ran = []
    app = create_app(environment.path, allowed_hosts=("testserver",), generate_profiles=False, parse_resumes=True,
                     screen_candidates=False, background="external")
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "External workers")
        upload(recruiter, base, application(recruiter, base, "Queued Candidate"))
    with TestClient(app, base_url="https://testserver"):          # lifespan runs: it migrates but starts no loops
        import time
        time.sleep(1.5)
    with environment.db.connect() as connection:
        statuses = [row["status"] for row in connection.execute("SELECT status FROM tasks WHERE kind = 'parse_resume'")]
    assert statuses and set(statuses) == {"queued"}, (statuses, ran)


def test_unknown_background_mode_is_rejected(postgres_backend, environment):  # noqa: F811
    from interview_mvp.api import create_app

    with pytest.raises(ValueError):
        create_app(environment.path, allowed_hosts=("testserver",), background="sometimes")


def test_agent_tables_cascade_from_tasks_on_postgres(postgres_backend, environment):  # noqa: F811
    with environment.db.connect(write=True) as connection:
        connection.execute("INSERT INTO openings (id, title) VALUES ('o', 'Role')")
        connection.execute("INSERT INTO applications (id, opening_id, name) VALUES ('a', 'o', 'Name')")
        columns = [row[0] for row in connection.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema = current_schema() AND table_name = 'agent_steps'")]
    assert {"task_id"} <= set(columns)
    with environment.db.connect() as connection:
        references = connection.execute("""SELECT confdeltype FROM pg_constraint WHERE contype = 'f'
                                           AND conrelid = 'agent_steps'::regclass""").fetchall()
    assert references and "c" in {row[0] for row in references}          # ON DELETE CASCADE


def test_sqlite_connection_import_is_unchanged():
    assert sqlite3.sqlite_version_info >= (3, 24)                         # ON CONFLICT DO NOTHING/UPDATE is used
    assert POSTGRES_MIGRATIONS.name == "postgres"
