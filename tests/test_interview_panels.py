"""Milestone 3A: interviewers are bound to staff accounts, confirm availability and submit their own feedback."""


from fastapi.testclient import TestClient

from test_hiring_plans import approve_plan, shortlisted, where
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m4 import opening_with_policy
from test_phase_c import later
from test_round_types import SCORECARD, decide, link, publish_content

PANEL = [{"kind": "live_interview", "name": "Panel interview", "interviewer": "Rhea"}]
RATINGS = {"Problem solving": 4, "Communication": 5}


def panel_round(environment, recruiter, manager, name="Ada Panel"):
    opening, base = opening_with_policy(environment, recruiter, manager)
    round_id = approve_plan(recruiter, manager, base, "custom", PANEL)[1]["id"]
    publish_content(recruiter, manager, base, round_id, SCORECARD)
    application, url = shortlisted(environment, recruiter, opening, base, name)
    return opening, base, round_id, application, url


def assign(manager, base, round_id, username="outsider", **extra):
    return manager.post(base + f"/rounds/{round_id}/panel", headers=REQUEST,
                        json=REASON | {"username": username, "email": username + "@example.test", "buffer_minutes": 15} | extra)


def offer(manager, base, round_id, hours=48, minutes=30):
    before = slot_ids(manager, base, round_id)
    response = manager.post(base + f"/rounds/{round_id}/slots", headers=REQUEST,
                            json=REASON | {"starts_at": later(hours), "minutes": minutes, "location": "https://meet.example/x"})
    assert response.status_code == 201, response.text
    return (set(slot_ids(manager, base, round_id)) - set(before)).pop()


def slot_ids(manager, base, round_id):
    return [slot["id"] for slot in manager.get(base + f"/rounds/{round_id}/work").json()["schedule"]["slots"]]


