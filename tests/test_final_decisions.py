"""Milestone 3B: manager-owned final decisions, candidate follow-ups, the status page and closing an opening."""


from fastapi.testclient import TestClient

from test_hiring_plans import approve_plan, shortlisted, where
from test_identity import latest_code, outbox_app
from test_interview_panels import RATINGS, assign
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m4 import opening_with_policy
from test_m5 import approval, email_app, email_worker  # noqa: F401
from test_phase_c import later
from test_round_types import SCORECARD, decide, publish_content

PANEL = [{"kind": "live_interview", "name": "Panel interview", "interviewer": "Rhea"}]


def ready_candidates(environment, recruiter, manager, names, finished=None):
    """An opening whose plan is one live interview; `finished` candidates have been advanced into final review."""
    opening, base = opening_with_policy(environment, recruiter, manager)
    round_id = approve_plan(recruiter, manager, base, "custom", PANEL)[1]["id"]
    publish_content(recruiter, manager, base, round_id, SCORECARD)
    people = {}
    for name in names:
        application, url = shortlisted(environment, recruiter, opening, base, name)
        people[name] = (application, url)
    for name in names if finished is None else finished:
        assert decide(manager, base, people[name][0], round_id, scorecard=RATINGS).status_code == 200
    return opening, base, round_id, people


def review_url(base, application):
    return base + f"/applications/{application}/final-review"


def final(client, base, application, outcome, state=None, **extra):
    state = state or client.get(review_url(base, application)).json()
    previous = state["decisions"][0]["id"] if state["decisions"] else None
    return client.post(review_url(base, application) + "/decision", headers=REQUEST, json=REASON | {
        "outcome": outcome, "snapshot": state["evidence"]["snapshot"], "prior_id": previous} | extra)


