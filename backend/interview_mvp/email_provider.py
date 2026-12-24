import base64
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import parseaddr
from pathlib import Path
import secrets
import hashlib
import hmac
from html.parser import HTMLParser
import json
import os
import re
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen

from .database import WorkflowError
from .resume_profile import EMAIL


MAX_WEBHOOK_BYTES = 128 * 1024
RESEND_API = "https://api.resend.com"
PROVIDER_ID = re.compile(r"[A-Za-z0-9_-]{1,150}")
DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", re.I)


class EmailRateLimited(Exception):
    """The provider reported a rate limit before accepting the message."""


class EmailRejected(Exception):
    """The provider explicitly rejected the message."""


class ProviderResponseError(Exception):
    """No usable provider response was available."""


def mailbox(value):
    if not isinstance(value, str) or "\r" in value or "\n" in value:
        return ""
    _, address = parseaddr(value)
    return address.lower() if EMAIL.fullmatch(address) else ""


def provider_id(value):
    if isinstance(value, str) and PROVIDER_ID.fullmatch(value):
        return value
    raise WorkflowError(400, "Invalid email provider reference.")


def event_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("Missing event timezone")
        return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds")
    except (AttributeError, ValueError, TypeError) as error:
        raise WorkflowError(400, "Invalid email event timestamp.") from error


class PlainText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.ignored = 0

    def handle_starttag(self, tag, _attrs):
        if tag in {"script", "style"}:
            self.ignored += 1
        elif not self.ignored and tag in {"p", "div", "br", "li", "blockquote"}:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.ignored:
            self.ignored -= 1

    def handle_data(self, data):
        if not self.ignored:
            self.parts.append(data)


def reply_text(details):
    text = details.get("text")
    if isinstance(text, str) and text.strip():
        return text.strip()[:20_000]
    html = details.get("html")
    if isinstance(html, str):
        parser = PlainText()
        parser.feed(html[:500_000])
        parser.close()
        return "".join(parser.parts).strip()[:20_000]
    return ""


class ResendEmail:
    def __init__(self, api_key, sender, reply_domain, *, transport=urlopen):
        if not mailbox(sender) or not DOMAIN.fullmatch(reply_domain):
            raise ValueError("Configure a valid INTERVIEW_EMAIL_FROM and INTERVIEW_EMAIL_REPLY_DOMAIN.")
        self.api_key = api_key
        self.sender = sender
        self.reply_domain = reply_domain.lower()
        self.transport = transport

    def _request(self, path, *, payload=None, operation_id=None):
        headers = {"Authorization": f"Bearer {self.api_key}", "Accept": "application/json",
                   "User-Agent": "hirevlo/1"}         # Resend refuses requests that do not name their program
        if operation_id:
            headers["Idempotency-Key"] = operation_id
        if payload is not None:
            headers["Content-Type"] = "application/json"
        request = Request(RESEND_API + path, headers=headers,
                          data=json.dumps(payload).encode() if payload is not None else None,
                          method="POST" if payload is not None else "GET")
        with self.transport(request, timeout=15) as response:
            raw = response.read(1_100_001)
            if len(raw) > 1_100_000:
                raise ProviderResponseError("Email provider payload was too large.")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ProviderResponseError("Unexpected email provider payload.")
            return result

    def send(self, work):
        message = work.payload
        reply_to = f"candidate+{message['thread_token']}@{self.reply_domain}"
        try:
            result = self._request("/emails", operation_id=work.operation_id, payload={
                "from": self.sender, "to": [message["recipient"]], "subject": message["subject"],
                "text": message["body"], "reply_to": reply_to,
            })
        except HTTPError as error:
            if error.code == 429:
                raise EmailRateLimited("The email provider rate limited this request.") from error
            if error.code in {400, 401, 403, 404, 413, 422}:
                raise EmailRejected(f"The email provider rejected this request (HTTP {error.code}).") from error
            raise ProviderResponseError("The email provider may have accepted the request.") from error
        try:
            return provider_id(result.get("id"))
        except WorkflowError as error:
            raise ProviderResponseError("The email provider returned no usable confirmation.") from error

    def receive(self, reference):
        return self._request("/emails/receiving/" + quote(provider_id(reference), safe=""))


class LocalOutbox:
    """Write each email as an .eml file instead of sending it. Nothing leaves this machine."""

    local = True
    polling_enabled = False

    def __init__(self, directory):
        self.directory = Path(directory)

    def send(self, work):
        message = work.payload
        email = EmailMessage()
        email["From"] = "recruiting@localhost"
        email["To"] = message["recipient"]
        email["Subject"] = message["subject"]
        email.set_content(message["body"])
        reference = "outbox-" + secrets.token_hex(12)
        self.directory.mkdir(parents=True, exist_ok=True)
        (self.directory / f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S-%f}-{reference}.eml").write_bytes(bytes(email))
        return reference


def configured_email_provider(outbox=None):
    selected = os.environ.get("INTERVIEW_EMAIL_PROVIDER", "").strip().lower()
    if selected == "ses":
        from .ses_email import configured_ses_provider
        return configured_ses_provider()
    if selected == "local_outbox":
        return LocalOutbox(os.environ.get("INTERVIEW_OUTBOX_DIR", "").strip() or outbox or "outbox")
    if selected and selected not in {"resend", "disabled"}:
        raise ValueError("Select ses, resend, local_outbox, or disabled as the email provider.")
    if selected == "disabled":
        return None
    key = os.environ.get("INTERVIEW_EMAIL_RESEND_KEY", "").strip()
    if not key:
        return None
    return ResendEmail(
        key, os.environ.get("INTERVIEW_EMAIL_FROM", "").strip(),
        os.environ.get("INTERVIEW_EMAIL_REPLY_DOMAIN", "").strip(),
    )


def verify_webhook(secret, headers, payload, *, now=None):
    if not secret or not secret.startswith("whsec_"):
        raise WorkflowError(503, "The email webhook signing secret is not configured.")
    identifier = headers.get("svix-id", "")
    sent = headers.get("svix-timestamp", "")
    try:
        provider_id(identifier)
        if not re.fullmatch(r"\d{1,12}", sent) or abs((time.time() if now is None else now) - int(sent)) > 300:
            raise ValueError("Timestamp outside webhook window")
        key = base64.b64decode(secret.removeprefix("whsec_"), validate=True)
        if not key:
            raise ValueError("Empty webhook key")
        signed = identifier.encode() + b"." + sent.encode() + b"." + payload
        expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
        signature = headers.get("svix-signature", "")
        valid = signature.isascii() and any(
            hmac.compare_digest(part[3:], expected) for part in signature.split() if part.startswith("v1,")
        )
        if not valid:
            raise ValueError("Invalid signature")
    except (ValueError, WorkflowError) as error:
        raise WorkflowError(401, "Invalid email webhook signature.") from error
    return identifier
