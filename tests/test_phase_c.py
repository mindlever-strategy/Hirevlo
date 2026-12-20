"""Flexible workflow, phase C: round weights, interview scheduling and emailed round invitations."""

import re
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from interview_mvp.privacy import erase_candidate
from interview_mvp.workflow import task_is_current
from test_hiring_plans import approve_plan, shortlisted, where
from test_m1 import REASON, REQUEST, environment
from test_m4 import opening_with_policy
from test_round_types import SCORECARD, TAKE_HOME, TEST, decide, link, participant, publish_content

ROUNDS = [{"kind": "written_test", "name": "Aptitude test"}, {"kind": "take_home", "name": "Case assignment"},
          {"kind": "live_interview", "name": "Panel interview", "interviewer": "Rhea"}]


def later(hours):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def finish_test(candidate, access, answers):
    candidate.post(access + "/start", headers=REQUEST)
    assert candidate.put(access + "/answers", headers=REQUEST, json={"answers": answers}).status_code == 200
    assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200


def test_weights_give_an_overall_score_without_moving_anyone(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        rounds = approve_plan(recruiter, manager, base, "custom", ROUNDS)
        written, home, panel = (item["id"] for item in rounds[1:])
        for round_id, content in ((written, TEST | {"questions": TEST["questions"][:2]}), (home, TAKE_HOME), (panel, SCORECARD)):
            publish_content(recruiter, manager, base, round_id, content)
        ada, bo = (shortlisted(environment, recruiter, opening, base, name)[0] for name in ("Ada Strong", "Bo Steady"))
        finish_test(candidate, link(recruiter, base, ada, written), {"0": 1, "1": 0})   # 100
        finish_test(candidate, link(recruiter, base, bo, written), {"0": 1, "1": 2})    # 50

        weights = {written: 20, home: 30, panel: 50}
        assert recruiter.post(base + "/plan/weights", headers=REQUEST, json=REASON | {"weights": weights}).status_code == 404
        for wrong, status in (({written: 101}, 422), ({written: True}, 422), ({rounds[0]["id"]: 10}, 404), ({"unknown": 10}, 404)):
            assert manager.post(base + "/plan/weights", headers=REQUEST, json=REASON | {"weights": wrong}).status_code == status
        plan = manager.post(base + "/plan/weights", headers=REQUEST, json=REASON | {"weights": weights})
        assert plan.status_code == 200, plan.text
        by_name = {item["name"]: item for item in plan.json()["candidates"]}
        assert (by_name["Ada Strong"]["overall"], by_name["Ada Strong"]["weight_covered"]) == (100.0, 20)
        assert (by_name["Bo Steady"]["overall"], by_name["Bo Steady"]["weight_covered"]) == (50.0, 20)
        # A weight never moves anyone on: both are still waiting in the written test.
        assert where(recruiter, base, bo)[0][1] == ("Aptitude test", "current")

        assert decide(manager, base, ada, written).status_code == 200
        work = link(recruiter, base, ada, home)
        assert candidate.put(work + "/answers", headers=REQUEST, json={"answers": {"notes": "Plan"}}).status_code == 200
        assert candidate.post(work + "/submit", headers=REQUEST).status_code == 200
        session = participant(manager, base, home, ada)["session"]
        assert manager.post(base + "/round-sessions/" + session["id"] + "/marks", headers=REQUEST, json=REASON | {"score": 60}).status_code == 200
        assert decide(manager, base, ada, home).status_code == 200
        assert decide(manager, base, ada, panel, scorecard={"Problem solving": 5, "Communication": 3}).status_code == 200  # 75
        ada_row = next(item for item in manager.get(base + "/plan").json()["candidates"] if item["application_id"] == ada)
        assert [item["score"] for item in ada_row["rounds"]] == [None, 100.0, 60, 75.0]
        assert (ada_row["overall"], ada_row["weight_covered"]) == (round((100 * 20 + 60 * 30 + 75 * 50) / 100, 2), 100)
        # Changing a weight after the plan is locked works and is audited.
        assert manager.post(base + "/plan/weights", headers=REQUEST, json=REASON | {"weights": {panel: None}}).status_code == 409
        assert manager.post(base + "/plan/weights", headers=REQUEST, json=REASON | {"weights": {panel: None},
                            "expected_weights": {panel: 50}}).status_code == 200
        with environment.db.connect(write=True) as connection:
            assert connection.execute("SELECT count(*) FROM audit_events WHERE action = 'plan.weights_changed'").fetchone()[0] == 2


def test_candidates_book_interview_times_from_a_private_link(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        panel = approve_plan(recruiter, manager, base, "custom", [{"kind": "live_interview", "name": "Panel interview", "interviewer": "Rhea"}])[1]["id"]
        ada, bo = (shortlisted(environment, recruiter, opening, base, name)[0] for name in ("Ada Booker", "Bo Booker"))
        slots = base + f"/rounds/{panel}/slots"
        for wrong, status in (({"starts_at": later(-1)}, 422), ({"starts_at": "2030-01-01T10:00:00"}, 422), ({"starts_at": "soon"}, 422),
                              ({"starts_at": later(48), "minutes": 5}, 422)):
            assert manager.post(slots, headers=REQUEST, json=REASON | {"minutes": 45, "location": "https://meet.example/abc"} | wrong).status_code == status
        for hours in (48, 72, 1):
            added = manager.post(slots, headers=REQUEST, json=REASON | {"starts_at": later(hours), "minutes": 45, "location": "https://meet.example/abc"})
            assert added.status_code == 201, added.text
        assert manager.post(slots, headers=REQUEST, json=REASON | {"starts_at": later(48.25), "minutes": 30, "location": "Room 2"}).status_code == 409
        schedule = added.json()["schedule"]
        first, second, soon = (slot["id"] for slot in schedule["slots"][1:] + schedule["slots"][:1])
        assert [slot["starts_at"] for slot in schedule["slots"]] == sorted(slot["starts_at"] for slot in schedule["slots"])

        assert manager.post(base + f"/applications/{ada}/rounds/{panel}/booking-link", headers=REQUEST, json=REASON | {"replace": False}).status_code == 404
        issued = recruiter.post(base + f"/applications/{ada}/rounds/{panel}/booking-link", headers=REQUEST, json=REASON | {"replace": False})
        assert issued.status_code == 201
        page = "/api" + issued.json()["path"].replace("/book/", "/book/", 1)
        view = candidate.get(page).json()
        assert view["booked"] is None and [slot["id"] for slot in view["slots"]] == [first, second]  # the slot within 2 hours is hidden
        assert "location" not in str(view["slots"])
        assert candidate.post(page, headers=REQUEST, json={"slot_id": soon}).status_code == 409
        assert candidate.get(page + "/calendar").status_code == 404
        booked = candidate.post(page, headers=REQUEST, json={"slot_id": first}).json()
        assert booked["booked"]["id"] == first and booked["booked"]["location"] == "https://meet.example/abc"
        calendar = candidate.get(page + "/calendar")
        assert calendar.headers["content-type"].startswith("text/calendar")
        assert "BEGIN:VEVENT" in calendar.text and "Panel interview" in calendar.text and "DTSTART:" in calendar.text
        # Bo can't take Ada's time; the recruiter books Bo into the other one.
        assert recruiter.post(base + f"/applications/{bo}/rounds/{panel}/booking", headers=REQUEST, json=REASON | {"slot_id": first}).status_code == 409
        assert recruiter.post(base + f"/applications/{bo}/rounds/{panel}/booking", headers=REQUEST, json=REASON | {"slot_id": second}).status_code == 200
        assert candidate.post(page, headers=REQUEST, json={"slot_id": second}).status_code == 409
        state = manager.get(base + f"/rounds/{panel}/work").json()["schedule"]
        assert {slot["id"]: slot.get("booked_by") for slot in state["slots"]} == {first: "Ada Booker", second: "Bo Booker", soon: None}
        assert manager.get(base + f"/rounds/{panel}/slots/{first}/calendar").status_code == 200
        # Cancelling Ada's time frees her to choose again.
        assert manager.post(base + f"/rounds/{panel}/slots/{first}/cancel", headers=REQUEST, json=REASON).status_code == 200
        assert candidate.get(page).json()["booked"] is None
        # After the round is decided the link no longer books anything.
        assert decide(manager, base, ada, panel).status_code == 200
        assert candidate.post(page, headers=REQUEST, json={"slot_id": soon}).status_code == 409
        erase_candidate(environment.db, bo, "operator")
        with environment.db.connect(write=True) as connection:
            assert connection.execute("SELECT count(*) FROM interview_bookings WHERE application_id = ?", (bo,)).fetchone()[0] == 0


def test_round_links_are_emailed_only_after_approval_and_only_while_current(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        rounds = approve_plan(recruiter, manager, base, "custom", ROUNDS)
        written, panel = rounds[1]["id"], rounds[3]["id"]
        publish_content(recruiter, manager, base, written, TEST)
        ada, url = shortlisted(environment, recruiter, opening, base, "Ada Mailer")
        invite = url + f"/rounds/{written}/invitation"
        assert manager.post(invite, headers=REQUEST, json=REASON).status_code == 404
        assert recruiter.post(url + f"/rounds/{panel}/invitation", headers=REQUEST, json=REASON).status_code == 409  # not in that round yet
        drafted = recruiter.post(invite, headers=REQUEST, json=REASON)
        assert drafted.status_code == 201, drafted.text
        message = next(item for item in drafted.json()["messages"] if item["id"] == drafted.json()["message_id"])
        assert message["invite_kind"] == "round" and message["decision_current"] and "invite_link_digest" not in message
        body = message["current"]["body"]
        path = re.search(r"https://testserver(/round/\S+)", body).group(1)
        assert "Aptitude test" in message["current"]["subject"] and candidate.get("/api" + path).status_code == 200
        with environment.db.connect(write=True) as connection:
            assert path.split("/")[-1] not in str(connection.execute("SELECT * FROM audit_events").fetchall())

        # The outcome email is still its own message.
        assert recruiter.post(url + "/email/messages", headers=REQUEST, json=REASON).status_code == 201
        details = recruiter.get(url + "/email").json()
        assert sorted(item["template"] for item in details["messages"]) == ["invite_round", "shortlist"]

        # A second invitation replaces the link, so the first can no longer be edited, approved or sent.
        second = recruiter.post(invite, headers=REQUEST, json=REASON).json()
        assert candidate.get("/api" + path).status_code == 404
        stale = message
        assert recruiter.post(url + f"/email/messages/{stale['id']}/approve", headers=REQUEST,
                              json=REASON | {"version_id": stale["current"]["id"]}).status_code == 409
        fresh = next(item for item in second["messages"] if item["id"] == second["message_id"])
        edited = recruiter.put(url + f"/email/messages/{fresh['id']}", headers=REQUEST, json=REASON | {
            "version_id": fresh["current"]["id"], "recipient": fresh["current"]["recipient"], "subject": fresh["current"]["subject"],
            "body": fresh["current"]["body"] + "\n\nGood luck!"})
        assert edited.status_code == 200, edited.text
        version = next(item for item in edited.json()["messages"] if item["id"] == fresh["id"])["current"]["id"]
        approved = recruiter.post(url + f"/email/messages/{fresh['id']}/approve", headers=REQUEST, json=REASON | {"version_id": version})
        assert approved.status_code == 202, approved.text
        with environment.db.connect() as connection:
            task = connection.execute("""SELECT t.* FROM tasks t JOIN email_sends s ON s.task_id = t.id JOIN email_versions v ON v.id = s.version_id
                                         WHERE v.message_id = ?""", (fresh["id"],)).fetchone()
            assert task["status"] == "queued" and task_is_current(connection, task)
        # Once the candidate submits, the queued invitation is no longer sent.
        fresh_path = re.search(r"https://testserver(/round/\S+)", fresh["current"]["body"]).group(1)
        finish_test(candidate, "/api" + fresh_path, {"0": 1})
        with environment.db.connect() as connection:
            task = connection.execute("SELECT * FROM tasks WHERE id = ?", (task["id"],)).fetchone()
            assert not task_is_current(connection, task)
        assert next(item for item in recruiter.get(url + "/email").json()["messages"] if item["id"] == fresh["id"])["decision_current"] is False

        # Booking invitations need at least one interview time.
        written_session = participant(manager, base, written, ada)["session"]
        assert manager.post(base + f"/round-sessions/{written_session['id']}/marks", headers=REQUEST,
                            json=REASON | {"marks": {"2": 0}}).status_code == 200
        assert decide(manager, base, ada, written).status_code == 200
        publish_content(recruiter, manager, base, rounds[2]["id"], TAKE_HOME)
        home = link(recruiter, base, ada, rounds[2]["id"])
        assert candidate.put(home + "/answers", headers=REQUEST, json={"answers": {"notes": "Synthetic work"}}).status_code == 200
        assert candidate.post(home + "/submit", headers=REQUEST).status_code == 200
        home_session = participant(manager, base, rounds[2]["id"], ada)["session"]
        assert manager.post(base + f"/round-sessions/{home_session['id']}/marks", headers=REQUEST,
                            json=REASON | {"score": 75}).status_code == 200
        assert decide(manager, base, ada, rounds[2]["id"]).status_code == 200
        assert recruiter.post(url + f"/rounds/{panel}/invitation", headers=REQUEST, json=REASON).status_code == 409
        manager.post(base + f"/rounds/{panel}/slots", headers=REQUEST, json=REASON | {"starts_at": later(30), "minutes": 30, "location": "Room 4"})
        booking = recruiter.post(url + f"/rounds/{panel}/invitation", headers=REQUEST, json=REASON).json()
        mail = next(item for item in booking["messages"] if item["id"] == booking["message_id"])
        assert mail["invite_kind"] == "booking" and "/book/" in mail["current"]["body"] and "Panel interview" in mail["current"]["subject"]
        erase_candidate(environment.db, ada, "operator")
        with environment.db.connect(write=True) as connection:
            assert connection.execute("SELECT count(*) FROM email_versions WHERE body LIKE '%/book/%' OR body LIKE '%/round/%'").fetchone()[0] == 0
