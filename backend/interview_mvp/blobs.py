"""Where resumes, audio, identity images and take-home uploads live.

SQLite keeps them in the table column, as it always did. On PostgreSQL they can instead live in an object store
(Amazon S3 with SSE-KMS in production, a local directory in tests): the row keeps ``blob_key`` and the column is NULL.
The key ends in the SHA-256 of the content, so objects are immutable, a replacement never overwrites, and every read
verifies what it got. Downloads still go through the application's authenticated, opening-scoped routes; nothing here
produces a public URL.

Configure with INTERVIEW_BLOB_STORE:
    unset or empty             blobs stay in the database (the default)
    file:///path/to/dir        a local directory (development and tests)
    s3://bucket/optional/prefix  Amazon S3 (INTERVIEW_BLOB_KMS_KEY_ID names the KMS key; the bucket default otherwise)
"""

from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import threading
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname


class BlobMissing(Exception):
    """The row points at an object the store does not have."""


class BlobCorrupt(Exception):
    """The object's content does not match the digest in its key."""


class BlobStore:
    """The whole interface: three operations on opaque keys."""

    def put(self, key: str, data: bytes, *, content_type: str = "application/octet-stream") -> None:
        raise NotImplementedError

    def get(self, key: str) -> bytes:
        raise NotImplementedError

    def delete(self, key: str) -> None:
        """Remove the object. Deleting a missing object is not an error, so erasure can be repeated."""
        raise NotImplementedError


_SAFE_KEY = re.compile(r"[A-Za-z0-9._=/-]+")


def checked_key(key: str) -> str:
    if not _SAFE_KEY.fullmatch(key) or key.startswith("/") or ".." in key.split("/"):
        raise ValueError("Unsafe blob key")
    return key


