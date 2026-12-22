"""Usage reporting sends counts, cost and time to MetricAI, never anything about a candidate, and never gets in the way."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading

import pytest

from interview_mvp.metricai_export import FIRST_WAIT_SECONDS, UsageReporter, configured_reporter, post_event
from interview_mvp.model_telemetry import record_model_call
from test_m1 import active_opening, environment  # noqa: F401

ALLOWED = {"event_type", "provider", "model", "input_tokens", "output_tokens", "cost_usd", "latency_ms", "success", "agent_id",
           "session_id", "idempotency_key", "request_timestamp"}
SECRET = "test-key-never-logged"
CANDIDATE = "candidate-7f3a-private"
ARN = "arn:aws:bedrock:us-east-1:123456789012:inference-profile/us.amazon.nova-2-lite-v1:0"


@pytest.fixture
def usage(environment, monkeypatch):  # noqa: F811
    monkeypatch.setenv("INTERVIEW_METRICAI", "usage")
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening = active_opening(environment, recruiter, manager, "Engineer")[0]
    environment.opening_id = opening["id"]
    return environment


def call(environment, stage="screen_candidate", model=ARN, outcome="completed"):  # noqa: F811
    record_model_call(environment.db, environment.opening_id, f"screen:{CANDIDATE}:1", stage, model, outcome, 420, 1200, 300)


def exported(environment):  # noqa: F811
    with environment.db.connect() as connection:
        return [row["exported_at"] for row in connection.execute("SELECT exported_at FROM model_calls ORDER BY recorded_at, id").fetchall()]


class Recorder:
    def __init__(self, *statuses):
        self.statuses, self.events = list(statuses), []

    def __call__(self, url, key, event):
        self.events.append((url, key, event))
        return self.statuses.pop(0) if self.statuses else 202


def test_only_the_allowed_fields_leave_even_when_the_row_names_a_candidate(usage):
    call(usage)
    call(usage, stage="something new", outcome="failed")
    send = Recorder()
    UsageReporter(usage.db, SECRET, send=send).run_once()
    assert len(send.events) == 2
    for url, key, event in send.events:
        assert url == "https://api.metricai.live/v1/sdk/events" and key == SECRET and set(event) <= ALLOWED
        text = json.dumps(event)
        for private in (CANDIDATE, usage.opening_id, "123456789012", "arn:", "Engineer", "@"):
            assert private not in text
    by_agent = {event["agent_id"]: event for _, _, event in send.events}
    assert by_agent["screening"]["model"] == "us.amazon.nova-2-lite-v1:0" and by_agent["screening"]["success"] is True
    assert by_agent["screening"]["input_tokens"] == 1200 and by_agent["other"]["success"] is False
    assert all(exported(usage))
    UsageReporter(usage.db, SECRET, send=send).run_once()
    assert len(send.events) == 2


def test_an_outage_keeps_the_rows_and_a_retry_reuses_the_key(usage):
    call(usage)
    now = [1000.0]
    send = Recorder(None, 503, 202)
    reporter = UsageReporter(usage.db, SECRET, send=send, clock=lambda: now[0])
    assert reporter.run_once() is False and exported(usage) == [None]
    reporter.run_once()
    assert len(send.events) == 1                       # it waits instead of hammering
    now[0] += FIRST_WAIT_SECONDS
    reporter.run_once()
    now[0] += FIRST_WAIT_SECONDS
    reporter.run_once()
    assert len(send.events) == 2                       # the wait doubled
    now[0] += FIRST_WAIT_SECONDS
    reporter.run_once()
    assert len({event["idempotency_key"] for _, _, event in send.events}) == 1 and exported(usage) != [None]


def test_a_bad_key_stops_quietly_and_a_refused_row_does_not_block_the_rest(usage, caplog):
    call(usage)
    call(usage)
    UsageReporter(usage.db, SECRET, send=Recorder(401)).run_once()
    assert exported(usage) == [None, None]
    UsageReporter(usage.db, SECRET, send=Recorder(422, 202)).run_once()
    assert exported(usage)[0] == "rejected" and exported(usage)[1] not in (None, "rejected")
    assert SECRET not in caplog.text and CANDIDATE not in caplog.text


def test_usage_from_before_it_was_switched_on_is_never_sent(usage, monkeypatch):
    monkeypatch.delenv("INTERVIEW_METRICAI")
    call(usage)
    monkeypatch.setenv("INTERVIEW_METRICAI", "usage")
    send = Recorder()
    UsageReporter(usage.db, SECRET, send=send).run_once()
    assert send.events == [] and exported(usage) == ["skipped"]


def test_it_is_off_without_the_switch_or_the_key_and_refuses_plain_http(usage, caplog):
    assert configured_reporter(usage.db, {}) is None
    assert configured_reporter(usage.db, {"METRICAI_API_KEY": SECRET}) is None
    assert configured_reporter(usage.db, {"INTERVIEW_METRICAI": "everything", "METRICAI_API_KEY": SECRET}) is None
    assert configured_reporter(usage.db, {"INTERVIEW_METRICAI": "usage"}) is None
    assert configured_reporter(usage.db, {"INTERVIEW_METRICAI": "usage", "METRICAI_API_KEY": SECRET}) is not None
    with pytest.raises(ValueError):
        UsageReporter(usage.db, SECRET, url="http://metricai.example")
    assert SECRET not in caplog.text


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        self.server.seen.append((self.path, dict(self.headers), json.loads(body)))
        if self.path == "/moved":
            self.send_response(307)
            self.send_header("Location", "/v1/sdk/events")
        else:
            self.send_response(202)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *_):
        pass


def test_the_real_sender_posts_json_and_never_follows_a_redirect_with_the_key():
    server = HTTPServer(("127.0.0.1", 0), Handler)
    server.seen = []
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        event = {"event_type": "turn", "idempotency_key": "abc"}
        assert post_event(base + "/v1/sdk/events", SECRET, event) == 202
        path, headers, body = server.seen[0]
        headers = {name.lower(): value for name, value in headers.items()}
        assert body == event and headers["x-metricai-api-key"] == SECRET and headers["idempotency-key"] == "abc"
        assert post_event(base + "/moved", SECRET, event) == 307 and len(server.seen) == 2
    finally:
        server.shutdown()
        server.server_close()
    assert post_event(base + "/v1/sdk/events", SECRET, event) is None
