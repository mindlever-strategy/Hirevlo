import base64
from contextlib import closing
from datetime import datetime, timezone
from email import policy
from email.parser import BytesParser
import json
import logging
import os
import re
import threading
from urllib.parse import urlparse
from urllib.request import urlopen

from .candidate_email import record_reply
from .database import WorkflowError
from .email_provider import DOMAIN, EmailRateLimited, EmailRejected, ProviderResponseError, event_time, mailbox, provider_id
from .email_records import outbound_event, record_acceptance
from .privacy import erased_reply, reply_tokens
from .workflow import change_task_status


LOGGER = logging.getLogger(__name__)
INBOUND_LIMIT = 40 * 1024 * 1024
OUTBOUND_EVENTS = {
    "Send": ("email.sent", "mail"),
    "Delivery": ("email.delivered", "delivery"),
    "Bounce": ("email.bounced", "bounce"),
    "Complaint": ("email.complained", "complaint"),
    "Reject": ("email.failed", "reject"),
    "Rendering Failure": ("email.failed", "failure"),
    "DeliveryDelay": ("email.delivery_delayed", "deliveryDelay"),
}
CONFIRMED_ACCEPTANCE_EVENTS = {"email.sent", "email.delivered", "email.bounced", "email.complained"}
# SES receipt scanning (ScanEnabled) reports these verdicts. GRAY and PROCESSING_FAILED are kept for a person to judge.
REJECTED_VERDICTS = {"spamVerdict": "FAIL", "virusVerdict": "FAIL"}
SNS_CERT_HOST = re.compile(r"sns\.([a-z0-9-]+)\.amazonaws\.com(?:\.cn)?")
SNS_CERT_PATH = re.compile(r"/SimpleNotificationService-[A-Za-z0-9]+\.pem")
SNS_SIGNED_FIELDS = ("Message", "MessageId", "Subject", "Timestamp", "TopicArn", "Type")


class SnsVerifier:
    """Verify Amazon SNS message signatures, so only SNS itself can put trusted events in the queue.

    The queue policy already limits senders to the two topics; this also rejects messages placed on the queue
    directly by any other principal in the AWS account.
    """

    def __init__(self, *, fetch=None):
        self.fetch = fetch or self._download
        self._certificates = {}
        self._lock = threading.Lock()

    @staticmethod
    def _download(url):
        with urlopen(url, timeout=5) as response:
            pem = response.read(64 * 1024 + 1)
        if len(pem) > 64 * 1024:
            raise ValueError("SNS signing certificate is too large")
        return pem

    def _certificate(self, url, topic):
        parsed = urlparse(url if isinstance(url, str) else "")
        host = SNS_CERT_HOST.fullmatch(parsed.hostname or "")
        topic_region = topic.split(":")[3] if topic.count(":") >= 5 else None
        if (parsed.scheme != "https" or not host or parsed.port not in {None, 443} or parsed.username
                or parsed.password or parsed.query or not SNS_CERT_PATH.fullmatch(parsed.path)
                or host[1] != topic_region):
            raise ValueError("SNS signing certificate URL is not an Amazon SNS endpoint for this topic's region")
        with self._lock:
            certificate = self._certificates.get(url)
        if certificate is None:
            from cryptography import x509
            certificate = x509.load_pem_x509_certificate(self.fetch(url))
            with self._lock:
                self._certificates[url] = certificate
        now = datetime.now(timezone.utc)
        if not certificate.not_valid_before_utc <= now <= certificate.not_valid_after_utc:
            raise ValueError("SNS signing certificate is outside its validity period")
        return certificate

    def __call__(self, envelope):
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import padding

        algorithm = {"1": hashes.SHA1, "2": hashes.SHA256}.get(envelope.get("SignatureVersion"))
        if algorithm is None:
            raise ValueError("Unsupported SNS signature version")
        if any(not isinstance(envelope.get(field), str) for field in SNS_SIGNED_FIELDS if field != "Subject"):
            raise ValueError("SNS notification is missing a signed field")
        canonical = "".join(f"{field}\n{envelope[field]}\n" for field in SNS_SIGNED_FIELDS
                            if field != "Subject" or isinstance(envelope.get("Subject"), str))
        try:
            signature = base64.b64decode(envelope.get("Signature", ""), validate=True)
            certificate = self._certificate(envelope.get("SigningCertURL"), envelope["TopicArn"])
            certificate.public_key().verify(signature, canonical.encode("utf-8"), padding.PKCS1v15(), algorithm())
        except (InvalidSignature, TypeError, ValueError) as error:
            raise ValueError("SNS signature verification failed") from error


