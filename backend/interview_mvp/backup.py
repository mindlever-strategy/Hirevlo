"""Nightly encrypted backups of the SQLite database, a verified restore, and erasures that survive a restore.

With SQLite every uploaded file (resumes, audio, identity images, take-home uploads) lives inside the database file,
so a copy of that file is a copy of all candidate data. A backup is:

    backups/<id>/database.sqlite.gz             the database, copied online with SQLite's backup API
    backups/<id>/agent-checkpoints.sqlite.gz    the screening agent's checkpoint store, when there is one
    backups/<id>/manifest.json                  written last; a backup without it is incomplete and never restored

Each copy is checked (``PRAGMA integrity_check``, schema version) before it is compressed and uploaded, and again,
with its SHA-256, before a restore puts it in place.

Erasure and backups: an erased candidate must not come back from a restore. ``privacy.erase_candidate`` calls
``record_erasure``, which writes an entry holding only application ids and the time to ``erasures/`` in the backup
store and to a local log beside the database. ``restore`` then runs ``reapply_erasures``, which erases again every
logged application that the restored database still holds.

Settings:
    INTERVIEW_BACKUP_URL              s3://bucket/prefix (production: SSE-KMS) or file:///directory (tests, drills)
    INTERVIEW_BACKUP_KMS_KEY          KMS key id or ARN; required for s3://
    INTERVIEW_BACKUP_RETENTION_DAYS   default 30. A folder store is pruned after each successful backup. On S3 the
                                      bucket's lifecycle rule expires objects (the pilot host role cannot delete
                                      backups, so a compromised host cannot remove them); set both to the same days.
    INTERVIEW_ERASURE_LOG_PATH        default: erasure-log.jsonl beside the database
"""

from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
from urllib.parse import unquote, urlparse
from urllib.request import url2pathname
from uuid import uuid4
import zlib

from .blobs import checked_key
from .database import DATABASE_URL_VARIABLE, MIGRATIONS_DIRECTORY, SqliteDatabase, WorkflowError, timestamp

BACKUP_URL_VARIABLE = "INTERVIEW_BACKUP_URL"
KMS_KEY_VARIABLE = "INTERVIEW_BACKUP_KMS_KEY"
RETENTION_VARIABLE = "INTERVIEW_BACKUP_RETENTION_DAYS"
ERASURE_LOG_VARIABLE = "INTERVIEW_ERASURE_LOG_PATH"
DEFAULT_RETENTION_DAYS = 30
ERASURE_MARGIN_DAYS = 2           # erasure entries outlive the oldest backup by this much
FORMAT = 1
MANIFEST = "manifest.json"
OBJECTS = {"database": "database.sqlite.gz", "agent_checkpoints": "agent-checkpoints.sqlite.gz"}
_TIME = "%Y%m%dT%H%M%SZ"


class BackupError(Exception):
    """A backup or restore was refused or failed. Nothing was replaced."""


# ---- stores ---------------------------------------------------------------------------------------------------------

class FolderStore:
    """Backups in a local directory: for tests and restore drills. Production uses S3."""

    encrypted = False
    lifecycle_retention = False       # pruned by take_backup

    def __init__(self, root):
        self.root = Path(root).resolve()

    def _path(self, key):
        path = (self.root / checked_key(key)).resolve()
        if self.root not in path.parents:
            raise ValueError("Unsafe backup key")
        return path

    def describe(self):
        return self.root.as_uri()

    def put_file(self, key, source):
        target = self._path(key)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        shutil.copyfile(source, temporary)
        os.replace(temporary, target)

    def put_bytes(self, key, data):
        target = self._path(key)
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_bytes(data)
        os.replace(temporary, target)

    def get_file(self, key, target):
        try:
            shutil.copyfile(self._path(key), target)
        except FileNotFoundError as error:
            raise BackupError(f"The backup store has no object {key}") from error

    def get_bytes(self, key):
        try:
            return self._path(key).read_bytes()
        except FileNotFoundError as error:
            raise BackupError(f"The backup store has no object {key}") from error

    def keys(self, prefix):
        base = self.root / prefix
        if not base.exists():
            return []
        return sorted(path.relative_to(self.root).as_posix() for path in base.rglob("*")
                      if path.is_file() and not path.name.endswith(".tmp"))

    def delete(self, key):
        self._path(key).unlink(missing_ok=True)


