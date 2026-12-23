"""PostgreSQL back end: a connection pool behind the same ``Database.connect(write=...)`` interface as SQLite.

The 400-odd ``connection.execute("... ? ...")`` calls in the application are written for SQLite. Rather than change
all of them at once, ``Connection.execute`` translates the few SQLite-isms they use (``?`` placeholders,
``COLLATE NOCASE``, ``json_extract``) and returns rows that read like ``sqlite3.Row``.

Concurrency differs from SQLite and is handled in two ways. ``connect(write=True)`` is an ordinary READ COMMITTED
transaction, not a global write lock. Code that reads a row and then changes it asks for the row lock with
``connection.row_lock`` (``FOR UPDATE`` here, nothing on SQLite) or guards the update with a version in its WHERE
clause. Set INTERVIEW_DATABASE_SERIALIZE_WRITES=1 to fall back to one writer at a time while auditing a suspect path.
"""

from contextlib import contextmanager
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re
import threading
import weakref

import psycopg
from psycopg import sql
from psycopg.rows import RowMaker
from psycopg.types.numeric import FloatLoader
from psycopg.types.string import TextLoader
from psycopg_pool import ConnectionPool

from .database import MIGRATIONS_DIRECTORY as MIGRATIONS, Database

POSTGRES_MIGRATIONS = MIGRATIONS / "postgres"
WRITER_LOCK = 0x494D5357                     # advisory lock id used only by the optional serialised-writer mode
HIDDEN_COLUMNS = {"rowid"}                  # explicit ordering columns; SQLite never includes rowid in SELECT *


class Row:
    """A result row readable by position or name, like sqlite3.Row (``dict(row)`` and ``row.keys()`` work too)."""

    __slots__ = ("_index", "_values")

    def __init__(self, index, values):
        self._index = index
        self._values = values

    def __getitem__(self, key):
        return self._values[key if isinstance(key, (int, slice)) else self._index[key]]

    def keys(self):
        return list(self._index)

    def __iter__(self):
        return iter(self._values)

    def __len__(self):
        return len(self._values)

    def __eq__(self, other):
        return isinstance(other, Row) and self._values == other._values and self._index == other._index

    def __hash__(self):
        return hash(self._values)

    def __repr__(self):
        return "Row(" + ", ".join(f"{name}={self._values[position]!r}" for name, position in self._index.items()) + ")"


def row_factory(cursor) -> RowMaker:
    names = [column.name for column in cursor.description or ()]
    kept = [position for position, name in enumerate(names) if name not in HIDDEN_COLUMNS]
    index = {names[position]: place for place, position in enumerate(kept)}
    if len(kept) == len(names):
        return lambda values: Row(index, tuple(values))
    return lambda values: Row(index, tuple(values[position] for position in kept))


_JSON_EXTRACT = re.compile(r"json_extract\(\s*([\w.]+)\s*,\s*'\$\.(\w+)'\s*\)", re.IGNORECASE)
_COLLATE_NOCASE = re.compile(r"\bCOLLATE\s+NOCASE\b", re.IGNORECASE)


def _quoted_end(text, start):
    """Index of the closing quote of the SQL string literal that opens at ``start``."""
    position = start + 1
    while position < len(text):
        if text[position] == "'":
            if text[position + 1:position + 2] != "'":
                return position
            position += 1
        position += 1
    return len(text) - 1


@lru_cache(maxsize=4096)
def translate(statement: str, has_parameters: bool) -> str:
    """SQLite statement -> PostgreSQL statement (placeholders, NOCASE collation, json_extract)."""
    pieces, position = [], 0
    escape = "%%" if has_parameters else "%"
    while position < len(statement):
        character = statement[position]
        if character == "'":
            end = _quoted_end(statement, position)
            pieces.append(statement[position:end + 1].replace("%", escape))
            position = end + 1
            continue
        pieces.append("%s" if character == "?" else escape if character == "%" else character)
        position += 1
    text = "".join(pieces)
    text = _COLLATE_NOCASE.sub('COLLATE "nocase"', text)
    return _JSON_EXTRACT.sub(lambda match: f"({match[1]}::jsonb ->> '{match[2]}')", text)


