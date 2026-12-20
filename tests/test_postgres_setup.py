"""Postgres capabilities the migration relies on, checked against a real server. Skipped when none is reachable.

Each test replaces one SQLite behaviour the code depends on today (see the plan, part B): the single-writer lock,
rowid ordering, case-insensitive columns, INSERT OR IGNORE, the user_version migration counter.
"""

import threading

from conftest import connect_in_schema


def test_server_is_new_enough(pg):
    assert int(pg.execute("SHOW server_version_num").fetchone()["server_version_num"]) >= 140000


def test_two_workers_never_claim_the_same_task(pg):
    """Replaces BEGIN IMMEDIATE around Worker.claim: FOR UPDATE SKIP LOCKED hands each worker a different row."""
    pg.execute("CREATE TABLE tasks (id text PRIMARY KEY, status text NOT NULL, ready_at double precision NOT NULL)")
    pg.execute("INSERT INTO tasks VALUES ('a', 'queued', 1), ('b', 'queued', 2)")
    claim = "SELECT id FROM tasks WHERE status = 'queued' ORDER BY ready_at, id LIMIT 1 FOR UPDATE SKIP LOCKED"
    first, second, third = connect_in_schema(pg), connect_in_schema(pg), connect_in_schema(pg)
    try:
        taken_first = first.execute(claim).fetchone()["id"]
        taken_second = second.execute(claim).fetchone()["id"]
        assert {taken_first, taken_second} == {"a", "b"}
        assert third.execute(claim).fetchone() is None             # a third worker finds nothing while both rows are claimed
    finally:
        for connection in (first, second, third):
            connection.rollback()
            connection.close()


def test_a_stale_version_loses_even_when_two_writers_race(pg):
    """Replaces the single-writer lock for check_version: the second update waits, then matches no row."""
    pg.execute("CREATE TABLE applications (id text PRIMARY KEY, stage text NOT NULL, version int NOT NULL)")
    pg.execute("INSERT INTO applications VALUES ('x', 'intake', 1)")
    update = "UPDATE applications SET stage = %s, version = version + 1 WHERE id = 'x' AND version = 1"
    winner, loser = connect_in_schema(pg), connect_in_schema(pg)
    outcome = {}
    try:
        assert winner.execute(update, ("parse_pending",)).rowcount == 1       # holds the row lock, not yet committed

        def contend():
            outcome["rowcount"] = loser.execute(update, ("parse_review",)).rowcount
            loser.commit()

        thread = threading.Thread(target=contend)
        thread.start()
        thread.join(timeout=0.5)
        assert thread.is_alive(), "the second writer should be waiting on the row lock"
        winner.commit()
        thread.join(timeout=5)
        assert outcome["rowcount"] == 0
        assert pg.execute("SELECT stage, version FROM applications").fetchone() == {"stage": "parse_pending", "version": 2}
    finally:
        winner.close(), loser.close()


def test_an_identity_column_replaces_rowid_ordering(pg):
    pg.execute("CREATE TABLE audit_events (seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, action text NOT NULL)")
    for action in ("first", "second", "third"):
        pg.execute("INSERT INTO audit_events (action) VALUES (%s)", (action,))
    assert [row["action"] for row in pg.execute("SELECT action FROM audit_events ORDER BY seq DESC")] == ["third", "second", "first"]


def test_citext_replaces_collate_nocase(pg):
    pg.execute("CREATE EXTENSION IF NOT EXISTS citext")
    pg.execute("CREATE TABLE applications (email citext UNIQUE NOT NULL)")
    pg.execute("INSERT INTO applications VALUES ('Asha@Example.test')")
    assert pg.execute("SELECT count(*) AS n FROM applications WHERE email = 'asha@example.test'").fetchone()["n"] == 1
    try:
        pg.execute("INSERT INTO applications VALUES ('ASHA@example.TEST')")
    except Exception as error:
        assert "unique" in str(error).lower()
    else:
        raise AssertionError("a case-different duplicate must be rejected")


def test_on_conflict_do_nothing_reports_whether_it_inserted(pg):
    """enqueue_task relies on this: the same operation id is a no-op, and the caller re-reads the existing row."""
    pg.execute("CREATE TABLE tasks (id text PRIMARY KEY, operation_id text UNIQUE NOT NULL, payload jsonb NOT NULL)")
    insert = "INSERT INTO tasks VALUES (%s, 'op-1', %s::jsonb) ON CONFLICT (operation_id) DO NOTHING"
    assert pg.execute(insert, ("t1", '{"a": 1}')).rowcount == 1
    assert pg.execute(insert, ("t2", '{"a": 1}')).rowcount == 0
    assert pg.execute("SELECT payload->>'a' AS a FROM tasks WHERE operation_id = 'op-1'").fetchone()["a"] == "1"


def test_an_advisory_lock_serialises_migrations(pg):
    """Replaces PRAGMA user_version plus BEGIN IMMEDIATE: only one process may run the migrator at a time."""
    other = connect_in_schema(pg, autocommit=True)
    try:
        assert pg.execute("SELECT pg_try_advisory_lock(727001) AS got").fetchone()["got"] is True
        assert other.execute("SELECT pg_try_advisory_lock(727001) AS got").fetchone()["got"] is False
        pg.execute("SELECT pg_advisory_unlock(727001)")
        assert other.execute("SELECT pg_try_advisory_lock(727001) AS got").fetchone()["got"] is True
    finally:
        other.close()


def test_the_app_role_can_be_denied_changes_to_the_audit_log(pg):
    """The audit table stays append-only: revoke UPDATE and DELETE from the application role."""
    suffix = pg.test_schema
    role = f"app_{suffix}"
    pg.execute(f"CREATE ROLE {role}")
    try:
        pg.execute("CREATE TABLE audit_events (seq bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, action text)")
        pg.execute(f"GRANT USAGE ON SCHEMA {suffix} TO {role}")
        pg.execute(f"GRANT SELECT, INSERT ON audit_events TO {role}")
        pg.execute("INSERT INTO audit_events (action) VALUES ('opening.created')")
        pg.execute(f"SET ROLE {role}")
        try:
            pg.execute("INSERT INTO audit_events (action) VALUES ('allowed')")
            for statement in ("UPDATE audit_events SET action = 'x'", "DELETE FROM audit_events"):
                try:
                    pg.execute(statement)
                except Exception as error:
                    assert "permission denied" in str(error).lower()
                else:
                    raise AssertionError(f"{statement} should be denied")
        finally:
            pg.execute("RESET ROLE")
    finally:
        pg.execute(f"DROP OWNED BY {role}")
        pg.execute(f"DROP ROLE {role}")
