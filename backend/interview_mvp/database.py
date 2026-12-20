"""Database access. SQLite is the default; PostgreSQL is selected with INTERVIEW_DATABASE_URL.

Both back ends expose the same interface: ``Database(path).connect(write=...)`` is a context manager that yields a
connection with ``execute``/``executemany``, rows readable by name or position, and one transaction that commits when
the block ends and rolls back when it raises. The PostgreSQL driver lives in ``postgres.py`` and is imported only when
it is selected, so a SQLite-only install does not need psycopg.
"""

from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

try:                                                      # optional: only needed to run against PostgreSQL
    import psycopg
except ImportError:                                       # pragma: no cover - exercised only without psycopg
    psycopg = None

# Catch these instead of sqlite3.IntegrityError / sqlite3.Error so the code does not care which back end is running.
INTEGRITY_ERRORS = (sqlite3.IntegrityError,) + ((psycopg.IntegrityError,) if psycopg else ())
DATABASE_ERRORS = (sqlite3.Error,) + ((psycopg.Error,) if psycopg else ())
DATABASE_URL_VARIABLE = "INTERVIEW_DATABASE_URL"
MIGRATIONS_DIRECTORY = Path(__file__).with_name("migrations")


class WorkflowError(Exception):
    def __init__(self, status: int, message: str, *, headers: dict | None = None):
        super().__init__(message)
        self.status = status
        self.headers = headers


def identifier() -> str:
    return uuid4().hex


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def encode(value) -> str:
    return json.dumps(value, sort_keys=True)


class SqliteConnection(sqlite3.Connection):
    """A SQLite connection with the few back-end specific operations the application needs."""

    dialect = "sqlite"
    row_lock = ""             # SQLite's write lock already serialises writers; nothing to add to a SELECT
    claim_lock = ""           # likewise for the worker's task claim (PostgreSQL: FOR UPDATE SKIP LOCKED)
    blob_store = None

    def defer_constraints(self):
        self.execute("PRAGMA defer_foreign_keys = ON")

    def secure_delete(self):
        self.execute("PRAGMA secure_delete = ON")

    def make_read_only(self):
        self.execute("PRAGMA query_only = ON")

    def foreign_key_violations(self):
        return self.execute("PRAGMA foreign_key_check").fetchall()

    def after_commit(self, callback):
        """Run ``callback`` once this transaction has committed (and never if it rolls back)."""
        self.__dict__.setdefault("_after_commit", []).append(callback)

    def run_after_commit(self):
        for callback in self.__dict__.pop("_after_commit", []):
            callback()


class Database:
    """SQLite. ``Database(path)`` returns a PostgresDatabase instead when INTERVIEW_DATABASE_URL is set."""

    dialect = "sqlite"
    blob_store = None         # blobs stay in their table columns; see blobs.py

    def __new__(cls, path=None, **options):
        if cls is Database:
            url = options.get("url") or os.environ.get(DATABASE_URL_VARIABLE, "").strip()
            if url:
                from .postgres import PostgresDatabase
                cls = PostgresDatabase
        return super().__new__(cls)

    def __init__(self, path: Path):
        self.path = Path(path).resolve()

    def close(self):
        """Nothing to release: every connect() opens and closes its own connection."""

    def schema_version(self) -> int:
        with self.connect() as connection:
            return connection.execute("PRAGMA user_version").fetchone()[0]

    @contextmanager
    def connect(self, *, write: bool = False):
        connection = sqlite3.connect(self.path, timeout=15, isolation_level=None, factory=SqliteConnection)
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            connection.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                yield connection
            except BaseException:
                connection.rollback()
                raise
            else:
                connection.commit()
                connection.run_after_commit()
        finally:
            connection.close()

    def migrate(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        migrations = sorted(MIGRATIONS_DIRECTORY.glob("*.sql"))
        with self.connect() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > len(migrations):
            raise RuntimeError("Database schema is newer than this application")
        for migration in migrations[version:]:
            number = int(migration.name.split("_", 1)[0])
            if number != version + 1:
                raise RuntimeError("Migration numbers must be consecutive")
            self._apply(migration, number)
            version = number

    def _apply(self, migration: Path, number: int):
        """Apply one migration in its own transaction.

        A migration whose first line is ``-- foreign_keys: off`` rebuilds tables. SQLite ignores
        ``PRAGMA foreign_keys`` inside a transaction, and with enforcement on, dropping a parent
        table cascades deletes into its children. Such a migration therefore runs with enforcement
        off and must leave ``PRAGMA foreign_key_check`` empty before it commits.
        """
        text = migration.read_text(encoding="utf-8")
        foreign_keys_off = text.lstrip().splitlines()[0].strip().lower() == "-- foreign_keys: off" if text.strip() else False
        connection = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        try:
            connection.execute(f"PRAGMA foreign_keys = {'OFF' if foreign_keys_off else 'ON'}")
            connection.execute("BEGIN IMMEDIATE")
            try:
                if connection.execute("PRAGMA user_version").fetchone()[0] != number - 1:
                    raise RuntimeError("The database schema changed while migrating; retry the migration")
                statement = ""
                for line in text.splitlines(keepends=True):
                    statement += line
                    if sqlite3.complete_statement(statement):
                        connection.execute(statement)
                        statement = ""
                if statement.strip():
                    raise RuntimeError(f"Incomplete SQL in {migration.name}")
                if foreign_keys_off and connection.execute("PRAGMA foreign_key_check").fetchone() is not None:
                    raise RuntimeError(f"{migration.name} left rows with broken references")
                connection.execute(f"PRAGMA user_version = {number}")
            except BaseException:
                connection.rollback()
                raise
            else:
                connection.commit()
        finally:
            connection.close()


class SqliteDatabase(Database):
    """Always SQLite, whatever INTERVIEW_DATABASE_URL says: for tools and tests that need the SQLite file itself."""


def audit(connection, opening_id, actor, action, justification, previous, updated, *, application_id=None):
    connection.execute(
        """INSERT INTO audit_events
           (opening_id, application_id, actor, action, occurred_at, justification,
            previous_value, updated_value) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (opening_id, application_id, actor, action, timestamp(), justification,
         encode(previous), encode(updated)),
    )


def one(connection, sql, parameters=()):
    row = connection.execute(sql, parameters).fetchone()
    if row is None:
        raise WorkflowError(404, "Record not found")
    return row