class SESEmail:
    def __init__(self, client, sender, reply_domain, configuration_set, *,
                 sqs=None, s3=None, queue_url="", outbound_topic="", inbound_topic="", inbound_bucket="",
                 prefix="inbound/", allowed_recipients=(), sns_verifier=None):
        if not mailbox(sender) or not DOMAIN.fullmatch(reply_domain) or not configuration_set:
            raise ValueError("Configure the SES sender, receiving domain and configuration set.")
        polling_settings = (queue_url, outbound_topic, inbound_topic, inbound_bucket)
        if any(polling_settings) and not all(polling_settings):
            raise ValueError("Configure all SES queue, SNS topic and inbound S3 bucket settings together.")
        if all(polling_settings) and (sqs is None or s3 is None):
            raise ValueError("SES receipt polling requires SQS and S3 clients.")
        self.client = client
        self.sender = sender
        self.reply_domain = reply_domain.lower()
        self.configuration_set = configuration_set
        self.sqs = sqs
        self.s3 = s3
        self.queue_url = queue_url
        self.outbound_topic = outbound_topic
        self.inbound_topic = inbound_topic
        self.inbound_bucket = inbound_bucket
        self.prefix = prefix
        self.allowed_recipients = frozenset(mailbox(item) for item in allowed_recipients)
        if "" in self.allowed_recipients:
            raise ValueError("Invalid controlled recipient address.")
        self.polling_enabled = bool(queue_url)
        self.verify_sns = sns_verifier or SnsVerifier()

    def send(self, work):
        message = work.payload
        if self.allowed_recipients and mailbox(message["recipient"]) not in self.allowed_recipients:
            raise EmailRejected("This recipient is outside the configured staging inbox allowlist.")
        tag = provider_id(work.operation_id.rsplit(":", 1)[-1])
        request = {
            "FromEmailAddress": self.sender,
            "Destination": {"ToAddresses": [message["recipient"]]},
            "Content": {"Simple": {
                "Subject": {"Data": message["subject"], "Charset": "UTF-8"},
                "Body": {"Text": {"Data": message["body"], "Charset": "UTF-8"}},
            }},
            "ReplyToAddresses": [f"candidate+{message['thread_token']}@{self.reply_domain}"],
            "ConfigurationSetName": self.configuration_set,
            "EmailTags": [{"Name": "interview_send", "Value": tag}],
        }
        try:
            response = self.client.send_email(**request)
        except Exception as error:
            from botocore.exceptions import ClientError

            if isinstance(error, ClientError):
                code = error.response.get("Error", {}).get("Code")
                status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
                if code == "TooManyRequestsException" or status == 429:
                    raise EmailRateLimited("Amazon SES rate limited the send request.") from error
                if code in {"MessageRejected", "MailFromDomainNotVerifiedException", "BadRequestException",
                            "AccountSuspendedException", "SendingPausedException", "NotFoundException",
                            "AccessDeniedException", "ForbiddenException"}:
                    raise EmailRejected("Amazon SES rejected this send request.") from error
            raise ProviderResponseError("Amazon SES did not confirm the send outcome.") from error
        try:
            return provider_id(response.get("MessageId"))
        except (AttributeError, WorkflowError) as error:
            raise ProviderResponseError("Amazon SES returned no usable message reference.") from error

    def poll(self, database):
        """Acknowledge each SQS receipt only after its event or reply is persisted."""
        try:
            response = self.sqs.receive_message(QueueUrl=self.queue_url, MaxNumberOfMessages=5, WaitTimeSeconds=5)
        except Exception:
            LOGGER.warning("SES event queue unavailable")
            return False
        messages = response.get("Messages", [])
        for item in messages:
            try:
                self._process(database, item["Body"])
                self.sqs.delete_message(QueueUrl=self.queue_url, ReceiptHandle=item["ReceiptHandle"])
            except Exception:
                # The controlled DLQ will retain poison/repeatedly failing messages for review.
                LOGGER.warning("SES event could not be persisted; queue receipt retained")
        return bool(messages)

    def _process(self, database, body):
        envelope = json.loads(body)
        if envelope.get("Type") != "Notification":
            raise ValueError("Unexpected SNS envelope")
        topic = envelope.get("TopicArn")
        if topic not in {self.outbound_topic, self.inbound_topic}:
            raise ValueError("SNS topic is not authorized for this queue consumer")
        self.verify_sns(envelope)
        event_id = provider_id(envelope.get("MessageId"))
        event = json.loads(envelope["Message"])
        if topic == self.outbound_topic:
            self._outbound(database, event_id, envelope, event)
        elif topic == self.inbound_topic:
            self._inbound(database, event)
        else:
            raise ValueError("SNS topic is not authorized for this queue consumer")

    def _outbound(self, database, event_id, envelope, event):
        kind = event.get("eventType")
        if kind not in OUTBOUND_EVENTS:
            return
        event_type, section = OUTBOUND_EVENTS[kind]
        mail = event["mail"]
        reference = provider_id(mail.get("messageId"))
        details = event.get(section) or {}
        occurred = event_time(details.get("timestamp") or envelope.get("Timestamp"))
        with database.connect(write=True) as connection:
            outbound_event(connection, event_id, reference, event_type, occurred)
            # A trusted SES event may confirm a timed-out send when the operation tag and recipient match.
            tags = mail.get("tags")
            tag = tags.get("interview_send") if isinstance(tags, dict) else None
            if event_type not in CONFIRMED_ACCEPTANCE_EVENTS or not isinstance(tag, list) or len(tag) != 1:
                return
            identifier = provider_id(tag[0])
            destination = mail.get("destination")
            if not isinstance(destination, list) or len(destination) != 1:
                return
            task = connection.execute(
                """SELECT t.*, v.recipient FROM email_sends s JOIN email_versions v ON v.id = s.version_id
                   JOIN tasks t ON t.id = s.task_id WHERE s.id = ? AND t.status = 'reconcile'
                   AND s.provider_reference IS NULL AND t.dispatch_started_at IS NOT NULL""",
                (identifier,),
            ).fetchone()
            if (task and mailbox(destination[0]) == mailbox(task["recipient"])
                    and mailbox(mail.get("source")) == mailbox(self.sender)):
                record_acceptance(connection, task, reference)
                change_task_status(connection, task, "succeeded", "SES event confirmed provider acceptance",
                                   actor="system:email-provider", result={"provider_reference": reference})

    def _inbound(self, database, event):
        if event.get("notificationType") != "Received":
            raise ValueError("Unexpected receipt notification")
        mail = event["mail"]
        receipt = event["receipt"]
        action = receipt["action"]
        reference = provider_id(mail.get("messageId"))
        # The configured bucket and prefix delimit the only objects this consumer may load.
        if action.get("type") != "S3" or action.get("bucketName") != self.inbound_bucket:
            raise ValueError("Unexpected inbound object")
        key = action.get("objectKey")
        expected_key = self.prefix + reference
        if key not in {reference, expected_key}:
            raise ValueError("Unexpected inbound object key")
        key = expected_key
        rejected = [name for name, status in REJECTED_VERDICTS.items()
                    if (receipt.get(name) or {}).get("status") == status]
        if rejected:
            # Never store or show a reply SES identified as spam or malware; remove the raw copy as well.
            LOGGER.warning("Discarded an inbound reply that failed SES scanning (%s)", ", ".join(rejected))
            self.delete_inbound(reference)
            return
        tokens = reply_tokens([address for item in receipt["recipients"] if (address := mailbox(item))], self.reply_domain)
        with database.connect() as connection:
            erased = erased_reply(connection, reference, tokens)
            if connection.execute("SELECT 1 FROM email_replies WHERE provider_id = ?", (reference,)).fetchone():
                return
        if erased:
            self.delete_inbound(reference)
            return
        body = self.s3.get_object(Bucket=self.inbound_bucket, Key=key)["Body"]
        with closing(body):
            raw = body.read(INBOUND_LIMIT + 1)
        if len(raw) > INBOUND_LIMIT:
            raise ValueError("Inbound email exceeds the S3 reader limit")
        parsed = BytesParser(policy=policy.default).parsebytes(raw)
        part = parsed.get_body(preferencelist=("plain", "html"))
        content = part.get_content() if part is not None else ""
        text = content if part is not None and part.get_content_type() == "text/plain" else ""
        html = content if part is not None and part.get_content_type() == "text/html" else ""
        details = {
            "from": str(parsed.get("From", "")), "to": receipt["recipients"],
            "subject": str(parsed.get("Subject", "")), "text": text, "html": html,
        }
        record_reply(database, reference, event_time(receipt["timestamp"]), details, self.reply_domain)
        # Erasure can complete between the initial read and reply persistence.
        with database.connect() as connection:
            erased = erased_reply(connection, reference, tokens)
        if erased:
            self.delete_inbound(reference)

    def delete_inbound(self, reference):
        if not self.polling_enabled:
            raise WorkflowError(409, "Configure the SES inbound bucket before deleting stored replies.")
        self.s3.delete_object(Bucket=self.inbound_bucket, Key=self.prefix + provider_id(reference))


