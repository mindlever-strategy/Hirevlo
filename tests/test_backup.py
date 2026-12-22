"""Nightly backups, restore, and erasures that survive a restore. Everything runs against a folder store or a stubbed
S3 client: no AWS calls."""

import gzip
import hashlib
import io
import json
import sqlite3
import sys
import threading

import pytest

from interview_mvp import backup
from interview_mvp.backup import BackupError, FolderStore, S3Store
from interview_mvp.database import SqliteDatabase
from interview_mvp.privacy import erase_candidate
from test_m1 import environment  # noqa: F401  (fixture)
from test_m4 import opening_with_policy, verified_application

pytestmark = pytest.mark.sqlite_only          # the backup covers the SQLite pilot database


@pytest.fixture(autouse=True)
def backup_settings(tmp_path, monkeypatch):
    for name in ("INTERVIEW_DATABASE_URL", "INTERVIEW_AGENT_CHECKPOINTER", "INTERVIEW_AGENT_CHECKPOINT_PATH",
                 "INTERVIEW_ERASURE_LOG_PATH", "INTERVIEW_BACKUP_KMS_KEY", "INTERVIEW_BACKUP_RETENTION_DAYS"):
        monkeypatch.delenv(name, raising=False)
    folder = tmp_path / "backups"
    monkeypatch.setenv("INTERVIEW_BACKUP_URL", folder.as_uri())
    return folder


def live_database(tmp_path):
    database = SqliteDatabase(tmp_path / "live" / "recruiting.db")
    database.migrate()
    return database


def checkpoints_beside(database, rows=("thread-1",)):
    path = database.path.with_name("agent-checkpoints.sqlite")
    with sqlite3.connect(path) as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS checkpoints (thread_id TEXT, payload BLOB)")
        connection.executemany("INSERT INTO checkpoints VALUES (?, ?)", [(row, b"state") for row in rows])
    connection.close()
    return path


def scalar(path, sql):
    connection = sqlite3.connect(path)
    try:
        return connection.execute(sql).fetchone()[0]
    finally:
        connection.close()


def test_a_backup_taken_during_writes_is_a_consistent_snapshot(tmp_path):
    database = live_database(tmp_path)
    with sqlite3.connect(database.path) as connection:
        connection.execute("CREATE TABLE ledger (id INTEGER PRIMARY KEY, amount INTEGER NOT NULL)")
    connection.close()
    stop = threading.Event()
    errors = []

    def write():
        # Every transaction inserts +n and -n: any committed state sums to zero with an even row count.
        writer = sqlite3.connect(database.path, timeout=30, isolation_level=None)
        try:
            n = 0
            while not stop.is_set():
                n += 1
                writer.execute("BEGIN IMMEDIATE")
                writer.execute("INSERT INTO ledger (amount) VALUES (?)", (n,))
                writer.execute("INSERT INTO ledger (amount) VALUES (?)", (-n,))
                writer.execute("COMMIT")
        except Exception as error:                     # surfaced by the assertion below
            errors.append(error)
        finally:
            writer.close()

    thread = threading.Thread(target=write)
    thread.start()
    try:
        while scalar(database.path, "SELECT COUNT(*) FROM ledger") < 50:
            pass
        manifests = [backup.take_backup(database.path) for _ in range(3)]
    finally:
        stop.set()
        thread.join()
    assert not errors
    for index, manifest in enumerate(manifests):
        target = tmp_path / f"restore-{index}" / "recruiting.db"
        backup.restore_backup(target, manifest["backup_id"])
        rows = scalar(target, "SELECT COUNT(*) FROM ledger")
        assert rows >= 50 and rows % 2 == 0
        assert scalar(target, "SELECT COALESCE(SUM(amount), 0) FROM ledger") == 0
        assert scalar(target, "PRAGMA integrity_check") == "ok"


