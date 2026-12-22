import base64
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from io import BytesIO
import json
import time

from botocore.exceptions import ClientError
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import NameOID
import pytest

from interview_mvp.email_provider import EmailRejected
from interview_mvp.ses_email import SNS_SIGNED_FIELDS, SESEmail, SnsVerifier
from interview_mvp.worker import Work, Worker, WorkResult
from test_m1 import REQUEST, REASON, environment
from test_m5 import approval, approved_candidate, make_draft, message


OUTBOUND = "arn:aws:sns:us-east-1:123456789012:outbound"
INBOUND = "arn:aws:sns:us-east-1:123456789012:inbound"
BUCKET = "controlled-inbound-fixture"
CERT_URL = "https://sns.us-east-1.amazonaws.com/SimpleNotificationService-fixture.pem"


def _signing_identity():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "sns.amazonaws.com")])
    now = datetime.now(timezone.utc)
    certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
                   .serial_number(x509.random_serial_number()).not_valid_before(now - timedelta(days=1))
                   .not_valid_after(now + timedelta(days=30)).sign(key, hashes.SHA256()))
    return key, certificate.public_bytes(serialization.Encoding.PEM)


SIGNING_KEY, SIGNING_CERT = _signing_identity()


def sign(envelope, *, key=SIGNING_KEY, version="2"):
    """Sign like Amazon SNS: RSA PKCS#1 v1.5 over the canonical notification fields."""
    envelope = dict(envelope, SignatureVersion=version, SigningCertURL=envelope.get("SigningCertURL", CERT_URL))
    canonical = "".join(f"{field}\n{envelope[field]}\n" for field in SNS_SIGNED_FIELDS if field in envelope)
    algorithm = hashes.SHA256() if version == "2" else hashes.SHA1()
    envelope["Signature"] = base64.b64encode(key.sign(canonical.encode(), padding.PKCS1v15(), algorithm)).decode()
    return envelope


def fixture_verifier():
    return SnsVerifier(fetch=lambda url: SIGNING_CERT)


class ProviderFixture:
    def __init__(self):
        self.requests = []
        self.mode = None
        self.queue = []
        self.acknowledged = []
        self.objects = {}
        self.deleted_objects = []

    def send_email(self, **request):
        self.requests.append(request)
        if self.mode == "throttle":
            self.mode = None
            raise ClientError({"Error": {"Code": "TooManyRequestsException"}}, "SendEmail")
        if self.mode == "timeout":
            self.mode = None
            raise TimeoutError()
        return {"MessageId": "ses-controlled-reference"}

    def receive_message(self, **_):
        return {"Messages": list(self.queue)}

    def delete_message(self, **kwargs):
        receipt = kwargs["ReceiptHandle"]
        self.acknowledged.append(receipt)
        self.queue = [row for row in self.queue if row["ReceiptHandle"] != receipt]

    def get_object(self, *, Bucket, Key):
        assert Bucket == BUCKET
        return {"Body": BytesIO(self.objects[Key])}

    def delete_object(self, *, Bucket, Key):
        assert Bucket == BUCKET
        self.deleted_objects.append(Key)
        self.objects.pop(Key, None)

    def add(self, event_id, topic, payload, *, tamper=None, **signing):
        envelope = sign({"Type": "Notification", "TopicArn": topic, "MessageId": event_id,
                         "Timestamp": "2026-01-01T00:00:00Z", "Message": json.dumps(payload)}, **signing)
        if tamper:
            envelope = tamper(envelope)
        self.queue.append({"ReceiptHandle": event_id, "Body": json.dumps(envelope)})


def integration(fixture):
    return SESEmail(fixture, "Recruiting <team@example.test>", "replies.example.test", "stage-config",
                    sqs=fixture, s3=fixture, queue_url="https://sqs.example.test/queue",
                    outbound_topic=OUTBOUND, inbound_topic=INBOUND, inbound_bucket=BUCKET,
                    sns_verifier=fixture_verifier())


def test_ses_staging_allowlist_blocks_noncontrolled_recipient():
    fixture = ProviderFixture()
    provider = SESEmail(fixture, "team@example.test", "replies.example.test", "stage-config",
                        allowed_recipients=["controlled@example.test"])
    work = Work("task", "outreach:fixture", "lease", "candidate_email", {
        "recipient": "other@example.test", "subject": "Fixture", "body": "Synthetic notice", "thread_token": "token",
    }, "opening", "application")
    with pytest.raises(EmailRejected, match="allowlist"):
        provider.send(work)
    assert fixture.requests == []


