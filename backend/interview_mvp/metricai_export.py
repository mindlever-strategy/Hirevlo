"""Report model usage to MetricAI (metricai.live): counts, cost and time, never content.

    INTERVIEW_METRICAI=usage          (default: off)
    METRICAI_API_KEY=...              set by the owner on the machine; never committed, logged or shown

AI calls go straight to their provider. Each already leaves a `model_calls` row, and this loop sends the new rows
afterwards, so a slow or missing MetricAI can never delay or fail hiring work: rows wait and are sent later.

`usage_event` is the whole of what leaves the app. The event is the one MetricAI's own SDK posts to /v1/sdk/events; it is
sent with the standard library because the SDK package installs every AI provider's client, Django and gRPC with it.
"""

import hashlib
import json
import logging
import os
import re
import time
import urllib.error
import urllib.request

from .database import timestamp

logger = logging.getLogger(__name__)
DEFAULT_URL = "https://api.metricai.live"
PATH = "/v1/sdk/events"
BATCH = 20
TIMEOUT_SECONDS = 5
FIRST_WAIT_SECONDS, LONGEST_WAIT_SECONDS = 60, 3600
SKIPPED, REJECTED = "skipped", "rejected"
# The stage a call was recorded under -> the agent's name on the MetricAI dashboard. Anything else is reported as "other".
AGENTS = {
    "job_draft": "job-setup", "job_setup": "job-setup", "parse_resume": "resume-reader", "screen_candidate": "screening", "agent_run": "screening-agent",
    "assessment_evaluation": "answer-evaluation", "clarification_evaluation": "answer-evaluation", "resume_check": "resume-check", "reply": "communication",
    "assessment_design": "assessment-design", "answer_review": "answer-review", "decision_brief": "decision-brief",
}


def reporting_enabled(environ=os.environ):
    setting = (environ.get("INTERVIEW_METRICAI") or "off").strip().lower()
    if setting not in {"off", "usage"}:
        logger.warning("INTERVIEW_METRICAI must be off or usage; reporting stays off")
    return setting == "usage"


def usage_event(row):
    """Every field that leaves the app. The row's operation id names a candidate, so it is never read here."""
    # A Bedrock id can be an ARN that holds the AWS account number; its last part is the model or profile name.
    model = re.sub(r"[^A-Za-z0-9._:-]", "", str(row["model_id"]).rsplit("/", 1)[-1])
    event = {
        "event_type": "turn", "provider": "bedrock", "model": "unknown" if model.startswith("arn:") else model[:120],
        "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"], "cost_usd": row["estimated_usd"],
        "latency_ms": row["latency_ms"], "success": row["outcome"] == "completed",
        "agent_id": AGENTS.get(row["stage"], "other"),
        "session_id": hashlib.sha256(b"opening:" + row["opening_id"].encode()).hexdigest()[:24],
        "idempotency_key": row["id"], "request_timestamp": row["recorded_at"],
    }
    return {name: value for name, value in event.items() if value is not None}


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the API key to another address."""
    def redirect_request(self, *_args, **_kwargs):
        return None


def post_event(url, key, event):
    """Send one event and return the HTTP status, or None if no answer came."""
    request = urllib.request.Request(url, data=json.dumps(event).encode(), method="POST", headers={
        "Content-Type": "application/json", "X-MetricAI-API-Key": key, "Idempotency-Key": event["idempotency_key"],
        "User-Agent": "usage-reporter/1"})
    try:
        with urllib.request.build_opener(_NoRedirects).open(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code
    except (OSError, ValueError):
        return None


class UsageReporter:
    """A worker loop: `run_once()` sends a few waiting rows and returns whether more may be waiting."""

    def __init__(self, database, key, *, url=None, send=post_event, clock=time.monotonic):
        base = (url or DEFAULT_URL).rstrip("/")
        if not base.startswith("https://") and not re.match(r"http://(127\.0\.0\.1|localhost)(:\d+)?$", base):
            raise ValueError("INTERVIEW_METRICAI_URL must be an https:// address")
        self.database, self.key, self.url = database, key, base + PATH
        self.send, self.clock = send, clock
        self._resume_at, self._wait = 0, FIRST_WAIT_SECONDS

    def run_once(self) -> bool:
        if self.clock() < self._resume_at:
            return False
        with self.database.connect() as connection:
            rows = connection.execute(
                """SELECT id, opening_id, stage, model_id, outcome, latency_ms, input_tokens, output_tokens, estimated_usd, recorded_at
                   FROM model_calls WHERE exported_at IS NULL ORDER BY recorded_at, id LIMIT ?""", (BATCH,)).fetchall()
        for row in rows:
            status = self.send(self.url, self.key, usage_event(row))
            if status is not None and 200 <= status < 300:
                self._mark(row["id"], timestamp())
                self._wait = FIRST_WAIT_SECONDS
            elif status in {400, 409, 413, 422}:
                # This row will never be accepted (409: already recorded); do not let it hold up the rest.
                logger.warning("MetricAI did not take a usage row (HTTP %s)", status)
                self._mark(row["id"], REJECTED)
            else:
                logger.warning("MetricAI is not taking usage rows (%s); trying again in %s minutes",
                               f"HTTP {status}" if status else "no answer", self._wait // 60)
                self._resume_at = self.clock() + self._wait
                self._wait = min(self._wait * 2, LONGEST_WAIT_SECONDS)
                return False
        return len(rows) == BATCH

    def _mark(self, row_id, value):
        with self.database.connect(write=True) as connection:
            connection.execute("UPDATE model_calls SET exported_at = ? WHERE id = ?", (value, row_id))


def configured_reporter(database, environ=os.environ):
    """The reporter for this machine's settings, or None when reporting is off or has no key."""
    if not reporting_enabled(environ):
        return None
    key = (environ.get("METRICAI_API_KEY") or "").strip()
    if not key:
        logger.warning("INTERVIEW_METRICAI=usage needs METRICAI_API_KEY; usage is kept here and not sent")
        return None
    return UsageReporter(database, key, url=environ.get("INTERVIEW_METRICAI_URL") or None)