def test_restore_round_trip_includes_checkpoints_pauses_email_and_reports(tmp_path, backup_settings):
    database = live_database(tmp_path)
    checkpoints_beside(database, rows=("thread-1", "thread-2"))
    manifest = backup.take_backup(database.path)
    assert manifest["schema_version"] == backup.latest_schema() == database.schema_version()
    assert {entry["role"] for entry in manifest["files"]} == {"database", "agent_checkpoints"}
    assert sorted(path.name for path in (backup_settings / "backups" / manifest["backup_id"]).iterdir()) == [
        "agent-checkpoints.sqlite.gz", "database.sqlite.gz", "manifest.json"]
    assert not list(database.path.parent.glob(".ims-backup-*"))          # working copies are gone
    [listed] = backup.list_backups()
    assert listed["backup_id"] == manifest["backup_id"] and listed["complete"]

    target = tmp_path / "drill" / "recruiting.db"
    result = backup.restore_backup(target)                                  # "latest"
    assert result["backup_id"] == manifest["backup_id"] and result["files"] == ["agent_checkpoints", "database"]
    assert result["set_aside"] == [] and result["email_paused"]
    assert result["workflow_exceptions"]["counts"] == {"incomplete_advances": 0, "retired_sessions": 0,
                                                       "stale_approvals": 0, "booking_exceptions": 0}
    assert scalar(target.with_name("agent-checkpoints.sqlite"), "SELECT COUNT(*) FROM checkpoints") == 2
    with SqliteDatabase(target).connect() as connection:
        assert connection.execute("SELECT email_paused FROM release_controls").fetchone()[0] == 1
        assert connection.execute("SELECT actor FROM release_control_events").fetchone()[0] == "system:restore"


