"""One-off copy of a SQLite database into an empty PostgreSQL schema, verified before anything is committed.

    python -m interview_mvp --db .local/recruiting.db copy-to-postgres --target-url postgresql://... [--blob-store s3://bucket/prefix]

Stop the application first, so the SQLite file does not change while it is read. The whole copy is one PostgreSQL
transaction: every table is copied, then every table is read back and compared with the source by row count and an
order-independent checksum (a sum of per-row SHA-256 digests; blob content is compared by its SHA-256, wherever it ends
up). Only if every table matches does the transaction commit; otherwise nothing is written and any objects already
uploaded to the blob store are removed. The SQLite file is opened read-only and never changed.
"""

import hashlib
import json
from pathlib import Path
import sqlite3

from . import blobs
from .database import MIGRATIONS_DIRECTORY, WorkflowError

POSTGRES_ONLY_TABLES = {"failure_counters", "schema_migrations"}     # no SQLite counterpart; never copied
TARGET_ONLY_COLUMNS = {"rowid", "blob_key"}                          # added by the PostgreSQL baseline
MODULUS = 1 << 256


def latest_sqlite_version() -> int:
    return max(int(path.name.split("_", 1)[0]) for path in MIGRATIONS_DIRECTORY.glob("*.sql"))


def _text(value):
    return value if value is None or isinstance(value, str) else str(value)


def _integer(value):
    if value is None or isinstance(value, int):
        return None if value is None else int(value)
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return int(str(value))


def _decimal(value):
    return None if value is None else float(value)


def _bytes(value):
    return None if value is None else (value.encode("utf-8") if isinstance(value, str) else bytes(value))


def _json(value):
    if value is not None:
        json.loads(value)                                           # refuse text that is not JSON
    return value


COERCE = {"text": _text, "integer": _integer, "bigint": _integer, "smallint": _integer,
          "double precision": _decimal, "bytea": _bytes, "jsonb": _json}


def _normal(kind, value):
    """The value as it must read back, in a form that is the same on both sides of the copy."""
    if value is None:
        return None
    if kind == "bytea":
        return "sha256:" + hashlib.sha256(value).hexdigest()
    if kind == "jsonb":
        return json.dumps(json.loads(value), sort_keys=True, separators=(",", ":"))
    return repr(float(value)) if kind == "double precision" else value


def _digest(position, names, kinds, values) -> int:
    entry = [position] + [[name, _normal(kind, value)] for name, kind, value in zip(names, kinds, values)]
    return int.from_bytes(hashlib.sha256(json.dumps(entry, separators=(",", ":")).encode("utf-8")).digest(), "big")


def _target_tables(connection):
    return {row["table_name"] for row in connection.execute(
        """SELECT table_name FROM information_schema.tables
           WHERE table_schema = current_schema() AND table_type = 'BASE TABLE'""")}


def _target_columns(connection, table):
    return [(row["column_name"], row["data_type"]) for row in connection.execute(
        """SELECT column_name, data_type FROM information_schema.columns
           WHERE table_schema = current_schema() AND table_name = ? ORDER BY ordinal_position""", (table,))]


def copy_to_postgres(source_path, target, *, blob_store=None, batch_size=500) -> dict:
    """Copy and verify. ``target`` is a PostgresDatabase; ``blob_store`` a store, a setting string or None (inline)."""
    source_path = Path(source_path).resolve()
    if not source_path.is_file():
        raise WorkflowError(404, f"SQLite database not found: {source_path}")
    store = blobs.configured_blob_store(blob_store) if isinstance(blob_store, str) else (blob_store or target.blob_store)
    source = sqlite3.connect(f"{source_path.as_uri()}?mode=ro", uri=True, isolation_level=None)
    uploaded = []
    try:
        version = source.execute("PRAGMA user_version").fetchone()[0]
        if version != latest_sqlite_version():
            raise WorkflowError(409, f"The SQLite database is at schema {version}; migrate it to {latest_sqlite_version()} "
                                     "first (start the application once, or run `python -m interview_mvp migrate`).")
        target.migrate()
        source.execute("BEGIN")
        with target.connect(write=True) as connection:
            connection.blob_store = store
            try:
                return _copy(source, connection, store, uploaded, source_path, batch_size)
            except BaseException:
                for key in uploaded:                                 # the transaction rolls back; so do the objects
                    try:
                        store.delete(key)
                    except Exception:                                # best effort: the error being raised matters more
                        pass
                raise
    finally:
        source.close()