def test_only_the_hiring_manager_assigns_staff_and_only_before_times_are_offered(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base, round_id, *_ = panel_round(environment, recruiter, manager)
        assert assign(recruiter, base, round_id).status_code == 404
        assert assign(manager, base, round_id, "nobody").status_code == 404
        assert manager.post(base + f"/rounds/{round_id}/panel", headers=REQUEST,
                            json=REASON | {"username": "outsider", "buffer_minutes": 0}).status_code == 422
        assigned = assign(manager, base, round_id)
        assert assigned.status_code == 200, assigned.text
        assert [row["username"] for row in assigned.json()] == ["outsider"]
        offer(manager, base, round_id)
        assert assign(manager, base, round_id, "recruiter").status_code == 409
        with environment.db.connect(write=True) as connection:
            assert connection.execute("SELECT count(*) FROM audit_events WHERE action='interview.panel_changed'").fetchone()[0] == 1


def test_booking_needs_interviewer_confirmation_and_every_interviewer_feedback(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as interviewer, TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base, round_id, ada, url = panel_round(environment, recruiter, manager)
        assert assign(manager, base, round_id).status_code == 200
        slot = offer(manager, base, round_id)
        page = "/api" + recruiter.post(base + f"/applications/{ada}/rounds/{round_id}/booking-link", headers=REQUEST,
                                       json=REASON | {"replace": False}).json()["path"]
        # Nothing is bookable until the interviewer and a coordinator have both confirmed the time.
        assert candidate.post(page, headers=REQUEST, json={"slot_id": slot}).status_code == 409
        assert recruiter.post(base + f"/rounds/{round_id}/slots/{slot}/external-check", headers=REQUEST, json=REASON).status_code == 200
        assert candidate.post(page, headers=REQUEST, json={"slot_id": slot}).status_code == 409
        assert recruiter.post(f"/api/interviews/{round_id}/slots/{slot}/confirm", headers=REQUEST, json=REASON).status_code == 404
        assert interviewer.post(f"/api/interviews/{round_id}/slots/{slot}/confirm", headers=REQUEST, json=REASON).status_code == 200
        shown = manager.get(base + f"/rounds/{round_id}/work").json()["schedule"]
        assert shown["slots"][0]["confirmed_by"] == ["outsider"] and shown["slots"][0]["external_checked"] is True and shown["slots"][0]["bookable"]
        assert [(member["username"], member["buffer_minutes"]) for member in shown["panel"]] == [("outsider", 15)]
        booked = candidate.post(page, headers=REQUEST, json={"slot_id": slot})
        assert booked.status_code == 200, booked.text

        mine = interviewer.get("/api/interviews").json()
        entry = next(item for item in mine["rounds"] if item["round_id"] == round_id)
        booking = next(item for item in entry["candidates"] if item["id"] == ada)
        assert booking["hold_until"] is not None
        # The reservation is held until the interviewer confirms the exact revision.
        assert interviewer.post(f"/api/interviews/{round_id}/bookings/{booking['booking_id']}/confirm", headers=REQUEST,
                                json=REASON | {"revision": booking["revision"] + 5}).status_code == 409
        assert manager.post(f"/api/interviews/{round_id}/bookings/{booking['booking_id']}/confirm", headers=REQUEST,
                            json=REASON | {"revision": booking["revision"]}).status_code == 404
        assert interviewer.post(f"/api/interviews/{round_id}/bookings/{booking['booking_id']}/confirm", headers=REQUEST,
                                json=REASON | {"revision": booking["revision"]}).json() == {"confirmed": True}

        # The candidate cannot be advanced until each assigned interviewer has their own feedback on record.
        assert decide(manager, base, ada, round_id, scorecard=RATINGS).status_code == 409
        brief = interviewer.get(f"/api/interviews/{round_id}/applications/{ada}/briefing")
        assert brief.status_code == 200 and brief.json()["scorecard"]["focus_areas"] == SCORECARD["focus_areas"]
        assert set(brief.json()["experience"]) <= {"experience", "skills", "projects", "education", "certifications"}
        assert manager.get(f"/api/interviews/{round_id}/applications/{ada}/briefing").status_code == 404
        url_feedback = f"/api/interviews/{round_id}/applications/{ada}/feedback"
        for wrong in ({"Problem solving": 4}, {"Problem solving": 9, "Communication": 3}, {}):
            assert interviewer.post(url_feedback, headers=REQUEST, json={"notes": "Solid", "scorecard": wrong, "expected_revision": 0}).status_code == 422
        saved = interviewer.post(url_feedback, headers=REQUEST, json={"notes": "Solid", "scorecard": RATINGS, "expected_revision": 0})
        assert saved.status_code == 200, saved.text
        assert interviewer.post(url_feedback, headers=REQUEST, json={"notes": "Again", "scorecard": RATINGS, "expected_revision": 0}).status_code == 409
        revised = interviewer.post(url_feedback, headers=REQUEST, json={"notes": "Better", "scorecard": RATINGS, "expected_revision": 1})
        assert revised.status_code == 200 and revised.json()["feedback"]["revision"] == 2
        assert decide(manager, base, ada, round_id, scorecard=RATINGS).status_code == 200
        assert where(recruiter, base, ada)[1] == "ready_for_final_review"


def test_interviewer_blocks_and_buffers_prevent_conflicting_times(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as interviewer:
        _, base, round_id, *_ = panel_round(environment, recruiter, manager)
        assert assign(manager, base, round_id).status_code == 200
        slot = offer(manager, base, round_id, hours=48)
        # A block that touches the slot (including the 15 minute buffer) stops the interviewer confirming it.
        start, end = later(47.9), later(48.1)
        blocked = interviewer.post("/api/interviews/blocks", headers=REQUEST, json={"starts_at": start, "ends_at": end})
        assert blocked.status_code == 201, blocked.text
        assert interviewer.post(f"/api/interviews/{round_id}/slots/{slot}/confirm", headers=REQUEST, json=REASON).status_code == 409
        assert interviewer.post("/api/interviews/blocks", headers=REQUEST, json={"starts_at": end, "ends_at": start}).status_code == 422
        assert manager.delete("/api/interviews/blocks/" + blocked.json()["id"], headers=REQUEST).status_code == 404
        assert interviewer.delete("/api/interviews/blocks/" + blocked.json()["id"], headers=REQUEST).status_code == 200
        assert interviewer.post(f"/api/interviews/{round_id}/slots/{slot}/confirm", headers=REQUEST, json=REASON).status_code == 200


def test_the_same_interviewer_cannot_hold_two_overlapping_openings(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as interviewer, TestClient(environment.app, base_url="https://testserver") as candidate:
        _, base_one, round_one, ada, _ = panel_round(environment, recruiter, manager, "Ada One")
        _, base_two, round_two, *_ = panel_round(environment, recruiter, manager, "Bo Two")
        for base, round_id in ((base_one, round_one), (base_two, round_two)):
            assert assign(manager, base, round_id).status_code == 200
        first = offer(manager, base_one, round_one, hours=60)
        second = offer(manager, base_two, round_two, hours=60)
        assert interviewer.post(f"/api/interviews/{round_one}/slots/{first}/confirm", headers=REQUEST, json=REASON).status_code == 200
        assert recruiter.post(base_one + f"/rounds/{round_one}/slots/{first}/external-check", headers=REQUEST, json=REASON).status_code == 200
        page = "/api" + recruiter.post(base_one + f"/applications/{ada}/rounds/{round_one}/booking-link", headers=REQUEST,
                                       json=REASON | {"replace": False}).json()["path"]
        assert candidate.post(page, headers=REQUEST, json={"slot_id": first}).status_code == 200
        # The held appointment in the first opening occupies the interviewer, so the same hour elsewhere is refused.
        assert interviewer.post(f"/api/interviews/{round_two}/slots/{second}/confirm", headers=REQUEST, json=REASON).status_code == 409
        assert {item["round_id"] for item in interviewer.get("/api/interviews").json()["rounds"]} == {round_one, round_two}
        assert environment.client("recruiter").get("/api/interviews").json()["rounds"] == []
