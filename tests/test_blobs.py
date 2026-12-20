"""Blob storage: the store interface, the S3 adapter (against a fake client, never AWS), and files kept outside the database."""

import hashlib

import pytest

from interview_mvp import blobs
from interview_mvp.blobs import BlobCorrupt, BlobMissing, LocalDiskBlobStore, S3BlobStore, configured_blob_store
from interview_mvp.privacy import erase_candidate
from test_m1 import active_opening, application, environment, upload  # noqa: F401


class FakeClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class FakeS3Client:
    """The three boto3 S3 calls the store makes, kept in memory, recording how they were called."""

    def __init__(self):
        self.objects, self.calls = {}, []

    def put_object(self, **arguments):
        self.calls.append(("put", arguments))
        self.objects[(arguments["Bucket"], arguments["Key"])] = arguments["Body"]

    def get_object(self, *, Bucket, Key):
        self.calls.append(("get", {"Bucket": Bucket, "Key": Key}))
        if (Bucket, Key) not in self.objects:
            raise FakeClientError("NoSuchKey")
        content = self.objects[(Bucket, Key)]
        return {"Body": type("Body", (), {"read": lambda self: content})()}

    def delete_object(self, *, Bucket, Key):
        self.calls.append(("delete", {"Bucket": Bucket, "Key": Key}))
        self.objects.pop((Bucket, Key), None)


@pytest.fixture(params=["disk", "s3"])
def store(request, tmp_path):
    return LocalDiskBlobStore(tmp_path / "blobs") if request.param == "disk" else S3BlobStore(
        "bucket", prefix="ims/dev", kms_key_id="alias/ims", client=FakeS3Client())


def test_every_store_puts_gets_and_deletes_idempotently(store):
    store.put("resumes/abc/1234", b"content", content_type="application/pdf")
    assert store.get("resumes/abc/1234") == b"content"
    store.delete("resumes/abc/1234")
    store.delete("resumes/abc/1234")                                  # erasure can be repeated
    with pytest.raises(BlobMissing):
        store.get("resumes/abc/1234")


@pytest.mark.parametrize("key", ["../escape", "/absolute", "a/../b", "has space", "back\\slash", ""])
def test_unsafe_keys_are_rejected(store, key):
    with pytest.raises(ValueError):
        store.put(key, b"x")


def test_s3_objects_are_encrypted_with_the_configured_kms_key_under_the_prefix():
    client = FakeS3Client()
    S3BlobStore("bucket", prefix="/ims/prod/", kms_key_id="arn:aws:kms:eu-west-1:000000000000:key/example", client=client).put(
        "audio/s/0/digest", b"wav", content_type="audio/wav")
    [(_, call)] = client.calls
    assert call == {"Bucket": "bucket", "Key": "ims/prod/audio/s/0/digest", "Body": b"wav", "ContentType": "audio/wav",
                    "ServerSideEncryption": "aws:kms", "SSEKMSKeyId": "arn:aws:kms:eu-west-1:000000000000:key/example"}


def test_s3_uses_the_bucket_default_key_when_none_is_named():
    client = FakeS3Client()
    S3BlobStore("bucket", client=client).put("a/b", b"x")
    assert client.calls[0][1]["ServerSideEncryption"] == "aws:kms" and "SSEKMSKeyId" not in client.calls[0][1]


def test_the_setting_chooses_the_store(tmp_path, monkeypatch):
    assert configured_blob_store("") is None
    assert isinstance(configured_blob_store(tmp_path.as_uri()), LocalDiskBlobStore)
    monkeypatch.setenv("INTERVIEW_BLOB_KMS_KEY_ID", "alias/ims")
    s3 = configured_blob_store("s3://bucket/some/prefix")
    assert isinstance(s3, S3BlobStore) and (s3.bucket, s3.prefix, s3.kms_key_id) == ("bucket", "some/prefix", "alias/ims")
    with pytest.raises(ValueError):
        configured_blob_store("ftp://nowhere")


def test_inline_blobs_are_unchanged_without_a_store():
    class Inline:
        blob_store = None
        dialect = "sqlite"
    assert blobs.inline(Inline(), b"x") == b"x"
    assert blobs.present(Inline(), blobs.RESUMES, "d") == "(d.contents IS NOT NULL)"


# -- end to end on PostgreSQL with files in a store ---------------------------------------------------------------------

@pytest.fixture
def stored_files(postgres_backend, monkeypatch, tmp_path):
    """PostgreSQL with resumes in a local-disk store. Request it before ``environment`` so the database picks it up."""
    monkeypatch.setenv("INTERVIEW_BLOB_STORE", (tmp_path / "objects").as_uri())
    return tmp_path / "objects"


def test_resumes_live_in_the_store_and_erasure_removes_them(stored_files, environment):  # noqa: F811
    store = environment.db.blob_store
    assert isinstance(store, LocalDiskBlobStore)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Stored files")
        candidate = application(recruiter, base, "Stored Candidate")
        upload(recruiter, base, candidate)
        content = b"%PDF-1.5 synthetic fixture " + candidate["id"].encode()
        digest = hashlib.sha256(content).hexdigest()
        with environment.db.connect() as connection:
            row = connection.execute("SELECT id, contents, blob_key, digest FROM documents").fetchone()
        assert row["contents"] is None and row["blob_key"] == f"resumes/{row['id']}/{digest}"
        assert row["digest"] == digest and store.keys() == [row["blob_key"]]
        url = f"{base}/applications/{candidate['id']}/documents/{row['id']}"
        download = recruiter.get(url)
        assert download.status_code == 200 and download.content == content

        (store.root / row["blob_key"]).write_bytes(b"tampered")             # a changed object is refused, not served
        with pytest.raises(BlobCorrupt):
            environment.workflow.resume(environment.ids["recruiter"], opening["id"], candidate["id"], row["id"])
        (store.root / row["blob_key"]).write_bytes(content)

        erase_candidate(environment.db, candidate["id"], "operator:test")
        assert store.keys() == []
        assert recruiter.get(url).status_code == 404


def test_a_failed_object_delete_stops_erasure_and_it_can_be_repeated(stored_files, environment, monkeypatch):  # noqa: F811
    store = environment.db.blob_store
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Failing store")
        candidate = application(recruiter, base, "Stored Candidate")
        upload(recruiter, base, candidate)
        real_delete = store.delete

        def refuse(key):
            raise OSError("storage unavailable")

        monkeypatch.setattr(store, "delete", refuse)
        with pytest.raises(OSError):
            erase_candidate(environment.db, candidate["id"], "operator:test")
        with environment.db.connect() as connection:               # the transaction rolled back: nothing was erased
            assert connection.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 1
        assert len(store.keys()) == 1
        monkeypatch.setattr(store, "delete", real_delete)
        erase_candidate(environment.db, candidate["id"], "operator:test")
        assert store.keys() == []


def test_replacing_a_resume_deletes_the_old_object_after_commit(stored_files, environment):  # noqa: F811
    store = environment.db.blob_store
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Replacement")
        candidate = application(recruiter, base, "Stored Candidate")
        upload(recruiter, base, candidate)
        with environment.db.connect(write=True) as connection:
            document = connection.execute("SELECT id FROM documents").fetchone()["id"]
            blobs.attach(connection, blobs.RESUMES, (document,), b"second version")
        keys = store.keys()
        assert len(keys) == 1 and keys[0].endswith(hashlib.sha256(b"second version").hexdigest())