def test_a_corrupted_or_unreadable_backup_is_refused(tmp_path, backup_settings):
    database = live_database(tmp_path)
    manifest = backup.take_backup(database.path)
    folder = backup_settings / "backups" / manifest["backup_id"]
    packed = folder / "database.sqlite.gz"
    original = packed.read_bytes()
    damaged = bytearray(original)
    damaged[len(damaged) // 2] ^= 0xFF
    packed.write_bytes(bytes(damaged))
    target = tmp_path / "drill" / "recruiting.db"
    with pytest.raises(BackupError, match="does not match its checksum"):
        backup.restore_backup(target)
    assert not target.exists()

    # Checksums that match content that is not a database: the integrity check refuses it.
    garbage = b"not a database " * 500
    packed.write_bytes(gzip.compress(garbage))
    entry = next(item for item in manifest["files"] if item["role"] == "database")
    entry |= {"sha256": hashlib.sha256(garbage).hexdigest(), "compressed_sha256": hashlib.sha256(packed.read_bytes()).hexdigest()}
    stored = {key: value for key, value in manifest.items() if key in {"format", "backup_id", "taken_at", "schema_version", "files"}}
    (folder / "manifest.json").write_text(json.dumps(stored))
    with pytest.raises(BackupError, match="not a readable SQLite database"):
        backup.restore_backup(target)
    assert not target.exists()

    # A backup without its manifest is incomplete: listed as such, never chosen as "latest".
    (folder / "manifest.json").unlink()
    assert backup.list_backups() == [{"backup_id": manifest["backup_id"], "complete": False}]
    with pytest.raises(BackupError, match="no complete backup"):
        backup.restore_backup(target)


def test_restore_refuses_to_overwrite_a_live_database_without_force(tmp_path):
    database = live_database(tmp_path)
    checkpoints_beside(database)
    manifest = backup.take_backup(database.path)
    with sqlite3.connect(database.path) as connection:
        connection.execute("CREATE TABLE written_after_backup (id INTEGER)")
    connection.close()
    with pytest.raises(BackupError, match="--force"):
        backup.restore_backup(database.path, manifest["backup_id"])
    assert scalar(database.path, "SELECT COUNT(*) FROM sqlite_master WHERE name = 'written_after_backup'") == 1

    holder = sqlite3.connect(database.path, isolation_level=None)                # the services are still running
    holder.execute("BEGIN IMMEDIATE")
    try:
        with pytest.raises(BackupError, match="in use"):
            backup.restore_backup(database.path, manifest["backup_id"], force=True)
    finally:
        holder.execute("ROLLBACK")
        holder.close()

    result = backup.restore_backup(database.path, manifest["backup_id"], force=True)
    assert scalar(database.path, "SELECT COUNT(*) FROM sqlite_master WHERE name = 'written_after_backup'") == 0
    kept = [path for path in result["set_aside"] if path.endswith("recruiting.db." + path.rsplit(".", 1)[-1])]
    assert kept and scalar(kept[0], "SELECT COUNT(*) FROM sqlite_master WHERE name = 'written_after_backup'") == 1
    assert any("agent-checkpoints.sqlite.pre-restore-" in path for path in result["set_aside"])


def test_an_erasure_after_the_backup_is_reapplied_on_restore(environment, backup_settings):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base = opening_with_policy(environment, recruiter, manager)
        erased, _ = verified_application(environment, recruiter, base, "Erased Fixture", "Python")
        kept, _ = verified_application(environment, recruiter, base, "Kept Fixture", "Python")
    manifest = backup.take_backup(environment.path)

    assert erase_candidate(environment.db, erased["id"], "operator:fixture")["applications_erased"] == 1
    [key] = (backup_settings / "erasures").iterdir()
    entry = json.loads(key.read_text())
    assert set(entry) == {"id", "erased_at", "application_ids"} and entry["application_ids"] == [erased["id"]]
    local = environment.path.with_name("erasure-log.jsonl").read_text().splitlines()
    assert [json.loads(line) for line in local] == [entry]

    result = backup.restore_backup(environment.path, manifest["backup_id"], force=True)
    assert result["erasures"]["erased_again"] == [erased["id"]] and not result["erasures"]["failed"]
    with environment.db.connect() as connection:
        ids = {row[0] for row in connection.execute("SELECT id FROM applications")}
        dump = "\n".join(connection.iterdump())
    assert erased["id"] not in ids and kept["id"] in ids
    assert "erased.fixture@example.test" not in dump and "kept.fixture@example.test" in dump
    assert len(list((backup_settings / "erasures").iterdir())) == 1              # re-erasure is not logged again

    # Idempotent: nothing left to erase.
    assert backup.reapply_erasures(environment.db)["erased_again"] == []


def test_erasure_rolls_back_when_its_log_cannot_be_written(environment, monkeypatch):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base = opening_with_policy(environment, recruiter, manager)
        candidate, _ = verified_application(environment, recruiter, base, "Logged Fixture", "Python")

    class Unwritable(FolderStore):
        def put_bytes(self, key, data):
            raise OSError("synthetic store outage")

    monkeypatch.setattr(backup, "configured_store", lambda **_: Unwritable(environment.path.parent / "x"))
    with pytest.raises(OSError, match="synthetic store outage"):
        erase_candidate(environment.db, candidate["id"], "operator:fixture")
    with environment.db.connect() as connection:
        assert connection.execute("SELECT 1 FROM applications WHERE id = ?", (candidate["id"],)).fetchone()


def test_erasures_logged_without_a_store_reach_it_at_the_next_backup(tmp_path, backup_settings, monkeypatch):
    database = live_database(tmp_path)
    monkeypatch.delenv("INTERVIEW_BACKUP_URL")
    entry = backup.record_erasure(database, {"a" * 32})                             # the operator's shell lacked the setting
    assert not (backup_settings / "erasures").exists()
    monkeypatch.setenv("INTERVIEW_BACKUP_URL", backup_settings.as_uri())
    assert backup.take_backup(database.path)["erasure_entries_synced"] == 1
    assert [item["id"] for item in backup.erasure_entries(database.path, FolderStore(backup_settings))] == [entry["id"]]
    assert backup.take_backup(database.path)["erasure_entries_synced"] == 0


def test_backups_past_retention_are_deleted(tmp_path, backup_settings):
    from datetime import datetime, timedelta, timezone

    database = live_database(tmp_path)
    now = datetime(2026, 12, 20, 2, 30, tzinfo=timezone.utc)
    old = backup.take_backup(database.path, now=now - timedelta(days=31))
    recent = backup.take_backup(database.path, now=now - timedelta(days=29))
    store = FolderStore(backup_settings)
    store.put_bytes("backups/20261219T000000Z-abcdef/database.sqlite.gz", b"partial")      # incomplete, a day old
    store.put_bytes("erasures/20261101T000000Z-" + "b" * 32 + ".json", b"{}")             # older than any backup
    store.put_bytes("erasures/20261210T000000Z-" + "c" * 32 + ".json", b"{}")
    latest = backup.take_backup(database.path, now=now)
    assert latest["retention_days"] == 30 and latest["pruned"] == [old["backup_id"], "20261219T000000Z-abcdef"]
    assert [item["backup_id"] for item in backup.list_backups()] == [latest["backup_id"], recent["backup_id"]]
    assert store.keys("erasures/") == ["erasures/20261210T000000Z-" + "c" * 32 + ".json"]


def test_backup_and_restore_refuse_postgresql(tmp_path, monkeypatch):
    database = live_database(tmp_path)
    monkeypatch.setenv("INTERVIEW_DATABASE_URL", "postgresql://example.invalid/ims")
    with pytest.raises(BackupError, match="RDS snapshots"):
        backup.take_backup(database.path)
    with pytest.raises(BackupError, match="RDS snapshots"):
        backup.restore_backup(database.path)


# ---- S3 with a stubbed client ---------------------------------------------------------------------------------------

class MissingKey(Exception):
    response = {"Error": {"Code": "NoSuchKey"}}


class FakeS3:
    """The S3 calls the store makes. Records the encryption asked for; pages listings two keys at a time."""

    def __init__(self, *, encrypts=True):
        self.objects, self.encryption, self.encrypts = {}, {}, encrypts

    def _store(self, bucket, key, data, arguments):
        assert bucket == "ims-backups"
        self.objects[key] = data
        self.encryption[key] = (arguments.get("ServerSideEncryption"), arguments.get("SSEKMSKeyId"))

    def upload_fileobj(self, handle, bucket, key, ExtraArgs=None):
        self._store(bucket, key, handle.read(), ExtraArgs or {})

    def put_object(self, *, Bucket, Key, Body, ContentType=None, **arguments):
        self._store(Bucket, Key, Body, arguments)
        return {"ServerSideEncryption": arguments.get("ServerSideEncryption") if self.encrypts else "AES256"}

    def head_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise MissingKey(Key)
        return {"ServerSideEncryption": self.encryption[Key][0] if self.encrypts else "AES256"}

    def download_fileobj(self, bucket, key, handle):
        if key not in self.objects:
            raise MissingKey(key)
        handle.write(self.objects[key])

    def get_object(self, *, Bucket, Key):
        if Key not in self.objects:
            raise MissingKey(Key)
        return {"Body": io.BytesIO(self.objects[Key])}

    def list_objects_v2(self, *, Bucket, Prefix, ContinuationToken=None):
        keys = sorted(key for key in self.objects if key.startswith(Prefix))
        start = int(ContinuationToken or 0)
        page = keys[start:start + 2]
        more = start + 2 < len(keys)
        return {"Contents": [{"Key": key} for key in page], "IsTruncated": more} | (
            {"NextContinuationToken": str(start + 2)} if more else {})

    def delete_object(self, *, Bucket, Key):
        self.deleted = True
        self.objects.pop(Key, None)


KEY_ARN = "arn:aws:kms:ap-south-1:111122223333:key/test"


def test_s3_backups_are_encrypted_with_the_kms_key_and_restore(tmp_path):
    database = live_database(tmp_path)
    checkpoints_beside(database)
    client = FakeS3()
    store = backup.configured_store("s3://ims-backups/pilot/nightly", environ={"INTERVIEW_BACKUP_KMS_KEY": KEY_ARN},
                                    client=client)
    assert isinstance(store, S3Store) and store.encrypted
    manifest = backup.take_backup(database.path, store)
    backup.record_erasure(database, {"d" * 32}, store=store)
    assert all(key.startswith("pilot/nightly/") for key in client.objects)
    assert set(client.encryption.values()) == {("aws:kms", KEY_ARN)}
    assert len(client.objects) == 4                                      # two files, the manifest, one erasure entry
    assert manifest["pruned"] == "bucket lifecycle rule"                  # the host role has no s3:DeleteObject
    assert not hasattr(client, "deleted")
    assert [item["backup_id"] for item in backup.list_backups(store)] == [manifest["backup_id"]]
    target = tmp_path / "drill" / "recruiting.db"
    result = backup.restore_backup(target, store=store)
    assert result["files"] == ["agent_checkpoints", "database"] and result["erasures"]["log_entries"] == 1
    with pytest.raises(BackupError, match="no object"):
        backup.restore_backup(tmp_path / "other" / "recruiting.db", "20200101T000000Z-000000", store=store)


def test_s3_backups_require_a_kms_key_and_confirmed_encryption(tmp_path):
    with pytest.raises(BackupError, match="INTERVIEW_BACKUP_KMS_KEY"):
        backup.configured_store("s3://ims-backups/pilot", environ={}, client=FakeS3())
    with pytest.raises(BackupError, match="must be s3://"):
        backup.configured_store("https://example.invalid/backups", environ={})
    database = live_database(tmp_path)
    store = S3Store("ims-backups", kms_key_id=KEY_ARN, client=FakeS3(encrypts=False))
    with pytest.raises(BackupError, match="SSE-KMS"):
        backup.take_backup(database.path, store)


def test_the_command_line_backs_up_lists_and_restores(tmp_path, monkeypatch, capsys):
    from interview_mvp.__main__ import main

    database = live_database(tmp_path)

    def run(*arguments):
        monkeypatch.setattr(sys, "argv", ["interview_mvp", *arguments])
        main()
        return json.loads(capsys.readouterr().out)

    taken = run("--db", str(database.path), "backup")
    assert run("list-backups")[0]["backup_id"] == taken["backup_id"]
    monkeypatch.setattr(sys, "argv", ["interview_mvp", "--db", str(database.path), "restore"])
    with pytest.raises(SystemExit) as refused:
        main()
    assert refused.value.code == 1 and "--force" in capsys.readouterr().err
    restored = run("--db", str(database.path), "restore", taken["backup_id"], "--force")
    assert restored["backup_id"] == taken["backup_id"] and restored["email_paused"]
    assert run("--db", str(database.path), "reapply-erasures")["erased_again"] == []