class S3Store:
    """Amazon S3, every object encrypted with SSE-KMS under the given key. ``client`` is injectable for tests."""

    encrypted = True
    lifecycle_retention = True        # the bucket's lifecycle rule expires backups and erasure entries; nothing deletes

    def __init__(self, bucket, *, prefix="", kms_key_id, client=None):
        if not kms_key_id:
            raise BackupError(f"{KMS_KEY_VARIABLE} must name the KMS key for S3 backups")
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.kms_key_id = kms_key_id
        if client is None:
            import boto3
            client = boto3.client("s3")
        self.client = client

    def _key(self, key):
        return f"{self.prefix}/{checked_key(key)}" if self.prefix else checked_key(key)

    def describe(self):
        return f"s3://{self.bucket}/{self.prefix}"

    def _encryption(self):
        return {"ServerSideEncryption": "aws:kms", "SSEKMSKeyId": self.kms_key_id}

    def _require_encrypted(self, key, response):
        if response.get("ServerSideEncryption") != "aws:kms":
            raise BackupError(f"S3 did not report SSE-KMS encryption for {key}; check the bucket and key policy")

    def put_file(self, key, source):
        with open(source, "rb") as handle:        # multipart for large files
            self.client.upload_fileobj(handle, self.bucket, self._key(key), ExtraArgs=self._encryption())
        self._require_encrypted(key, self.client.head_object(Bucket=self.bucket, Key=self._key(key)))

    def put_bytes(self, key, data):
        response = self.client.put_object(Bucket=self.bucket, Key=self._key(key), Body=data,
                                          ContentType="application/json", **self._encryption())
        self._require_encrypted(key, response)

    def get_file(self, key, target):
        try:
            with open(target, "wb") as handle:
                self.client.download_fileobj(self.bucket, self._key(key), handle)
        except Exception as error:
            if _missing(error):
                raise BackupError(f"The backup store has no object {key}") from error
            raise

    def get_bytes(self, key):
        try:
            return self.client.get_object(Bucket=self.bucket, Key=self._key(key))["Body"].read()
        except Exception as error:
            if _missing(error):
                raise BackupError(f"The backup store has no object {key}") from error
            raise

    def keys(self, prefix):
        found, token = [], None
        full = self._key(prefix)
        while True:
            arguments = {"Bucket": self.bucket, "Prefix": full}
            if token:
                arguments["ContinuationToken"] = token
            page = self.client.list_objects_v2(**arguments)
            found += [item["Key"][len(self.prefix) + 1:] if self.prefix else item["Key"] for item in page.get("Contents", [])]
            if not page.get("IsTruncated"):
                return sorted(found)
            token = page["NextContinuationToken"]

    def delete(self, key):
        self.client.delete_object(Bucket=self.bucket, Key=self._key(key))


def _missing(error):
    return getattr(error, "response", {}).get("Error", {}).get("Code") in {"NoSuchKey", "404", "NotFound"}


def configured_store(setting=None, *, environ=os.environ, client=None):
    """The store INTERVIEW_BACKUP_URL names, or None when it is unset."""
    setting = (environ.get(BACKUP_URL_VARIABLE, "") if setting is None else setting).strip()
    if not setting:
        return None
    parsed = urlparse(setting)
    if parsed.scheme == "file":
        return FolderStore(url2pathname(unquote(parsed.path)))
    if parsed.scheme == "s3" and parsed.netloc:
        return S3Store(parsed.netloc, prefix=parsed.path, kms_key_id=environ.get(KMS_KEY_VARIABLE, "").strip(), client=client)
    raise BackupError(f"{BACKUP_URL_VARIABLE} must be s3://bucket/prefix or file:///directory")


def _required_store(store, environ):
    store = store if store is not None else configured_store(environ=environ)
    if store is None:
        raise BackupError(f"Set {BACKUP_URL_VARIABLE} (s3://bucket/prefix, or file:///directory for a drill)")
    return store