class LocalDiskBlobStore(BlobStore):
    """One file per key under a root directory. For development and tests, never for production."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, key):
        path = (self.root / checked_key(key)).resolve()
        if self.root not in path.parents:
            raise ValueError("Unsafe blob key")
        return path

    def put(self, key, data, *, content_type="application/octet-stream"):
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(path.name + f".{threading.get_ident()}.tmp")
        temporary.write_bytes(data)
        os.replace(temporary, path)

    def get(self, key):
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as error:
            raise BlobMissing(key) from error

    def delete(self, key):
        self._path(key).unlink(missing_ok=True)

    def keys(self):
        return sorted(path.relative_to(self.root).as_posix() for path in self.root.rglob("*") if path.is_file())


class S3BlobStore(BlobStore):
    """Amazon S3 with server-side encryption under a KMS key. ``client`` is injectable so tests never reach AWS."""

    def __init__(self, bucket, *, prefix="", kms_key_id=None, client=None):
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.kms_key_id = kms_key_id
        if client is None:
            import boto3
            client = boto3.client("s3")
        self.client = client

    def _key(self, key):
        return f"{self.prefix}/{checked_key(key)}" if self.prefix else checked_key(key)

    def put(self, key, data, *, content_type="application/octet-stream"):
        arguments = {"Bucket": self.bucket, "Key": self._key(key), "Body": data, "ContentType": content_type,
                     "ServerSideEncryption": "aws:kms"}
        if self.kms_key_id:
            arguments["SSEKMSKeyId"] = self.kms_key_id
        self.client.put_object(**arguments)

    def get(self, key):
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read()
        except Exception as error:                                   # botocore's NoSuchKey is a ClientError
            if getattr(error, "response", {}).get("Error", {}).get("Code") in {"NoSuchKey", "404"}:
                raise BlobMissing(key) from error
            raise

    def delete(self, key):
        self.client.delete_object(Bucket=self.bucket, Key=self._key(key))     # S3 deletes of absent keys succeed


def configured_blob_store(setting: str | None = None) -> BlobStore | None:
    setting = (os.environ.get("INTERVIEW_BLOB_STORE", "") if setting is None else setting).strip()
    if not setting:
        return None
    parsed = urlparse(setting)
    if parsed.scheme == "file":
        return LocalDiskBlobStore(url2pathname(unquote(parsed.path)))
    if parsed.scheme == "s3" and parsed.netloc:
        return S3BlobStore(parsed.netloc, prefix=parsed.path, kms_key_id=os.environ.get("INTERVIEW_BLOB_KMS_KEY_ID") or None)
    raise ValueError("INTERVIEW_BLOB_STORE must be empty, file:///directory or s3://bucket/prefix")


@dataclass(frozen=True)
class BlobColumn:
    table: str
    column: str
    key: tuple[str, ...]            # the columns that identify one row
    prefix: str                     # first part of the object key

    def where(self, alias=None):
        qualifier = f"{alias}." if alias else ""
        return " AND ".join(f"{qualifier}{name} = ?" for name in self.key)


RESUMES = BlobColumn("documents", "contents", ("id",), "resumes")
AUDIO = BlobColumn("assessment_answers", "audio", ("session_id", "question_index"), "audio")
IDENTITY_IMAGES = BlobColumn("identity_captures", "image", ("id",), "identity")
UPLOADS = BlobColumn("round_sessions", "upload", ("id",), "uploads")
ALL_BLOB_COLUMNS = (RESUMES, AUDIO, IDENTITY_IMAGES, UPLOADS)


def _store(connection):
    return getattr(connection, "blob_store", None)


def inline(connection, data):
    """What to put in the BLOB column when inserting a row: the bytes, or an empty placeholder when an object store holds
    them. ``attach`` replaces the placeholder with NULL and a key in the same transaction, so the table's
    "has content" constraints hold at every statement."""
    return data if _store(connection) is None else b""


def attach(connection, column: BlobColumn, key_values, data: bytes, content_type="application/octet-stream"):
    """After the row is inserted or its column changed, move ``data`` to the object store (no-op for inline blobs)."""
    store = _store(connection)
    if store is None:
        return
    digest = hashlib.sha256(data).hexdigest()
    key = f"{column.prefix}/{'/'.join(str(value) for value in key_values)}/{digest}"
    previous = connection.execute(f"SELECT blob_key FROM {column.table} WHERE {column.where()}", tuple(key_values)).fetchone()
    store.put(key, data, content_type=content_type)
    connection.execute(f"UPDATE {column.table} SET {column.column} = NULL, blob_key = ? WHERE {column.where()}",
                       (key, *key_values))
    if previous is not None and previous["blob_key"] not in (None, key):
        connection.after_commit(lambda old=previous["blob_key"]: store.delete(old))


def present(connection, column: BlobColumn, alias=None):
    """SQL that is true for rows that have content, whichever place it is stored."""
    qualifier = f"{alias}." if alias else ""
    external = f" OR {qualifier}blob_key IS NOT NULL" if connection.dialect == "postgres" else ""
    return f"({qualifier}{column.column} IS NOT NULL{external})"


def select_columns(connection, column: BlobColumn, alias=None):
    """The columns a reader needs: the bytes and, on PostgreSQL, the object key."""
    qualifier = f"{alias}." if alias else ""
    external = f", {qualifier}blob_key" if connection.dialect == "postgres" else ""
    return f"{qualifier}{column.column}{external}"


def has_content(row, column: BlobColumn) -> bool:
    """Whether a row selected with SELECT * (or the blob columns) holds content, inline or stored."""
    return row[column.column] is not None or ("blob_key" in row.keys() and row["blob_key"] is not None)


def read(connection, column: BlobColumn, row) -> bytes | None:
    """The content of a row selected with ``select_columns``; None when the row has none."""
    key = row["blob_key"] if "blob_key" in row.keys() else None
    if key is None:
        return row[column.column]
    store = _store(connection)
    if store is None:
        raise BlobMissing(key)
    data = store.get(key)
    if hashlib.sha256(data).hexdigest() != key.rsplit("/", 1)[-1]:
        raise BlobCorrupt(key)
    return data


def keys_where(connection, column: BlobColumn, condition: str, parameters=()):
    """Object keys of the rows matching ``condition`` (SQL over the column's table, alias t), for erasure."""
    if connection.dialect != "postgres":
        return []
    return [row["blob_key"] for row in connection.execute(
        f"SELECT t.blob_key FROM {column.table} t WHERE t.blob_key IS NOT NULL AND ({condition})", tuple(parameters))]


def delete_keys(connection, keys):
    """Delete objects now, inside the caller's transaction: if one fails, the caller's rows are not deleted either."""
    store = _store(connection)
    if keys and store is None:
        raise RuntimeError("Rows point at stored objects but INTERVIEW_BLOB_STORE is not set")
    for key in keys:
        store.delete(key)
