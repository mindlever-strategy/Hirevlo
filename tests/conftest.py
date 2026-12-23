"""Shared test fixtures. Postgres tests run only when a local Postgres is reachable; otherwise they skip with the reason."""

import os
import uuid

import pytest


@pytest.fixture(autouse=True)
def no_real_aws(monkeypatch):
    """A test that would reach a real AWS endpoint (a model call, say) fails instead. Local stand-ins stay reachable."""
    try:
        from botocore.httpsession import URLLib3Session
    except ImportError:
        return
    send = URLLib3Session.send

    def guarded(self, request):
        if not request.url.split("://", 1)[-1].startswith(("127.0.0.1", "localhost")):
            raise AssertionError("A test tried to reach AWS: " + request.url.split("?")[0].split("://", 1)[-1].split("/")[0])
        return send(self, request)
    monkeypatch.setattr(URLLib3Session, "send", guarded)


DEFAULT_POSTGRES_URL = "postgresql://ims_test:ims_test@127.0.0.1:55432/ims_test"
START_HINT = "start it with: docker compose up -d postgres (or set INTERVIEW_TEST_POSTGRES_URL)"


@pytest.fixture(scope="session")
def postgres_url():
    try:
        import psycopg
    except Exception as error:                      # not installed, or its libpq is missing
        pytest.skip(f"psycopg is unavailable ({str(error).splitlines()[0]}); install psycopg[binary]")
    url = os.environ.get("INTERVIEW_TEST_POSTGRES_URL", DEFAULT_POSTGRES_URL)
    try:
        with psycopg.connect(url, connect_timeout=3):
            pass
    except Exception as error:
        pytest.skip(f"no Postgres at the test URL ({type(error).__name__}); {START_HINT}")
    return url


@pytest.fixture
def pg(postgres_url):
    """A connection inside a private schema that is dropped afterwards. Autocommit, so tests control transactions."""
    import psycopg
    from psycopg.rows import dict_row

    schema = "t_" + uuid.uuid4().hex[:12]
    connection = psycopg.connect(postgres_url, autocommit=True, row_factory=dict_row)
    connection.execute(f"CREATE SCHEMA {schema}")
    connection.execute(f"SET search_path TO {schema}, public")
    connection.test_schema = schema
    connection.test_url = postgres_url
    try:
        yield connection
    finally:
        connection.execute(f"DROP SCHEMA {schema} CASCADE")
        connection.close()


def connect_in_schema(connection, **options):
    """A second connection to the same private schema, to test what two writers do."""
    import psycopg
    from psycopg.rows import dict_row

    other = psycopg.connect(connection.test_url, row_factory=dict_row, **options)
    other.execute(f"SET search_path TO {connection.test_schema}, public")
    other.commit()
    return other


# ---- run the whole suite against PostgreSQL --------------------------------------------------------------------
#
#   python -m pytest                              SQLite (the default)
#   INTERVIEW_TEST_BACKEND=postgres python -m pytest        PostgreSQL at INTERVIEW_TEST_POSTGRES_URL
#   INTERVIEW_TEST_BACKEND=postgres INTERVIEW_TEST_BLOBS=disk python -m pytest    ...with files in a blob store
#
# Tests build ``Database(tmp_path / "recruiting.db")``. On PostgreSQL that path only names a private schema, so every
# test still gets an empty database and the same code paths run. PostgreSQL-only tests ask for the ``postgres_backend``
# fixture themselves, so they run under the default SQLite run too whenever a server is reachable.

BACKEND = os.environ.get("INTERVIEW_TEST_BACKEND", "sqlite").strip().lower()
ON_POSTGRES = BACKEND == "postgres"
# Tests owned by another change that inspect SQLite internals (PRAGMA user_version); they need @pytest.mark.sqlite_only.
SQLITE_ONLY_TESTS = {"test_agent_runs.py::test_migration_18_creates_the_agent_tables_and_cascades_from_tasks"}


def pytest_sessionstart(session):
    """A PostgreSQL run without PostgreSQL would skip every test and still look like a pass, so it stops here instead."""
    if BACKEND not in {"sqlite", "postgres"}:
        pytest.exit("INTERVIEW_TEST_BACKEND must be 'sqlite' or 'postgres'", returncode=4)
    if not ON_POSTGRES:
        return
    url = os.environ.get("INTERVIEW_TEST_POSTGRES_URL", DEFAULT_POSTGRES_URL)
    try:
        import psycopg

        with psycopg.connect(url, connect_timeout=5):
            pass
    except Exception as error:
        pytest.exit(f"INTERVIEW_TEST_BACKEND=postgres, but the test database can't be used ({type(error).__name__}); {START_HINT}", returncode=4)


def pytest_configure(config):
    config.addinivalue_line("markers", "sqlite_only: exercises SQLite file migrations or SQLite internals; skipped on PostgreSQL")


def pytest_collection_modifyitems(config, items):
    for item in items:
        if item.nodeid.split("/")[-1] in SQLITE_ONLY_TESTS:
            item.add_marker(pytest.mark.sqlite_only)
        if ON_POSTGRES and item.get_closest_marker("sqlite_only"):
            item.add_marker(pytest.mark.skip(reason="SQLite-specific test; the PostgreSQL equivalent is in test_postgres_database.py"))


@pytest.fixture
def postgres_backend(monkeypatch, postgres_url, tmp_path_factory):
    """Make ``Database(path)`` return a PostgresDatabase on a private schema named after the path; drop it afterwards."""
    from interview_mvp.postgres import PostgresDatabase

    schemas = []

    def schema_for_path(path):
        schema = "t_" + uuid.uuid5(uuid.NAMESPACE_URL, str(path)).hex[:16]
        if schema not in schemas:
            schemas.append(schema)
        return schema

    monkeypatch.setenv("INTERVIEW_DATABASE_URL", postgres_url)
    monkeypatch.setattr(PostgresDatabase, "schema_for_path", staticmethod(schema_for_path))
    if os.environ.get("INTERVIEW_TEST_BLOBS") == "disk":
        monkeypatch.setenv("INTERVIEW_BLOB_STORE", tmp_path_factory.mktemp("blobs").as_uri())
    yield schemas
    import psycopg

    PostgresDatabase.close_all()
    with psycopg.connect(postgres_url, autocommit=True) as connection:
        for schema in schemas:
            connection.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')


@pytest.fixture(autouse=ON_POSTGRES)
def _backend(request):
    if ON_POSTGRES:
        request.getfixturevalue("postgres_backend")

def dump_database(connection) -> str:
    """Every row of every table as text, to assert that erased content is nowhere in the database."""
    if connection.dialect == "sqlite":
        return "\n".join(connection.iterdump())
    tables = [row[0] for row in connection.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'")]
    return "\n".join(row[0] for table in tables for row in connection.execute(f'SELECT row_to_json(t)::text FROM "{table}" t'))