# ---- paths and checks -----------------------------------------------------------------------------------------------

def checkpoint_path(database_path, environ=os.environ):
    """Where the agent's SQLite checkpoint store lives (the same rule as agents.runtime), or None if not SQLite."""
    if (environ.get("INTERVIEW_AGENT_CHECKPOINTER") or "sqlite").strip().lower() != "sqlite":
        return None
    configured = environ.get("INTERVIEW_AGENT_CHECKPOINT_PATH", "").strip()
    return Path(configured).resolve() if configured else Path(database_path).resolve().with_name("agent-checkpoints.sqlite")


def erasure_log_path(database_path, environ=os.environ):
    configured = environ.get(ERASURE_LOG_VARIABLE, "").strip()
    return Path(configured).resolve() if configured else Path(database_path).resolve().with_name("erasure-log.jsonl")


def latest_schema():
    return len(list(MIGRATIONS_DIRECTORY.glob("*.sql")))


def _refuse_postgres(environ):
    if environ.get(DATABASE_URL_VARIABLE, "").strip():
        raise BackupError("This backup covers the SQLite pilot database. On PostgreSQL use RDS snapshots "
                          "(reapply-erasures still works after a point-in-time restore).")


def _check(path, label):
    """Integrity check and schema version of a SQLite file, opened read-only."""
    try:
        connection = sqlite3.connect(f"{Path(path).resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as error:
        raise BackupError(f"{label} cannot be opened: {error}") from error
    try:
        problems = [row[0] for row in connection.execute("PRAGMA integrity_check")]
        version = connection.execute("PRAGMA user_version").fetchone()[0]
    except sqlite3.DatabaseError as error:
        raise BackupError(f"{label} is not a readable SQLite database: {error}") from error
    finally:
        connection.close()
    if problems != ["ok"]:
        raise BackupError(f"{label} failed the integrity check: {'; '.join(problems[:5])}")
    return version


def _check_schema(version, label):
    if version < 1:
        raise BackupError(f"{label} has no application schema (version {version})")
    if version > latest_schema():
        raise BackupError(f"{label} has schema {version}, newer than this application ({latest_schema()}); "
                          "restore with the release that wrote it")


def _snapshot(source, target):
    """A consistent copy of the last committed state, taken while the services keep running. One backup step holds
    a read lock for the copy, so writers wait (up to their 15 s busy timeout) instead of changing pages under it."""
    live = sqlite3.connect(source, timeout=30)
    try:
        copy = sqlite3.connect(target)
        try:
            live.backup(copy)
            copy.execute("PRAGMA journal_mode = DELETE")      # a single self-contained file
        finally:
            copy.close()
    finally:
        live.close()


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _compress(source, target):
    with open(source, "rb") as plain, gzip.open(target, "wb", compresslevel=6) as packed:
        shutil.copyfileobj(plain, packed, 1 << 20)


def _decompress(source, target):
    try:
        with gzip.open(source, "rb") as packed, open(target, "wb") as plain:
            shutil.copyfileobj(packed, plain, 1 << 20)
    except (OSError, EOFError, zlib.error) as error:
        raise BackupError(f"The backup object could not be decompressed: {error}") from error


def _now(now):
    return (now or datetime.now(timezone.utc)).astimezone(timezone.utc)


def _parse_time(text):
    try:
        return datetime.strptime(text[:16], _TIME).replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def retention_days(environ=os.environ):
    raw = environ.get(RETENTION_VARIABLE, "").strip()
    try:
        days = int(raw) if raw else DEFAULT_RETENTION_DAYS
    except ValueError as error:
        raise BackupError(f"{RETENTION_VARIABLE} must be a whole number of days") from error
    if days < 1:
        raise BackupError(f"{RETENTION_VARIABLE} must be at least 1")
    return days


# ---- backup ---------------------------------------------------------------------------------------------------------

def take_backup(database_path, store=None, *, environ=os.environ, now=None):
    """Copy, verify, compress and upload the database and the agent checkpoints; then sync the erasure log and delete
    backups past retention. Returns the manifest."""
    _refuse_postgres(environ)
    database_path = Path(database_path).resolve()
    if not database_path.exists():
        raise BackupError(f"No database at {database_path}")
    store = _required_store(store, environ)
    days = retention_days(environ)
    taken = _now(now)
    backup_id = taken.strftime(_TIME) + "-" + uuid4().hex[:6]
    sources = {"database": database_path, "agent_checkpoints": checkpoint_path(database_path, environ)}
    files = []
    # The working copies stay on the database's own (encrypted) volume and are removed when the block ends.
    with tempfile.TemporaryDirectory(prefix=".ims-backup-", dir=database_path.parent) as work:
        for role, source in sources.items():
            if source is None or not source.exists():
                continue
            copy = Path(work) / f"{role}.sqlite"
            _snapshot(source, copy)
            version = _check(copy, f"The {role} copy")
            if role == "database":
                _check_schema(version, "The database copy")
            packed = Path(work) / OBJECTS[role]
            _compress(copy, packed)
            files.append({"role": role, "object": OBJECTS[role], "schema_version": version,
                          "sha256": _sha256(copy), "size": copy.stat().st_size,
                          "compressed_sha256": _sha256(packed), "compressed_size": packed.stat().st_size})
            store.put_file(f"backups/{backup_id}/{OBJECTS[role]}", packed)
    manifest = {"format": FORMAT, "backup_id": backup_id, "taken_at": taken.isoformat(timespec="seconds"),
                "schema_version": files[0]["schema_version"], "files": files}
    store.put_bytes(f"backups/{backup_id}/{MANIFEST}", json.dumps(manifest, indent=2).encode("utf-8"))
    synced = sync_erasure_log(database_path, store, environ=environ)
    pruned = "bucket lifecycle rule" if store.lifecycle_retention else prune(store, now=taken, days=days)
    return manifest | {"store": store.describe(), "encrypted": store.encrypted, "erasure_entries_synced": synced,
                       "retention_days": days, "pruned": pruned}


def _backup_groups(store):
    groups = {}
    for key in store.keys("backups/"):
        parts = key.split("/")
        if len(parts) == 3:
            groups.setdefault(parts[1], []).append(key)
    return groups


def list_backups(store=None, *, environ=os.environ):
    """Every backup in the store, newest first. Incomplete ones (no manifest) are listed so they can be noticed."""
    store = _required_store(store, environ)
    listed = []
    for backup_id, keys in _backup_groups(store).items():
        if f"backups/{backup_id}/{MANIFEST}" not in keys:
            listed.append({"backup_id": backup_id, "complete": False})
            continue
        manifest = json.loads(store.get_bytes(f"backups/{backup_id}/{MANIFEST}"))
        listed.append({"backup_id": backup_id, "complete": True, "taken_at": manifest["taken_at"],
                       "schema_version": manifest["schema_version"],
                       "files": {entry["role"]: entry["compressed_size"] for entry in manifest["files"]}})
    return sorted(listed, key=lambda item: item["backup_id"], reverse=True)


def prune(store, *, now=None, days=DEFAULT_RETENTION_DAYS):
    """Delete backups older than ``days`` (never the newest complete one), incomplete backups older than a day, and
    erasure entries no remaining backup can predate."""
    now = _now(now)
    cutoff = now - timedelta(days=days)
    groups = _backup_groups(store)
    complete = sorted(backup_id for backup_id, keys in groups.items() if f"backups/{backup_id}/{MANIFEST}" in keys)
    newest = complete[-1] if complete else None
    removed = []
    for backup_id, keys in groups.items():
        taken = _parse_time(backup_id)
        if taken is None or backup_id == newest:
            continue
        stale = taken < cutoff if backup_id in complete else taken < now - timedelta(days=1)
        if stale:
            for key in sorted(keys, key=lambda key: key.endswith(MANIFEST), reverse=True):   # manifest first
                store.delete(key)
            removed.append(backup_id)
    erasure_cutoff = now - timedelta(days=days + ERASURE_MARGIN_DAYS)
    for key in store.keys("erasures/"):
        erased = _parse_time(key.rsplit("/", 1)[-1])
        if erased is not None and erased < erasure_cutoff:
            store.delete(key)
    return sorted(removed)


# ---- erasure log ----------------------------------------------------------------------------------------------------

def _erasure_key(entry):
    erased = datetime.fromisoformat(entry["erased_at"]).astimezone(timezone.utc)
    return f"erasures/{erased.strftime(_TIME)}-{entry['id']}.json"


def record_erasure(database, application_ids, *, environ=os.environ, store=None):
    """Log an erasure outside the database: application ids and the time, nothing else. Called by erase_candidate
    inside its transaction, so if the log cannot be written the erasure rolls back and can be run again."""
    entry = {"id": uuid4().hex, "erased_at": timestamp(), "application_ids": sorted(application_ids)}
    data = json.dumps(entry, sort_keys=True)
    store = store if store is not None else configured_store(environ=environ)
    if store is not None:
        store.put_bytes(_erasure_key(entry), data.encode("utf-8"))
    path = erasure_log_path(database.path, environ)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as log:
        log.write(data + "\n")
        log.flush()
        os.fsync(log.fileno())
    return entry


def _local_entries(database_path, environ):
    path = erasure_log_path(database_path, environ)
    if not path.exists():
        return []
    entries = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue                     # a line torn by a crash mid-write; the S3 copy has the entry
    return entries


def erasure_entries(database_path, store=None, *, environ=os.environ):
    """Every logged erasure, local and in the store, oldest first."""
    entries = {entry["id"]: entry for entry in _local_entries(database_path, environ)}
    if store is not None:
        for key in store.keys("erasures/"):
            entry = json.loads(store.get_bytes(key))
            entries[entry["id"]] = entry
    return sorted(entries.values(), key=lambda entry: entry["erased_at"])


def sync_erasure_log(database_path, store, *, environ=os.environ):
    """Copy local entries the store lacks (an erasure run without INTERVIEW_BACKUP_URL set). Returns how many."""
    present = set(store.keys("erasures/"))
    copied = 0
    for entry in _local_entries(database_path, environ):
        key = _erasure_key(entry)
        if key not in present:
            store.put_bytes(key, json.dumps(entry, sort_keys=True).encode("utf-8"))
            copied += 1
    return copied


class _RawMessagesAlreadyDeleted:
    """The provider for a repeated erasure: the first erasure already deleted the raw inbound messages (it could not
    have committed otherwise), so there is nothing left at the provider to delete."""

    def delete_inbound(self, reference):
        pass


def reapply_erasures(database, store=None, *, environ=os.environ):
    """Erase again every logged application the database still holds, e.g. after a restore."""
    from .privacy import erase_candidate

    store = store if store is not None else configured_store(environ=environ)
    entries = erasure_entries(database.path, store, environ=environ)
    erased, failed = [], []
    for application_id in dict.fromkeys(item for entry in entries for item in entry["application_ids"]):
        with database.connect() as connection:
            if connection.execute("SELECT 1 FROM applications WHERE id = ?", (application_id,)).fetchone() is None:
                continue
        try:
            erase_candidate(database, application_id, "system:reapply-erasures",
                            provider=_RawMessagesAlreadyDeleted(), record=False)
            erased.append(application_id)
        except WorkflowError as error:
            failed.append({"application_id": application_id, "reason": str(error)})
    return {"log_entries": len(entries), "store_checked": store is not None, "erased_again": erased, "failed": failed}


# ---- restore --------------------------------------------------------------------------------------------------------

def _manifest(store, backup_id):
    if backup_id in (None, "", "latest"):
        complete = [item for item in list_backups(store) if item["complete"]]
        if not complete:
            raise BackupError("The backup store holds no complete backup")
        backup_id = complete[0]["backup_id"]
    if "/" in backup_id or not _parse_time(backup_id):
        raise BackupError(f"Not a backup id: {backup_id}")
    manifest = json.loads(store.get_bytes(f"backups/{backup_id}/{MANIFEST}"))
    if manifest.get("format") != FORMAT or manifest.get("backup_id") != backup_id:
        raise BackupError(f"Backup {backup_id} has an unknown or mismatched manifest")
    if not any(entry["role"] == "database" for entry in manifest["files"]):
        raise BackupError(f"Backup {backup_id} has no database")
    return manifest


def _require_idle(database_path):
    """Refuse while anything holds the database. The services open a connection per request and per worker step,
    so this catches work in progress; the runbook still requires stopping them first."""
    connection = sqlite3.connect(database_path, timeout=0, isolation_level=None)
    try:
        connection.execute("BEGIN EXCLUSIVE")
        connection.execute("ROLLBACK")
    except sqlite3.OperationalError as error:
        raise BackupError("The database is in use. Stop the ims services (web and worker), then retry.") from error
    finally:
        connection.close()


def restore_backup(database_path, backup_id="latest", store=None, *, force=False, environ=os.environ, now=None):
    """Download and verify a backup, put it in place, pause outgoing email, reapply erasures, and report workflow
    exceptions. An existing database is replaced only with ``force``; its files are kept beside it, renamed."""
    from .operations import set_dispatch_pause
    from .readiness import workflow_exceptions

    _refuse_postgres(environ)
    database_path = Path(database_path).resolve()
    store = _required_store(store, environ)
    manifest = _manifest(store, backup_id)
    backup_id = manifest["backup_id"]
    targets = {"database": database_path, "agent_checkpoints": checkpoint_path(database_path, environ)}
    present = [path for path in targets.values() if path is not None and path.exists()]
    if present and not force:
        raise BackupError(f"{present[0]} exists. Stop the ims services and rerun with --force to replace it "
                          "(the current files are kept beside it).")
    if database_path.exists():
        _require_idle(database_path)
    database_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    set_aside = []
    with tempfile.TemporaryDirectory(prefix=".ims-restore-", dir=database_path.parent) as work:
        staged = {}
        for entry in manifest["files"]:
            packed = Path(work) / entry["object"]
            store.get_file(f"backups/{backup_id}/{entry['object']}", packed)
            if _sha256(packed) != entry["compressed_sha256"]:
                raise BackupError(f"{entry['object']} in backup {backup_id} does not match its checksum: corrupted or altered")
            plain = Path(work) / f"{entry['role']}.sqlite"
            _decompress(packed, plain)
            if _sha256(plain) != entry["sha256"]:
                raise BackupError(f"{entry['object']} in backup {backup_id} decompressed to the wrong content")
            version = _check(plain, f"The {entry['role']} in backup {backup_id}")
            if entry["role"] == "database":
                _check_schema(version, f"The database in backup {backup_id}")
                if version != manifest["schema_version"]:
                    raise BackupError(f"Backup {backup_id} claims schema {manifest['schema_version']} but holds {version}")
            staged[entry["role"]] = plain
        # Everything verified. Move the current files aside (with their journals: a stale -wal or -journal beside the
        # restored file would be replayed into it) and put the restored ones in place.
        stamp = _now(now).strftime(_TIME)
        for role, target in targets.items():
            if target is None:
                continue
            for suffix in ("", "-wal", "-shm", "-journal"):
                current = Path(f"{target}{suffix}")
                if current.exists():
                    aside = Path(f"{target}.pre-restore-{stamp}{suffix}")
                    os.replace(current, aside)
                    set_aside.append(str(aside))
            if role in staged:
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                os.replace(staged[role], target)
    database = SqliteDatabase(database_path)
    database.migrate()
    # The restored database does not know what was sent after the backup was taken. Hold all outgoing email until
    # the operator has reconciled queued work (`resume-email` when done).
    set_dispatch_pause(database, True, "system:restore",
                       f"Restored backup {backup_id}; reconcile queued email before resuming")
    erasures = reapply_erasures(database, store, environ=environ)
    try:
        report = workflow_exceptions(database)
    except WorkflowError as error:
        report = {"error": str(error)}
    return {"backup_id": backup_id, "taken_at": manifest["taken_at"], "restored_to": str(database_path),
            "schema_version": database.schema_version(), "files": sorted(staged), "set_aside": set_aside,
            "email_paused": True, "erasures": erasures, "workflow_exceptions": report}
