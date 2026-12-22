"""The one-off SQLite -> PostgreSQL copy: row counts and checksums must match, and a bad copy must leave nothing behind."""

import hashlib
from pathlib import Path
import uuid

import pytest

from interview_mvp.blobs import LocalDiskBlobStore
from interview_mvp.copy_to_postgres import copy_to_postgres
from interview_mvp.postgres import PostgresDatabase
from test_m1 import REASON, REQUEST, active_opening, application, environment, upload  # noqa: F401

LATEST_MIGRATION = max(int(path.name[:3]) for path in
                       (Path(__file__).resolve().parents[1] / "backend" / "interview_mvp" / "migrations").glob("[0-9][0-9][0-9]_*.sql"))


@pytest.fixture
def sqlite_only_environment(monkeypatch):
    """Build the fixture database on SQLite even when the suite is running against PostgreSQL."""
    monkeypatch.delenv("INTERVIEW_DATABASE_URL", raising=False)
    monkeypatch.delenv("INTERVIEW_BLOB_STORE", raising=False)


@pytest.fixture
def target(postgres_url):
    import psycopg

    schema = "t_copy_" + uuid.uuid4().hex[:10]
    database = PostgresDatabase(url=postgres_url, schema=schema)
    yield database
    PostgresDatabase.close_all()
    with psycopg.connect(postgres_url, autocommit=True) as connection:
        connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@pytest.fixture
def source(sqlite_only_environment, environment):  # noqa: F811
    """A SQLite database with openings, applications, resumes, audit events, tasks and a paused release control."""
    assert environment.db.dialect == "sqlite"
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Copied opening")
        for name in ("First Candidate", "Second Candidate"):
            upload(recruiter, base, application(recruiter, base, name))
        assert recruiter.post(base + "/actions/pause", json=REASON | {"version": opening["version"]},
                              headers=REQUEST).status_code == 200
    return environment


def test_a_copy_matches_the_source_row_for_row(source, target):
    report = copy_to_postgres(source.path, target)
    assert report["verified"] is True and report["objects_moved_to_blob_store"] == 0
    assert report["tables"]["documents"]["rows"] == 2 and report["tables"]["staff"]["rows"] == 3
    assert report["total_rows"] == sum(table["rows"] for table in report["tables"].values())

    with source.db.connect() as sqlite, target.connect() as postgres:
        for table in report["tables"]:
            assert sqlite.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == \
                postgres.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], table
        assert postgres.execute("SELECT version FROM schema_migrations ORDER BY version DESC LIMIT 1").fetchone()[0] == LATEST_MIGRATION

    # The copy is usable: the same application code reads it, new rows get fresh identities, audit stays append-only.
    with target.connect(write=True) as postgres:
        newest = postgres.execute("SELECT MAX(id) FROM audit_events").fetchone()[0]
        sequence = postgres.execute("SELECT pg_get_serial_sequence('audit_events', 'id')").fetchone()[0]
        assert postgres.execute(f"SELECT last_value FROM {sequence}").fetchone()[0] >= newest


def test_resumes_move_to_the_blob_store_with_their_digests(source, target, tmp_path):
    store = LocalDiskBlobStore(tmp_path / "objects")
    target.blob_store = store
    report = copy_to_postgres(source.path, target, blob_store=store)
    assert report["verified"] is True and report["objects_moved_to_blob_store"] == 2
    with source.db.connect() as sqlite:
        originals = {row["id"]: row["contents"] for row in sqlite.execute("SELECT id, contents FROM documents")}
    with target.connect() as postgres:
        rows = postgres.execute("SELECT id, contents, blob_key FROM documents").fetchall()
    assert {row["id"] for row in rows} == set(originals)
    for row in rows:
        assert row["contents"] is None
        assert row["blob_key"].endswith(hashlib.sha256(originals[row["id"]]).hexdigest())
        assert store.get(row["blob_key"]) == originals[row["id"]]
    assert len(store.keys()) == 2


def test_the_tool_refuses_a_target_that_already_has_data(source, target):
    copy_to_postgres(source.path, target)
    with pytest.raises(Exception, match="(?i)empty|already"):
        copy_to_postgres(source.path, target)


def test_a_failed_verification_rolls_everything_back_and_removes_uploaded_objects(source, target, tmp_path, monkeypatch):
    from interview_mvp import copy_to_postgres as module

    store = LocalDiskBlobStore(tmp_path / "objects")
    target.blob_store = store
    real = module._digest
    calls = {"count": 0}

    def corrupted(position, names, kinds, values):
        if "contents" in names:                      # the documents table: two rows out of SQLite, two back from PostgreSQL
            calls["count"] += 1
        return real(position, names, kinds, values) + (1 if calls["count"] == 3 and "contents" in names else 0)

    monkeypatch.setattr(module, "_digest", corrupted)
    with pytest.raises(Exception, match="Verification failed for documents"):
        copy_to_postgres(source.path, target, blob_store=store)
    assert store.keys() == []                        # the objects it had already uploaded are gone again
    with target.connect() as postgres:
        assert postgres.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
        assert postgres.execute("SELECT COUNT(*) FROM staff").fetchone()[0] == 0
    monkeypatch.setattr(module, "_digest", real)
    assert copy_to_postgres(source.path, target)["verified"] is True       # and a clean retry then succeeds
