from email.message import EmailMessage
import json

import pytest

from conftest import dump_database

from interview_mvp.database import INTEGRITY_ERRORS, WorkflowError, identifier
from interview_mvp.privacy import erase_candidate
from interview_mvp.worker import Worker, WorkResult
from test_m1 import environment
from test_m4 import verified_application
from test_m5 import approval, approved_candidate, make_draft, message
from test_ses import BUCKET, INBOUND, OUTBOUND, ProviderFixture, integration


class ErasureProvider(ProviderFixture):
    def __init__(self):
        super().__init__()
        self.deleted_objects = []
        self.fail_delete = False

    def delete_object(self, *, Bucket, Key):
        assert Bucket == BUCKET
        if self.fail_delete:
            raise OSError("Synthetic raw-object deletion failure")
        self.deleted_objects.append(Key)
        self.objects.pop(Key, None)


def test_candidate_erasure_preserves_other_records_and_suppresses_email_replay(environment):
    fixture = ErasureProvider()
    provider = integration(fixture)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base, candidate, url = approved_candidate(environment, recruiter, manager, name="Private Fixture")
        surviving, surviving_url = verified_application(environment, recruiter, base, "Separate Fixture", "Python")
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        runner = Worker(environment.db, {"candidate_email": lambda work: WorkResult(provider_reference=provider.send(work))})
        assert runner.run_once()
        outbound_reference = message(recruiter, url, draft)["sends"][0]["provider_reference"]
        aliases = fixture.requests[0]["ReplyToAddresses"]
        mime = EmailMessage()
        mime["From"] = candidate["email"]
        mime["To"] = aliases[0]
        mime["Subject"] = "Private personal content"
        mime.set_content("Private Fixture identifying communication")
        fixture.objects["inbound/erase-reply"] = mime.as_bytes()
        receipt = {"notificationType": "Received", "mail": {"messageId": "erase-reply"}, "receipt": {
            "timestamp": "2026-01-01T03:00:00Z", "recipients": aliases,
            "action": {"type": "S3", "bucketName": BUCKET, "objectKey": "erase-reply"},
        }}
        delivery = {"eventType": "Delivery", "mail": {"messageId": outbound_reference},
                    "delivery": {"timestamp": "2026-01-01T03:00:00Z"}}
        fixture.add("reply-event", INBOUND, receipt)
        fixture.add("delivery-event", OUTBOUND, delivery)
        assert provider.poll(environment.db)
        reply = recruiter.get(url + "/email").json()["replies"][0]
        make_draft(recruiter, url, reply["id"])

        # A remote deletion failure leaves local records available for a safe retry.
        fixture.fail_delete = True
        with pytest.raises(OSError, match="Synthetic raw-object deletion failure"):
            erase_candidate(environment.db, candidate["id"], "operator:fixture", provider=provider)
        assert recruiter.get(url).status_code == 200
        fixture.fail_delete = False
        alias_id = identifier()
        with environment.db.connect(write=True) as connection:
            connection.execute("INSERT INTO applications (id, opening_id, name, linked_application_id) VALUES (?, ?, ?, ?)",
                               (alias_id, opening["id"], "Private Fixture alias", candidate["id"]))

        result = erase_candidate(environment.db, candidate["id"], "operator:fixture", provider=provider)
        assert result == {"applications_erased": 2, "provider_replies_erased": 1}
        assert fixture.deleted_objects == ["inbound/erase-reply"] and not fixture.objects
        assert recruiter.get(url).status_code == 404
        assert recruiter.get(base + "/applications/" + alias_id).status_code == 404
        assert recruiter.get(surviving_url).json()["id"] == surviving["id"]

        with environment.db.connect() as connection:
            assert not connection.foreign_key_violations()
            assert connection.execute("SELECT COUNT(*) FROM email_replies").fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM email_provider_events").fetchone()[0] == 0
            redacted = connection.execute("SELECT * FROM audit_events WHERE updated_value = ?",
                                          (json.dumps({"redacted": True}),)).fetchall()
            assert redacted and all(row["application_id"] is None and row["previous_value"] == "null" for row in redacted)
            assert connection.execute("SELECT COUNT(*) FROM audit_events WHERE action = 'candidate.erased'").fetchone()[0] == 1
            dump = dump_database(connection)
            assert "Private Fixture" not in dump and candidate["email"] not in dump and candidate["id"] not in dump
        with environment.db.connect(write=True) as connection:
            with pytest.raises(INTEGRITY_ERRORS, match="append-only"):
                connection.execute("UPDATE audit_events SET justification = 'changed' WHERE action = 'candidate.erased'")

        # A replay of an erased message and a new message to its old alias are acknowledged and discarded.
        fixture.add("old-reply-event", INBOUND, receipt)
        fixture.add("old-delivery-event", OUTBOUND, delivery)
        fixture.objects["inbound/late-reply"] = mime.as_bytes()
        late = {**receipt, "mail": {"messageId": "late-reply"}, "receipt": {
            **receipt["receipt"], "action": {"type": "S3", "bucketName": BUCKET, "objectKey": "late-reply"},
        }}
        fixture.add("new-late-reply", INBOUND, late)
        assert provider.poll(environment.db)
        assert not fixture.queue and not fixture.objects
        with environment.db.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM email_replies").fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM email_provider_events").fetchone()[0] == 0


def test_candidate_erasure_refuses_running_or_uncertain_send(environment):
    fixture = ErasureProvider()
    provider = integration(fixture)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, _, candidate, url = approved_candidate(environment, recruiter, manager)
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        runner = Worker(environment.db, {"candidate_email": lambda work: WorkResult(provider_reference=provider.send(work))})
        work = runner.claim()
        with pytest.raises(WorkflowError, match="Finish running work"):
            erase_candidate(environment.db, candidate["id"], "operator:fixture", provider=provider)
        assert runner.start_dispatch(work)
        runner.finish(work)
        with pytest.raises(WorkflowError, match="reconcile uncertain sends"):
            erase_candidate(environment.db, candidate["id"], "operator:fixture", provider=provider)
        assert recruiter.get(url).status_code == 200
