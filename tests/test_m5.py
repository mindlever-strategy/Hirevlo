import base64
from datetime import datetime, timezone
import hashlib
import hmac
from io import BytesIO
import json
import time
from urllib.error import HTTPError

import pytest

from interview_mvp.api import create_app
from interview_mvp.email_provider import ResendEmail
from interview_mvp.worker import Worker, WorkResult
from test_m1 import REQUEST, REASON, environment, opening_action
from test_m2 import approve, create_draft, screen
from test_m4 import SCREENING_PROFILE, decide, opening_with_policy, review, verified_application, worker


SECRET_KEY = b"controlled email signing fixture"
SECRET = "whsec_" + base64.b64encode(SECRET_KEY).decode()


class ControlledInbox:
    def __init__(self):
        self.sent = []
        self.requests = []
        self.inbound = {}
        self.mode = None

    def transport(self, request, *, timeout):
        assert timeout == 15
        if request.get_method() == "GET":
            return BytesIO(json.dumps(self.inbound[request.full_url.rsplit("/", 1)[-1]]).encode())
        payload = json.loads(request.data)
        key = request.get_header("Idempotency-key")
        assert request.full_url == "https://api.resend.com/emails"
        assert request.get_header("Authorization") == "Bearer fixture-resend-key"
        assert key and key.startswith("outreach:")
        assert all(address.endswith("@example.test") for address in payload["to"])
        assert request.get_header("User-agent") == "hirevlo/1"         # Resend refuses requests without one
        self.requests.append((key, payload))
        if self.mode in {"once_429", "rejected"}:
            code = 429 if self.mode == "once_429" else 422
            self.mode = None
            raise HTTPError(request.full_url, code, "controlled provider rejection", {}, None)
        reference = f"provider-email-{len(self.sent) + 1}"
        self.sent.append({"id": reference, **payload})
        if self.mode == "timeout":
            self.mode = None
            raise TimeoutError("controlled timeout after the inbox received it")
        return BytesIO(json.dumps({"id": reference}).encode())


@pytest.fixture
def email_app(environment):
    inbox = ControlledInbox()
    provider = ResendEmail("fixture-resend-key", "Recruiting <team@example.test>", "replies.example.test",
                           transport=inbox.transport)
    # The tests run the email worker themselves, so no background worker may share the task queue: every worker
    # recovers expired leases of all task kinds, and one that runs mid-send could move the test's email to reconcile.
    environment.app = create_app(environment.path, allowed_hosts=("testserver",), generate_profiles=False,
                                 parse_resumes=False, screen_candidates=False, run_agents=False, email_provider=provider,
                                 email_webhook_secret=SECRET, dispatch_email=False)
    return environment, inbox, provider


def email_worker(environment, provider, clock=time.time):
    return Worker(environment.db, {"candidate_email": lambda work: WorkResult(provider_reference=provider.send(work))},
                  clock=clock)


def approved_candidate(environment, recruiter, manager, skills="Python, Kubernetes", name="Candidate Avery"):
    opening, base = opening_with_policy(environment, recruiter, manager)
    candidate, url = verified_application(environment, recruiter, base, name, skills)
    assert screen(recruiter, base, candidate, opening["active_criteria_id"]).status_code == 202
    assert worker(environment).run_once()
    result = review(recruiter, url)["result"]
    application = recruiter.get(url).json()
    approved = decide(recruiter, url, application, result["id"], "approve")
    assert approved.status_code == 201, approved.text
    return opening, base, recruiter.get(url).json(), url


def make_draft(client, url, reply_id=None):
    response = client.post(url + "/email/messages", json=REASON | {"reply_id": reply_id}, headers=REQUEST)
    assert response.status_code == 201, response.text
    return response.json()["messages"][0]


def approval(client, url, draft, version_id=None):
    return client.post(url + "/email/messages/" + draft["id"] + "/approve", headers=REQUEST, json=REASON | {
        "version_id": version_id or draft["current"]["id"],
    })