def configured_ses_provider():
    import boto3
    from botocore.config import Config

    region = os.environ.get("INTERVIEW_SES_REGION", "us-east-1").strip()
    queue = os.environ.get("INTERVIEW_SES_QUEUE_URL", "").strip()
    # SES does not provide a client idempotency token for SendEmail. A network error must reach
    # the application worker instead of triggering an invisible SDK retry.
    client = boto3.client("sesv2", region_name=region, config=Config(
        connect_timeout=5, read_timeout=15, retries={"total_max_attempts": 1},
    ))
    return SESEmail(
        client, os.environ.get("INTERVIEW_EMAIL_FROM", "").strip(),
        os.environ.get("INTERVIEW_EMAIL_REPLY_DOMAIN", "").strip(),
        os.environ.get("INTERVIEW_SES_CONFIGURATION_SET", "").strip(),
        sqs=boto3.client("sqs", region_name=region) if queue else None,
        s3=boto3.client("s3", region_name=region) if queue else None,
        queue_url=queue, outbound_topic=os.environ.get("INTERVIEW_SES_OUTBOUND_TOPIC", "").strip(),
        inbound_topic=os.environ.get("INTERVIEW_SES_INBOUND_TOPIC", "").strip(),
        inbound_bucket=os.environ.get("INTERVIEW_SES_INBOUND_BUCKET", "").strip(),
        prefix=os.environ.get("INTERVIEW_SES_INBOUND_PREFIX", "inbound/"),
        allowed_recipients=[item.strip() for item in
                            os.environ.get("INTERVIEW_SES_ALLOWED_RECIPIENTS", "").split(",") if item.strip()],
    )