def test_ses_send_mime_reply_and_authenticated_queue_events(environment):
    fixture = ProviderFixture()
    provider = integration(fixture)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, _, candidate, url = approved_candidate(environment, recruiter, manager)
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        runner = Worker(environment.db, {"candidate_email": lambda work: WorkResult(provider_reference=provider.send(work))})
        assert runner.run_once()
        assert len(fixture.requests) == 1
        sent = fixture.requests[0]
        assert sent["Destination"]["ToAddresses"] == [candidate["email"]]
        assert sent["Content"]["Simple"]["Body"]["Text"]["Data"] == draft["current"]["body"]
        assert sent["ConfigurationSetName"] == "stage-config"
        assert sent["ReplyToAddresses"][0].endswith("@replies.example.test")
        reference = message(recruiter, url, draft)["sends"][0]["provider_reference"]
        assert reference == "ses-controlled-reference"

        delivered = {"eventType": "Delivery", "mail": {"messageId": reference, "source": "team@example.test"},
                     "delivery": {"timestamp": "2026-01-01T02:00:00Z"}}
        sent_event = {"eventType": "Send", "mail": {"messageId": reference, "timestamp": "2026-01-01T01:00:00Z"}}
        fixture.add("delivery-event", OUTBOUND, delivered)
        fixture.add("late-send-event", OUTBOUND, sent_event)
        fixture.add("delivery-event", OUTBOUND, delivered)
        fixture.add("untrusted-event", "arn:aws:sns:us-east-1:123456789012:wrong", delivered)
        assert provider.poll(environment.db)
        assert fixture.acknowledged.count("delivery-event") >= 1
        assert "untrusted-event" not in fixture.acknowledged
        state = message(recruiter, url, draft)["sends"][0]
        assert state["delivery"] == "delivered"
        assert [event["event_type"] for event in state["events"]] == ["email.sent", "email.delivered"]

        mime = EmailMessage()
        mime["From"] = candidate["email"]
        mime["To"] = "not-the-envelope@example.test"
        mime["Subject"] = "Candidate response"
        mime.set_content("Thanks. I have a question.")
        fixture.objects["inbound/ses-reply"] = mime.as_bytes()
        receipt = {"notificationType": "Received", "mail": {"messageId": "ses-reply"},
                   "receipt": {"timestamp": "2026-01-01T03:00:00Z", "recipients": sent["ReplyToAddresses"],
                               "action": {"type": "S3", "bucketName": BUCKET, "objectKey": "ses-reply"}}}
        fixture.add("reply-event", INBOUND, receipt)
        assert provider.poll(environment.db)
        replies = recruiter.get(url + "/email").json()["replies"]
        assert len(replies) == 1
        assert replies[0]["thread_message_id"] == draft["id"]
        assert replies[0]["body"] == "Thanks. I have a question."


def test_ses_known_rate_limit_retry_and_confirmed_timeout_never_resend(environment):
    fixture = ProviderFixture()
    provider = integration(fixture)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, _, candidate, url = approved_candidate(environment, recruiter, manager)
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        now = time.time() + 1
        fixture.mode = "throttle"
        handler = {"candidate_email": lambda work: WorkResult(provider_reference=provider.send(work))}
        first = Worker(environment.db, handler, clock=lambda: now)
        assert first.run_once()
        assert message(recruiter, url, draft)["sends"][0]["task_status"] == "queued"
        assert not first.run_once()
        fixture.mode = "timeout"
        second = Worker(environment.db, handler, clock=lambda: now + 3)
        assert second.run_once()
        assert message(recruiter, url, draft)["sends"][0]["delivery"] == "unknown"
        assert not second.run_once()
        assert fixture.requests[0] == fixture.requests[1]
        tag = fixture.requests[-1]["EmailTags"][0]["Value"]

        fixture.add("confirmed-send", OUTBOUND, {
            "eventType": "Send", "mail": {"messageId": "confirmed-ses", "source": "team@example.test",
            "destination": [candidate["email"]], "tags": {"interview_send": [tag]},
            "timestamp": "2026-01-01T01:00:00Z"},
        })
        assert provider.poll(environment.db)
        send = message(recruiter, url, draft)["sends"][0]
        assert send["delivery"] == "accepted" and send["provider_reference"] == "confirmed-ses"
        assert not second.run_once()
        assert len(fixture.requests) == 2