def edited(client, url, draft, **changes):
    old = draft["current"]
    response = client.put(url + "/email/messages/" + draft["id"], headers=REQUEST,
                          json=REASON | {key: old[key] for key in ("recipient", "subject", "body")}
                          | {"version_id": old["id"]} | changes)
    assert response.status_code == 200, response.text
    return next(item for item in response.json()["messages"] if item["id"] == draft["id"])


def message(client, url, draft):
    return next(item for item in client.get(url + "/email").json()["messages"] if item["id"] == draft["id"])


def webhook(client, event_id, event, *, valid=True):
    body = json.dumps(event).encode()
    now = str(int(time.time()))
    signing = event_id.encode() + b"." + now.encode() + b"." + body
    digest = hmac.new(SECRET_KEY if valid else b"wrong key", signing, hashlib.sha256).digest()
    return client.post("/api/email/provider-webhook", content=body, headers={
        "content-type": "application/json", "svix-id": event_id, "svix-timestamp": now,
        "svix-signature": "v1," + base64.b64encode(digest).decode(),
    })


def event(kind, reference, occurred=None):
    return {"type": kind, "created_at": occurred or datetime.now(timezone.utc).isoformat(),
            "data": {"email_id": reference}}


@pytest.mark.parametrize(("skills", "template"), [("Python, Kubernetes", "shortlist"),
                                                   ("Python, No Kubernetes experience", "reject")])
def test_ac_5_1_approval_binds_exact_version_and_holds_unapproved_or_stale_mail(email_app, skills, template):
    environment, inbox, provider = email_app
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as outsider:
        opening, base, candidate, url = approved_candidate(environment, recruiter, manager, skills)
        assert recruiter.get(url + "/email").json()["messages"] == []
        draft = make_draft(recruiter, url)
        assert draft["template"] == template
        assert make_draft(recruiter, url)["id"] == draft["id"]
        assert outsider.get(url + "/email").status_code == 404
        assert approval(manager, url, draft).status_code == 404
        assert not email_worker(environment, provider).run_once()
        assert inbox.sent == []
        first = approval(recruiter, url, draft)
        assert first.status_code == 202, first.text
        initial = first.json()["messages"][0]["sends"][0]
        assert approval(recruiter, url, draft).json()["messages"][0]["sends"][0]["task_id"] == initial["task_id"]

        held = opening_action(recruiter, base, "pause", opening["version"])
        assert held.status_code == 200
        assert not email_worker(environment, provider).run_once()
        assert opening_action(recruiter, base, "resume", held.json()["version"]).status_code == 200
        runner = email_worker(environment, provider)
        stale_claim = runner.claim()
        assert stale_claim.task_id == initial["task_id"]
        changed = edited(recruiter, url, draft, recipient="other@example.test", body="Updated candidate email")
        assert changed["sends"][0]["task_status"] == "cancelled"
        assert not runner.start_dispatch(stale_claim)
        assert approval(recruiter, url, changed, draft["current"]["id"]).status_code == 409
        assert approval(recruiter, url, changed).status_code == 409
        assert not runner.run_once()
        assert inbox.sent == []

        final = edited(recruiter, url, changed, recipient=candidate["email"])
        assert approval(recruiter, url, final).status_code == 202
        assert runner.run_once()
        assert not runner.run_once()
        assert len(inbox.sent) == 1
        delivered = inbox.sent[0]
        assert delivered["to"] == [candidate["email"]]
        assert delivered["text"] == "Updated candidate email"
        assert delivered["subject"] == final["current"]["subject"]
        result = message(recruiter, url, final)
        assert result["sends"][0]["version_id"] == final["current"]["id"]
        assert result["sends"][0]["delivery"] == "accepted"
        assert result["sends"][0]["provider_reference"] == delivered["id"]
        assert len(result["versions"]) == 3
        assert result["decision_id"] == review(recruiter, url)["decision"]["id"]
        assert any(row["action"] == "email.approved" and row["updated_value"]["disposition"] == template
                   for row in recruiter.get(base + "/audit").json())