class Connection(psycopg.Connection):
    """psycopg connection that accepts the application's SQLite-flavoured SQL."""

    dialect = "postgres"
    claim_lock = " FOR UPDATE OF tasks SKIP LOCKED"    # lock the task row only, never the opening it joins
    writer = False
    blob_store = None

    @property
    def row_lock(self):
        """Appended to a SELECT whose row is about to be changed; empty in a read-only block."""
        return " FOR UPDATE" if self.writer else ""

    def execute(self, query, params=None, *, prepare=None, binary=False):
        if isinstance(query, str):
            query = translate(query, params is not None)
        return super().execute(query, params, prepare=prepare, binary=binary)

    def executemany(self, query, params_seq):
        cursor = self.cursor()
        cursor.executemany(translate(query, True), params_seq)
        return cursor

    def defer_constraints(self):
        self.execute("SET CONSTRAINTS ALL DEFERRED")

    def make_read_only(self):
        self.execute("SET TRANSACTION READ ONLY")

    def foreign_key_violations(self):
        """PostgreSQL checks foreign keys when the transaction commits, so a committed database has none."""
        return []

    def secure_delete(self):
        """SQLite zeroes deleted pages; PostgreSQL frees them at VACUUM. Rely on storage encryption instead."""

    def after_commit(self, callback):
        self.__dict__.setdefault("_after_commit", []).append(callback)

    def run_after_commit(self):
        for callback in self.__dict__.pop("_after_commit", []):
            callback()


def _configure(connection):
    """Per-connection setup: loaders that make PostgreSQL values look like SQLite's, then the schema."""
    connection.adapters.register_loader("numeric", FloatLoader)   # AVG()/SUM() give floats, as in SQLite
    connection.adapters.register_loader("jsonb", TextLoader)       # JSONB columns come back as text for json.loads()
    connection.commit()