def _copy(source, connection, store, uploaded, source_path, batch_size) -> dict:
    connection.defer_constraints()
    source_tables = [row[0] for row in source.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    target_tables = _target_tables(connection) - POSTGRES_ONLY_TABLES
    if set(source_tables) != target_tables:
        raise RuntimeError("The schemas differ. Only in SQLite: " + ", ".join(sorted(set(source_tables) - target_tables))
                           + "; only in PostgreSQL: " + ", ".join(sorted(target_tables - set(source_tables))))
    # The migrations seed one row in each of these; the copy brings its own.
    for seeded in ("release_controls", "customers"):
        connection.execute(f"DELETE FROM {seeded}")
    for table in source_tables:
        if connection.execute(f'SELECT 1 FROM "{table}" LIMIT 1').fetchone():
            raise WorkflowError(409, f"The target is not empty ({table} has rows). Use a new, empty database or schema.")

    report, moved = {}, 0
    for table in source_tables:
        columns = _target_columns(connection, table)
        kinds = {name: kind for name, kind in columns}
        source_columns = [row[1] for row in source.execute(f'PRAGMA table_info("{table}")')]
        extra = [name for name in source_columns if name not in kinds]
        missing = [name for name in kinds if name not in source_columns and name not in TARGET_ONLY_COLUMNS]
        if extra or missing:
            raise RuntimeError(f"Columns of {table} differ. Only in SQLite: {extra}; only in PostgreSQL: {missing}")
        blob = next((column for column in blobs.ALL_BLOB_COLUMNS if column.table == table), None)
        has_rowid, has_blob_key = "rowid" in kinds, "blob_key" in kinds
        insert_columns = source_columns + (["rowid"] if has_rowid else []) + (["blob_key"] if has_blob_key else [])
        statement = (f'INSERT INTO "{table}" ({", ".join(insert_columns)}) OVERRIDING SYSTEM VALUE '
                     f'VALUES ({", ".join("?" for _ in insert_columns)})')
        digest_columns = [name for name in source_columns]
        digest_kinds = [kinds[name] for name in digest_columns]
        select = f'SELECT rowid AS "_position", {", ".join(chr(34) + name + chr(34) for name in source_columns)} FROM "{table}" ORDER BY rowid'

        rows = checksum = 0
        pending = []
        for record in source.execute(select):
            position, values = record[0], list(record[1:])
            for index, (name, kind) in enumerate(zip(digest_columns, digest_kinds)):
                try:
                    values[index] = COERCE[kind](values[index])
                except (ValueError, TypeError) as error:
                    raise RuntimeError(f"{table}.{name} (row {position}) cannot be stored as {kind}: {error}") from error
            checksum = (checksum + _digest(position if has_rowid else 0, digest_columns, digest_kinds, values)) % MODULUS
            row_values = list(values)
            blob_key = None
            if blob is not None and store is not None and values[source_columns.index(blob.column)] is not None:
                content = values[source_columns.index(blob.column)]
                key_values = [values[source_columns.index(name)] for name in blob.key]
                blob_key = f"{blob.prefix}/{'/'.join(str(value) for value in key_values)}/{hashlib.sha256(content).hexdigest()}"
                store.put(blob_key, content)
                uploaded.append(blob_key)
                row_values[source_columns.index(blob.column)] = None
                moved += 1
            pending.append(tuple(row_values + ([position] if has_rowid else []) + ([blob_key] if has_blob_key else [])))
            rows += 1
            if len(pending) >= batch_size:
                connection.executemany(statement, pending)
                pending = []
        if pending:
            connection.executemany(statement, pending)
        report[table] = {"rows": rows, "checksum": f"{checksum:064x}"}
        _restart_identities(connection, table, kinds, rows)

        # Read the table back out of PostgreSQL (and the blob store) and compare.
        read_columns = ", ".join(chr(34) + name + chr(34) for name in source_columns)
        extras = (', "blob_key"' if has_blob_key else "") + (', rowid AS "_position"' if has_rowid else "")
        rows_back = back = 0
        for record in connection.execute(f'SELECT {read_columns}{extras} FROM "{table}"'):
            values = list(record)[:len(source_columns)]
            tail = list(record)[len(source_columns):]
            stored_key = tail[0] if has_blob_key else None
            position = tail[-1] if has_rowid else 0
            if stored_key is not None:
                values[source_columns.index(blob.column)] = blobs.read(connection, blob, _KeyRow(blob, stored_key))
            back = (back + _digest(position, digest_columns, digest_kinds, values)) % MODULUS
            rows_back += 1
        if rows_back != rows or back != checksum:
            raise RuntimeError(f"Verification failed for {table}: {rows} rows ({checksum:064x}) in SQLite, "
                               f"{rows_back} rows ({back:064x}) in PostgreSQL")
    connection.execute("SET CONSTRAINTS ALL IMMEDIATE")              # raises now if any foreign key is broken
    return {"source": str(source_path), "tables": report, "total_rows": sum(entry["rows"] for entry in report.values()),
            "objects_moved_to_blob_store": moved, "verified": True}


class _KeyRow:
    """The one-column row ``blobs.read`` expects, for a row whose content lives in the object store."""

    def __init__(self, column, key):
        self._values = {column.column: None, "blob_key": key}

    def keys(self):
        return list(self._values)

    def __getitem__(self, name):
        return self._values[name]


def _restart_identities(connection, table, kinds, rows):
    """Identity columns were filled explicitly; the next generated value must follow the copied ones."""
    for column in ("rowid", "id"):
        if column in kinds and connection.execute(
                """SELECT is_identity FROM information_schema.columns WHERE table_schema = current_schema()
                   AND table_name = ? AND column_name = ?""", (table, column)).fetchone()["is_identity"] == "YES":
            highest = connection.execute(f'SELECT COALESCE(MAX("{column}"), 0) FROM "{table}"').fetchone()[0]
            # setval, not ALTER ... RESTART: the copy runs with deferred constraints, and ALTER refuses pending trigger events.
            connection.execute("SELECT setval(pg_get_serial_sequence(?, ?), ?, ?)",
                               (f'"{table}"', column, max(int(highest), 1), int(highest) > 0))