def test_ac_5_2_rate_limit_retry_uses_one_idempotency_key_and_one_delivery(email_app):
    environment, inbox, provider = email_app
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, _, _, url = approved_candidate(environment, recruiter, manager)
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        inbox.mode = "once_429"
        now = time.time() + 1
        assert email_worker(environment, provider, lambda: now).run_once()
        assert len(inbox.requests) == 1 and inbox.sent == []
        assert message(recruiter, url, draft)["sends"][0]["task_status"] == "queued"
        assert not email_worker(environment, provider, lambda: now).run_once()
        assert email_worker(environment, provider, lambda: now + 3).run_once()
        assert len(inbox.requests) == 2 and len(inbox.sent) == 1
        assert inbox.requests[0] == inbox.requests[1]
        assert message(recruiter, url, draft)["sends"][0]["delivery"] == "accepted"


def test_ac_5_2_ambiguous_timeout_reconciles_without_resend_and_keeps_out_of_order_history(email_app):
    environment, inbox, provider = email_app
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base, _, url = approved_candidate(environment, recruiter, manager)
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        inbox.mode = "timeout"
        runner = email_worker(environment, provider)
        assert runner.run_once()
        unknown = message(recruiter, url, draft)["sends"][0]
        assert unknown["delivery"] == "unknown"
        assert unknown["task_status"] == "reconcile"
        assert not runner.run_once() and len(inbox.sent) == 1
        assert recruiter.post(base + "/tasks/" + unknown["task_id"] + "/retry", json=REASON,
                              headers=REQUEST).status_code == 409
        reference = inbox.sent[0]["id"]
        delivered = event("email.delivered", reference, "2026-01-01T12:00:00Z")
        assert webhook(recruiter, "event_delivered", delivered).json() == {"recorded": True}
        assert webhook(recruiter, "event_delivered", delivered).json() == {"recorded": False}
        assert webhook(recruiter, "event_sent", event("email.sent", reference, "2026-01-01T11:59:00Z")).status_code == 200
        assert message(recruiter, url, draft)["sends"][0]["delivery"] == "unknown"
        runner.reconcile_email(unknown["task_id"], reference, "Confirmed in the controlled provider inbox")
        state = message(recruiter, url, draft)["sends"][0]
        assert state["delivery"] == "delivered"
        assert [row["event_type"] for row in state["events"]] == ["email.sent", "email.delivered"]
        assert not runner.run_once() and len(inbox.sent) == 1


def test_ac_5_3_bounce_matched_reply_unmatched_route_and_manual_handling(email_app):
    environment, inbox, provider = email_app
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as outsider:
        _, base, candidate, url = approved_candidate(environment, recruiter, manager)
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        assert email_worker(environment, provider).run_once()
        sent = inbox.sent[0]
        assert message(recruiter, url, draft)["sends"][0]["delivery"] == "accepted"
        assert webhook(recruiter, "event_invalid", event("email.bounced", sent["id"]), valid=False).status_code == 401
        assert webhook(recruiter, "event_bounce", event("email.bounced", sent["id"])).status_code == 200
        assert message(recruiter, url, draft)["sends"][0]["delivery"] == "bounced"
        for reference, address in (("matched-reply", sent["reply_to"]), ("unmatched-reply", "office@example.test")):
            inbox.inbound[reference] = {"id": reference, "from": candidate["email"], "to": [address],
                                        "subject": "A candidate question", "text": "Could you clarify the next step?"}
            received = event("email.received", reference)
            assert webhook(recruiter, "event_" + reference, received).json() == {"recorded": True}
            assert webhook(recruiter, "event_" + reference, received).json() == {"recorded": False}
        detail = recruiter.get(url + "/email").json()
        assert len(detail["replies"]) == 1
        reply = detail["replies"][0]
        assert reply["thread_message_id"] == draft["id"]
        assert reply["body"] == "Could you clarify the next step?"
        unmatched = recruiter.get(base + "/email/unmatched").json()
        assert len(unmatched) == 1 and unmatched[0]["provider_id"] == "unmatched-reply"
        assert outsider.get(base + "/email/unmatched").status_code == 404
        routed = recruiter.post(base + "/email/unmatched/" + unmatched[0]["id"] + "/route", headers=REQUEST,
                                json=REASON | {"application_id": candidate["id"]})
        assert routed.status_code == 200
        assert recruiter.get(base + "/email/unmatched").json() == []
        follow_up = make_draft(recruiter, url, reply_id=reply["id"])
        assert follow_up["template"] == "acknowledgment"
        assert follow_up["sends"] == []
        assert not email_worker(environment, provider).run_once()
        handled_url = url + "/email/replies/" + reply["id"] + "/handle"
        handled = recruiter.post(handled_url, headers=REQUEST, json={"justification": "Reviewed exceptional question manually"})
        assert handled.status_code == 200
        details = recruiter.get(url + "/email").json()["replies"]
        assert any(item["provider_id"] == "unmatched-reply" and item["application_id"] == candidate["id"] for item in details)
        assert any(item["id"] == reply["id"] and item["handled_at"] for item in details)
        assert len(inbox.sent) == 1