class PostgresDatabase(Database):
    dialect = "postgres"
    # Tests give every database path its own schema: set this to a function path -> schema name.
    schema_for_path = None
    instances = weakref.WeakSet()

    def __init__(self, path=None, *, url=None, schema=None, max_connections=None):
        self.path = Path(path).resolve() if path is not None else Path.cwd().resolve()
        self.url = url or os.environ["INTERVIEW_DATABASE_URL"]
        self.migrate_url = os.environ.get("INTERVIEW_DATABASE_MIGRATE_URL", "").strip() or self.url
        chosen = schema or (self.schema_for_path(self.path) if self.schema_for_path else None)
        self.schema = chosen or os.environ.get("INTERVIEW_DATABASE_SCHEMA", "").strip() or None
        self.max_connections = int(max_connections or os.environ.get("INTERVIEW_DATABASE_POOL_MAX", "10"))
        self.serialize_writes = os.environ.get("INTERVIEW_DATABASE_SERIALIZE_WRITES", "") == "1"
        self._pool = None
        self._pool_lock = threading.Lock()
        self.instances.add(self)
        from .blobs import configured_blob_store
        self.blob_store = configured_blob_store()

    # -- connections ---------------------------------------------------------------------------------------------

    def _connection_options(self):
        return " ".join(filter(None, [
            "-c lock_timeout=15000",
            f"-c search_path={self.schema}" if self.schema else "",
        ]))

    def pool(self):
        with self._pool_lock:
            if self._pool is None:
                self._pool = ConnectionPool(
                    self.url, connection_class=Connection, min_size=0, max_size=self.max_connections, open=True,
                    kwargs={"row_factory": row_factory, "cursor_factory": psycopg.ClientCursor,
                            "options": self._connection_options()},
                    configure=_configure, name=f"ims-{id(self):x}",
                )
            return self._pool

    @classmethod
    def close_all(cls):
        for database in list(cls.instances):
            database.close()

    def close(self):
        with self._pool_lock:
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.close()

    @contextmanager
    def connect(self, *, write: bool = False):
        pool = self.pool()
        connection = pool.getconn()
        connection.writer = write
        connection.blob_store = self.blob_store
        try:
            if write and self.serialize_writes:
                connection.execute("SELECT pg_advisory_xact_lock(%s)", (WRITER_LOCK,))
            yield connection
        except BaseException:
            connection.rollback()
            raise
        else:
            connection.commit()
            connection.run_after_commit()
        finally:
            connection.writer = False
            pool.putconn(connection)

    # -- migrations ----------------------------------------------------------------------------------------------

    @staticmethod
    def migration_files():
        files = []
        for path in sorted(POSTGRES_MIGRATIONS.glob("*.sql")):
            files.append((int(path.name.split("_", 1)[0]), path))
        return files

    @classmethod
    def check_chain(cls):
        """The PostgreSQL chain must be consecutive and cover every SQLite migration (the baseline covers 1..N)."""
        files = cls.migration_files()
        numbers = [number for number, _ in files]
        if not numbers or numbers != list(range(numbers[0], numbers[0] + len(numbers))):
            raise RuntimeError("PostgreSQL migration numbers must be consecutive")
        baseline = numbers[0]
        sqlite_numbers = {int(path.name.split("_", 1)[0]) for path in MIGRATIONS.glob("*.sql")}
        missing = sorted(number for number in sqlite_numbers if number > baseline and number not in numbers)
        if missing:
            raise RuntimeError(
                "SQLite migration(s) " + ", ".join(f"{number:03d}" for number in missing)
                + " have no PostgreSQL translation: add migrations/postgres/NNN_name.sql with the same number")
        return files

    @staticmethod
    def checksum(path: Path) -> str:
        return hashlib.sha256(path.read_text(encoding="utf-8").replace("\r\n", "\n").encode("utf-8")).hexdigest()

    def migrate(self):
        """Apply pending PostgreSQL migrations, one transaction each, under an advisory lock.

        Replaces SQLite's PRAGMA user_version. The lock makes concurrent starts safe: the second process waits,
        then finds nothing left to do.
        """
        files = self.check_chain()
        with psycopg.connect(self.migrate_url, autocommit=True, options=self._connection_options()) as connection:
            lock = ("ims_migrations:" + (self.schema or "public"),)
            # Take the lock before creating the schema: CREATE SCHEMA IF NOT EXISTS is not safe against a concurrent
            # identical statement (one of two simultaneous starts fails with a duplicate key on pg_namespace).
            connection.execute("SELECT pg_advisory_lock(hashtextextended(%s, 0))", lock)
            try:
                if self.schema:
                    connection.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(self.schema)))
                    connection.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(self.schema)))
                if connection.execute("SELECT to_regclass('schema_migrations')").fetchone()[0] is None:
                    connection.execute("""CREATE TABLE schema_migrations (
                        version INTEGER PRIMARY KEY, name TEXT NOT NULL, checksum TEXT NOT NULL,
                        applied_at TIMESTAMPTZ NOT NULL DEFAULT now())""")
                applied = {row[0]: row[1] for row in connection.execute("SELECT version, checksum FROM schema_migrations")}
                known = {number for number, _ in files}
                if applied and max(applied) > max(known):
                    raise RuntimeError("Database schema is newer than this application")
                for number, path in files:
                    digest = self.checksum(path)
                    if number in applied:
                        if applied[number] != digest:
                            raise RuntimeError(f"Migration {path.name} was changed after it was applied")
                        continue
                    if applied and number != max(applied) + 1:
                        raise RuntimeError("Migration numbers must be consecutive")
                    with connection.transaction():
                        connection.execute(path.read_text(encoding="utf-8"))
                        connection.execute("INSERT INTO schema_migrations (version, name, checksum) VALUES (%s, %s, %s)",
                                           (number, path.name, digest))
                    applied[number] = digest
                role = os.environ.get("INTERVIEW_DATABASE_APP_ROLE", "").strip()
                if role:
                    self._grant(connection, role)
            finally:
                connection.execute("SELECT pg_advisory_unlock(hashtextextended(%s, 0))", lock)

    def schema_version(self):
        with self.connect() as connection:
            return connection.execute("SELECT max(version) FROM schema_migrations").fetchone()[0]

    # -- roles ---------------------------------------------------------------------------------------------------

    def grant_application_role(self, role):
        """Give the application's login role exactly the privileges it needs (run as the schema owner)."""
        with psycopg.connect(self.migrate_url, autocommit=True, options=self._connection_options()) as connection:
            self._grant(connection, role)

    def _grant(self, connection, role):
        """Read/write on every table, but the audit and release-control history is append-only for this role.

        Candidate erasure redacts audit rows through ims_redact_audit_event(), which runs with its owner's rights, so
        the role needs no UPDATE on audit_events. The triggers in the baseline stop the owner doing it by accident.
        """
        schema = self.schema or "public"
        role_id, schema_id = sql.Identifier(role), sql.Identifier(schema)
        statements = [
            "GRANT USAGE ON SCHEMA {schema} TO {role}",
            "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA {schema} TO {role}",
            "GRANT USAGE ON ALL SEQUENCES IN SCHEMA {schema} TO {role}",
            "REVOKE UPDATE, DELETE, TRUNCATE ON {schema}.audit_events, {schema}.release_control_events, "
            "{schema}.customer_events FROM {role}",
            "REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON {schema}.schema_migrations FROM {role}",
            "GRANT EXECUTE ON FUNCTION {schema}.ims_redact_audit_event(BIGINT) TO {role}",
        ]
        for statement in statements:
            connection.execute(sql.SQL(statement).format(schema=schema_id, role=role_id))
