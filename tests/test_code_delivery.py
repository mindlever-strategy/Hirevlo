"""Verification-code delivery: the record follows what the email provider actually did.

A send is requested, then accepted, refused or left uncertain (timeout). Only an accepted send is audited as sent;
a refused send doesn't use up one of the three codes an hour; an uncertain one does, so it can't be resent without limit.
"""

import json
from types import SimpleNamespace
from urllib.error import URLError

from fastapi.testclient import TestClient

from interview_mvp.api import create_app
from interview_mvp.email_provider import EmailRateLimited, EmailRejected, LocalOutbox, ProviderResponseError
from interview_mvp.identity import FAILED_SENDS_PER_HOUR, deliver_code
from test_candidate_access import WRITTEN, approve_code_email
from test_hiring_plans import approve_plan, shortlisted
from test_identity import SLOTS, PHOTO, latest_code, publish, shortlisted as voice_shortlisted
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m4 import opening_with_policy
from test_round_types import TEST, link, publish_content


class FlakyOutbox(LocalOutbox):
    """A local outbox whose next sends can be refused, rate limited or time out after the email went out."""

    def __init__(self, directory):
        super().__init__(directory)
        self.next = []
        self.calls = 0

    def send(self, work):
        self.calls += 1
        mode = self.next.pop(0) if self.next else "accept"
        if mode == "reject":
            raise EmailRejected("The provider rejected this request.")
        if mode == "rate":
            raise EmailRateLimited("The provider rate limited this request.")
        reference = super().send(work)
        if mode == "timeout":
            raise TimeoutError("The provider did not answer in time.")  # the email left, the reply never came
        return reference


def flaky_app(environment, tmp_path):
    outbox = FlakyOutbox(tmp_path / "outbox")
    environment.app = create_app(environment.path, allowed_hosts=("testserver",), generate_profiles=False, parse_resumes=False,
                                 screen_candidates=False, email_provider=outbox, process_assessments=False)
    return outbox


def code_events(environment, prefix):
    with environment.db.connect() as connection:
        rows = connection.execute("SELECT action, updated_value FROM audit_events WHERE action LIKE ? ORDER BY id",
                                  (prefix + "%",)).fetchall()
    # The template approval (identity.code_email_approved) isn't a delivery event.
    return [(row["action"].removeprefix(prefix), json.loads(row["updated_value"])) for row in rows
            if row["action"] != "identity.code_email_approved"]


def voice_link(environment, recruiter, manager):
    opening, base = opening_with_policy(environment, recruiter, manager)
    publish(recruiter, manager, base, SLOTS, PHOTO | {"identity_mode": "email_code", "prep_seconds": 0, "max_attempts": 2})
    _, ada_url = voice_shortlisted(environment, recruiter, base, opening, "Ada Lovelace")
    approve_code_email(recruiter, base)
    return "/api" + recruiter.post(ada_url + "/assessment/link", headers=REQUEST, json=REASON).json()["path"]


def test_provider_outcomes_are_classified():
    def outcome(error=None, reference="ref-1"):
        def send(work):
            assert work.kind == "verification_email" and work.operation_id.startswith("code:")
            if error:
                raise error
            return reference
        return deliver_code(SimpleNamespace(send=send), {"recipient": "a@example.test"})

    assert outcome() == ("accepted", "ref-1")
    assert outcome(EmailRejected("no")) == ("failed", None)
    assert outcome(EmailRateLimited("slow down")) == ("failed", None)
    # Anything that may have reached the provider is uncertain, never "not sent".
    for error in (TimeoutError("timed out"), URLError("timed out"), ProviderResponseError("no id"), RuntimeError("boom")):
        assert outcome(error) == ("uncertain", None)