def test_unmatched_reply_shared_between_openings_stays_in_operator_queue(email_app):
    environment, inbox, _ = email_app
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as other_recruiter:
        _, base, candidate, _ = approved_candidate(environment, recruiter, manager)
        created = other_recruiter.post("/api/openings", json=REASON | {"title": "Separate opening"}, headers=REQUEST)
        other_base = "/api/openings/" + created.json()["id"]
        assert other_recruiter.post(other_base + "/applications",
                                    json=REASON | {"name": "Same address", "email": candidate["email"]},
                                    headers=REQUEST).status_code == 201
        inbox.inbound["shared-reply"] = {"id": "shared-reply", "from": candidate["email"],
                                         "to": ["office@example.test"], "subject": "Question", "text": "Private reply"}
        assert webhook(recruiter, "event_shared", event("email.received", "shared-reply")).status_code == 200
        assert recruiter.get(base + "/email/unmatched").json() == []
        assert other_recruiter.get(other_base + "/email/unmatched").json() == []
        with environment.db.connect() as connection:
            reply = connection.execute(
                "SELECT * FROM email_replies WHERE provider_id = 'shared-reply'"
            ).fetchone()
            assert reply["application_id"] is None
        assert recruiter.post(base + "/email/unmatched/" + reply["id"] + "/route", headers=REQUEST,
                              json=REASON | {"application_id": candidate["id"]}).status_code == 404


def test_replacing_job_criteria_holds_approved_email_before_dispatch(email_app):
    environment, inbox, provider = email_app
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base, _, url = approved_candidate(environment, recruiter, manager)
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        revised_job = create_draft(recruiter, base, profile=SCREENING_PROFILE | {"mandatory": ["SQL"]})
        assert approve(manager, base, opening, revised_job).status_code == 200
        send = message(recruiter, url, draft)["sends"][0]
        assert send["delivery"] == "cancelled"
        assert approval(recruiter, url, draft).status_code == 409
        assert not email_worker(environment, provider).run_once()
        assert inbox.sent == []


def test_definitive_rejection_is_failed_instead_of_unknown(email_app):
    environment, inbox, provider = email_app
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base, _, url = approved_candidate(environment, recruiter, manager)
        draft = make_draft(recruiter, url)
        assert approval(recruiter, url, draft).status_code == 202
        inbox.mode = "rejected"
        assert email_worker(environment, provider).run_once()
        send = message(recruiter, url, draft)["sends"][0]
        assert send["delivery"] == "failed"
        assert not send["retryable"] and not inbox.sent
        assert recruiter.post(base + "/tasks/" + send["task_id"] + "/retry", headers=REQUEST,
                              json=REASON).status_code == 409