def test_final_decisions_are_versioned_and_belong_to_the_hiring_manager(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base, round_id, people = ready_candidates(environment, recruiter, manager, ["Ada Ready", "Bo Waiting", "Cy Leaving"], ["Ada Ready"])
        ada, ada_url = people["Ada Ready"]
        bo = people["Bo Waiting"][0]
        cy = people["Cy Leaving"][0]
        assert where(recruiter, base, ada)[1] == "ready_for_final_review"
        state = manager.get(review_url(base, ada)).json()
        assert state["decisions"] == [] and state["evidence"]["snapshot"]
        assert manager.get(base).json()["open_days"] == 0 and manager.get(base).json()["ended_at"] is None

        # A recruiter can read the evidence but cannot hire, reject or hold.
        for outcome in ("hire", "reject", "hold"):
            assert final(recruiter, base, ada, outcome, state, review_at=later(72)).status_code == 404
        # Someone still in a round cannot be hired or held, only rejected.
        assert final(manager, base, bo, "hire").status_code == 409
        assert final(manager, base, bo, "hold", review_at=later(72)).status_code == 409
        # Dates must be in the future and carry a time zone.
        for wrong in (None, later(-5), "2030-01-01T10:00:00", "tomorrow"):
            assert final(manager, base, ada, "hold", state, review_at=wrong).status_code == 422
        held = final(manager, base, ada, "hold", state, review_at=later(72))
        assert held.status_code == 200, held.text
        hold = held.json()["decisions"][0]
        assert hold["outcome"] == "hold" and hold["prior_id"] is None and hold["decided_by"] == environment.ids["manager"]

        # A stale snapshot or a missing prior decision is refused; the new record points at the one it replaces.
        stale = {"evidence": {"snapshot": "0" * 64}, "decisions": [hold]}
        assert final(manager, base, ada, "hire", stale).status_code == 409
        assert manager.post(review_url(base, ada) + "/decision", headers=REQUEST, json=REASON | {
            "outcome": "hire", "snapshot": state["evidence"]["snapshot"], "prior_id": None}).status_code == 409
        hired = final(manager, base, ada, "hire")
        assert hired.status_code == 200, hired.text
        assert [item["outcome"] for item in hired.json()["decisions"]] == ["hire", "hold"]
        assert hired.json()["decisions"][0]["prior_id"] == hold["id"]
        # One notification draft per decision. Only the latest still matches the candidate's situation.
        notices = [item for item in recruiter.get(ada_url + "/email").json()["messages"] if item["template"] == "final_outcome"]
        assert sorted(item["decision_current"] for item in notices) == [False, True]

        # Rejection needs no completed plan; withdrawal belongs to the recruiter and is final.
        assert final(manager, base, bo, "reject").status_code == 200
        assert final(manager, base, cy, "withdraw").status_code == 404
        withdrawn = final(recruiter, base, cy, "withdraw")
        assert withdrawn.status_code == 200, withdrawn.text
        assert final(recruiter, base, cy, "withdraw", withdrawn.json()).status_code == 200
        assert final(manager, base, cy, "hire").status_code == 409
        with environment.db.connect(write=True) as connection:
            assert connection.execute("SELECT count(*) FROM final_hiring_decisions WHERE application_id=?", (cy,)).fetchone()[0] == 1
            assert connection.execute("SELECT count(*) FROM audit_events WHERE action='hiring.final_decision'").fetchone()[0] == 4


def test_a_terminal_decision_releases_future_interviews_and_notifies_once(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        _, base, round_id, people = ready_candidates(environment, recruiter, manager, ["Ada Booked"], [])
        ada, ada_url = people["Ada Booked"]
        manager.post(base + f"/rounds/{round_id}/slots", headers=REQUEST,
                     json=REASON | {"starts_at": later(72), "minutes": 30, "location": "Room 1"})
        slot = manager.get(base + f"/rounds/{round_id}/work").json()["schedule"]["slots"][0]["id"]
        page = "/api" + recruiter.post(base + f"/applications/{ada}/rounds/{round_id}/booking-link", headers=REQUEST,
                                       json=REASON | {"replace": False}).json()["path"]
        assert candidate.post(page, headers=REQUEST, json={"slot_id": slot}).status_code == 200
        assert final(manager, base, ada, "reject").status_code == 200
        assert candidate.get(page).status_code == 404  # the link is revoked with the appointment
        with environment.db.connect(write=True) as connection:
            booking = connection.execute("SELECT slot_id,revision FROM interview_bookings WHERE application_id=?", (ada,)).fetchone()
            assert booking[0] is None
            kinds = [row[0] for row in connection.execute("SELECT notice_kind FROM email_messages WHERE application_id=? ORDER BY created_at", (ada,))]
            assert sorted(kinds) == ["booking_cancelled", "booking_confirmed", "final_outcome"]


def test_reassessment_waits_for_the_candidate_and_a_manager_review(environment, tmp_path):
    outbox = outbox_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base, round_id, people = ready_candidates(environment, recruiter, manager, ["Ada Again"])
        ada, ada_url = people["Ada Again"]
        assert final(manager, base, ada, "reassessment", review_at=later(72)).status_code == 422  # instructions are required
        asked = final(manager, base, ada, "reassessment", review_at=later(72), instructions="Explain your design in writing.")
        assert asked.status_code == 200, asked.text
        followup = asked.json()["followups"][0]
        # A new decision cannot be made while the extra step is outstanding, but rejection stays possible.
        assert final(manager, base, ada, "hire").status_code == 409
        review_path = base + f"/applications/{ada}/followups/{followup['id']}/review"
        assert manager.post(review_path, headers=REQUEST, json=REASON | {"score": 80}).status_code == 409  # nothing submitted yet

        # The candidate reaches their own status page through an emailed code; a recruiter issues the link.
        assert recruiter.post(base + "/assessment/code-email/approve", headers=REQUEST, json=REASON).json()["approved"]
        assert manager.post(ada_url + "/status-link", headers=REQUEST, json=REASON).status_code == 404
        issued = recruiter.post(ada_url + "/status-link", headers=REQUEST, json=REASON)
        assert issued.status_code == 201 or issued.status_code == 200, issued.text
        page = "/api" + issued.json()["path"]
        assert candidate.get(page).json()["verification_required"] is True
        assert candidate.post(page + "/followups/" + followup["id"] + "/submit", headers=REQUEST, json={"response": "x"}).status_code == 401
        assert candidate.post(page + "/code", headers=REQUEST).status_code == 200
        assert candidate.post(page + "/verify", headers=REQUEST, json={"code": latest_code(outbox)}).status_code == 200
        status = candidate.get(page).json()
        assert status["followup"]["instructions"] == "Explain your design in writing." and "score" not in str(status)
        assert status["current_action"] == "Additional step arranged by the recruiting team"
        sent = candidate.post(page + "/followups/" + followup["id"] + "/submit", headers=REQUEST, json={"response": "My design uses a queue."})
        assert sent.status_code == 200, sent.text
        assert candidate.post(page + "/followups/" + followup["id"] + "/submit", headers=REQUEST, json={"response": "Changed"}).status_code == 409

        assert recruiter.post(review_path, headers=REQUEST, json=REASON | {"score": 80}).status_code == 404
        assert manager.post(review_path, headers=REQUEST, json=REASON | {"score": 80}).status_code == 200
        assert manager.post(review_path, headers=REQUEST, json=REASON | {"score": 90}).status_code == 409
        assert final(manager, base, ada, "hire").status_code == 200
        # Hired candidates cannot withdraw through the status page, only contact the recruiting team.
        assert candidate.get(page).json()["can_withdraw"] is False
        assert candidate.post(page + "/withdraw", headers=REQUEST, json=REASON).status_code == 409


def test_closing_needs_every_candidate_resolved_and_every_notice_sent(email_app):
    environment, inbox, provider = email_app
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base, round_id, people = ready_candidates(environment, recruiter, manager, ["Ada Closing"])
        ada, ada_url = people["Ada Closing"]
        blockers = recruiter.get(base + "/closure").json()["blockers"]
        assert blockers["pending_candidates"] == [ada]
        assert recruiter.post(base + "/closure", headers=REQUEST, json=REASON).status_code == 404
        assert manager.post(base + "/closure", headers=REQUEST, json=REASON).status_code == 409
        assert final(manager, base, ada, "hire").status_code == 200
        blockers = manager.get(base + "/closure").json()["blockers"]
        assert blockers["pending_candidates"] == [] and len(blockers["unsent_messages"]) == 1
        assert manager.post(base + "/closure", headers=REQUEST, json=REASON).status_code == 409

        notice = next(item for item in recruiter.get(ada_url + "/email").json()["messages"] if item["template"] == "final_outcome")
        assert approval(manager, ada_url, notice).status_code == 404  # the recruiter approves outbound mail
        assert approval(recruiter, ada_url, notice).status_code == 202
        assert manager.post(base + "/closure", headers=REQUEST, json=REASON).status_code == 409  # still queued
        assert email_worker(environment, provider).run_once()
        assert len(inbox.sent) == 1 and inbox.sent[0]["to"] == ["ada.closing@example.test"]
        closed = manager.post(base + "/closure", headers=REQUEST, json=REASON)
        assert closed.status_code == 200 and closed.json()["state"] == "closed", (closed.text, manager.get(base + "/closure").json())
        summary = manager.get(base).json()
        assert summary["state"] == "closed" and summary["ended_at"] and summary["open_days"] == 0
        assert summary["identity_images"] == 0 and summary["identity_images_expire_at"] is None
        # A closed opening takes no more decisions, and the image-retention clock has started.
        assert final(manager, base, ada, "reject").status_code == 409
        with environment.db.connect(write=True) as connection:
            assert connection.execute("SELECT closed_at FROM openings WHERE id=?", (opening["id"],)).fetchone()[0]
            assert connection.execute("SELECT count(*) FROM audit_events WHERE action='opening.closed'").fetchone()[0] == 1