def test_a_refused_send_is_recorded_as_failed_and_can_be_retried(environment, tmp_path):
    outbox = flaky_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        ada = voice_link(environment, recruiter, manager)

        # The provider refuses: the candidate is told to retry, no code is active and nothing is audited as sent.
        outbox.next = ["reject"]
        refused = candidate.post(ada + "/code", headers=REQUEST)
        assert refused.status_code == 502 and "doesn't count" in refused.json()["detail"]
        assert candidate.get(ada).json()["code_active"] is False
        assert [action for action, _ in code_events(environment, "identity.code_")] == ["requested", "send_failed"]
        with environment.db.connect() as connection:
            row = connection.execute("SELECT code_digest, send_times FROM candidate_verifications").fetchone()
        assert row["code_digest"] is None and json.loads(row["send_times"]) == []

        # A retry after the failure goes through and its code works.
        accepted = candidate.post(ada + "/code", headers=REQUEST)
        assert accepted.status_code == 200 and accepted.json()["sent"] is True
        first = latest_code(outbox.directory)
        events = code_events(environment, "identity.code_")
        assert [action for action, _ in events[-2:]] == ["requested", "sent"]
        assert events[-1][1]["provider_reference"].startswith("outbox-")

        # A later refusal (rate limited) leaves the code already emailed working.
        outbox.next = ["rate"]
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 502
        assert candidate.post(ada + "/verify", headers=REQUEST, json={"code": first}).status_code == 200

        # Only accepted sends use up the three an hour: two refusals so far, three accepted sends, then the limit.
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 200
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 200
        limited = candidate.post(ada + "/code", headers=REQUEST)
        assert limited.status_code == 429 and "3 codes" in limited.json()["detail"]
        assert outbox.calls == 5
        actions = [action for action, _ in code_events(environment, "identity.code_")]
        assert actions.count("sent") == 3 and actions.count("send_failed") == 2 and actions.count("requested") == 5


def test_an_uncertain_send_activates_the_code_and_stays_bounded(environment, tmp_path):
    outbox = flaky_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        ada = voice_link(environment, recruiter, manager)

        outbox.next = ["timeout"]
        unsure = candidate.post(ada + "/code", headers=REQUEST)
        assert unsure.status_code == 504 and "may still arrive" in unsure.json()["detail"]
        # The email may arrive, so its code is usable, but it is recorded as uncertain, not sent.
        assert candidate.get(ada).json()["code_active"] is True
        assert [action for action, _ in code_events(environment, "identity.code_")] == ["requested", "send_uncertain"]

        # Uncertain sends count toward the hourly limit: no unbounded resends, and the provider isn't called again.
        outbox.next = ["timeout", "timeout"]
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 504
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 504
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 429
        assert outbox.calls == 3

        # The latest email's code works.
        verified = candidate.post(ada + "/verify", headers=REQUEST, json={"code": latest_code(outbox.directory)})
        assert verified.status_code == 200 and verified.json()["candidate_name"] == "Ada Lovelace"
        assert "sent" not in [action for action, _ in code_events(environment, "identity.code_")]


def test_link_codes_record_each_outcome_and_cap_refusals(environment, tmp_path):
    outbox = flaky_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager, verified_access=True)
        round_id = approve_plan(recruiter, manager, base, "custom", WRITTEN)[1]["id"]
        publish_content(recruiter, manager, base, round_id, TEST)
        application, _ = shortlisted(environment, recruiter, opening, base, "Ada Coded")
        approve_code_email(recruiter, base)
        page = link(recruiter, base, application, round_id)

        # Refused, then retried and accepted.
        outbox.next = ["reject"]
        refused = candidate.post(page + "/code", headers=REQUEST)
        assert refused.status_code == 502 and "doesn't count" in refused.json()["detail"]
        assert candidate.get(page).json()["code_active"] is False
        assert candidate.post(page + "/code", headers=REQUEST).status_code == 200
        assert candidate.post(page + "/verify", headers=REQUEST, json={"code": latest_code(outbox.directory)}).status_code == 200
        assert [action for action, _ in code_events(environment, "identity.link_code_")] == [
            "requested", "send_failed", "requested", "sent"]

        # Timed out: recorded as uncertain, the emailed code works.
        outbox.next = ["timeout"]
        assert candidate.post(page + "/code", headers=REQUEST).status_code == 504
        assert candidate.post(page + "/verify", headers=REQUEST, json={"code": latest_code(outbox.directory)}).status_code == 200
        assert code_events(environment, "identity.link_code_")[-1][0] == "send_uncertain"

        # Refusals are capped too, so a refused address can't drive unbounded provider calls.
        outbox.next = ["reject"] * FAILED_SENDS_PER_HOUR
        for _ in range(FAILED_SENDS_PER_HOUR - 1):
            assert candidate.post(page + "/code", headers=REQUEST).status_code == 502
        capped = candidate.post(page + "/code", headers=REQUEST)
        assert capped.status_code == 429 and "several times" in capped.json()["detail"]
        assert outbox.calls == 1 + 1 + 1 + (FAILED_SENDS_PER_HOUR - 1)
        with environment.db.connect() as connection:
            times = json.loads(connection.execute("SELECT send_times FROM candidate_link_codes").fetchone()["send_times"])
        assert len(times) == 2  # the accepted and the uncertain send; refusals released their reservation
