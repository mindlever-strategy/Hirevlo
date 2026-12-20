"""Regression cases from the hiring-readiness review."""

from fastapi.testclient import TestClient

from test_audio_assessment import recording
from test_configurable_assessment import answer
from test_hiring_plans import approve_plan, answer_round, approve_shortlist, publish_round, shortlisted, where
from test_identity import JPEG, PHOTO, SLOTS, latest_code, outbox_app, publish
from test_m1 import REASON, REQUEST, environment
from test_m4 import opening_with_policy
from test_phase_c import finish_test, later
from test_round_types import TEST, decide, link, participant, publish_content


def test_written_round_requires_completed_and_marked_work(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        round_id = approve_plan(recruiter, manager, base, "custom", [
            {"kind": "written_test", "name": "Written", "decided_by": "recruiter"}])[1]["id"]
        application, _ = shortlisted(environment, recruiter, opening, base, "Written Candidate")
        assert decide(recruiter, base, application, round_id).status_code == 409
        publish_content(recruiter, manager, base, round_id, TEST)
        access = link(recruiter, base, application, round_id)
        assert decide(recruiter, base, application, round_id).status_code == 409
        finish_test(candidate, access, {"0": 1, "1": 0, "2": "A response"})
        assert decide(recruiter, base, application, round_id).status_code == 409
        session = participant(recruiter, base, round_id, application)["session"]
        assert recruiter.post(base + f"/round-sessions/{session['id']}/marks", headers=REQUEST,
                              json=REASON | {"marks": {"2": 1}}).status_code == 200
        marked = participant(recruiter, base, round_id, application)["session"]["review"]
        marks_url = base + f"/round-sessions/{session['id']}/marks"
        assert recruiter.post(marks_url, headers=REQUEST, json=REASON | {"marks": {"2": 2}}).status_code == 409
        assert recruiter.post(marks_url, headers=REQUEST, json=REASON | {"marks": {"2": 2},
                              "expected_reviewed_at": marked["reviewed_at"]}).status_code == 200
        assert recruiter.post(marks_url, headers=REQUEST, json=REASON | {"marks": {"2": 3},
                              "expected_reviewed_at": marked["reviewed_at"]}).status_code == 409
        assert decide(recruiter, base, application, round_id).status_code == 200
        assert where(recruiter, base, application)[1] == "ready_for_final_review"


def book(recruiter, manager, candidate, base, application, round_id):
    slot = manager.post(base + f"/rounds/{round_id}/slots", headers=REQUEST, json=REASON | {
        "starts_at": later(48), "minutes": 30, "location": "Test room"}).json()["schedule"]["slots"][0]["id"]
    issued = recruiter.post(base + f"/applications/{application}/rounds/{round_id}/booking-link",
                            headers=REQUEST, json=REASON)
    assert issued.status_code == 201
    access = "/api" + issued.json()["path"]
    assert candidate.post(access, headers=REQUEST, json={"slot_id": slot}).status_code == 200
    return slot, access


def test_booking_prevents_hiring_plan_replacement(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        panel = approve_plan(recruiter, manager, base, "custom", [
            {"kind": "live_interview", "name": "Panel"}])[1]["id"]
        application, _ = shortlisted(environment, recruiter, opening, base, "Booking Candidate")
        slot, access = book(recruiter, manager, candidate, base, application, panel)
        draft = recruiter.post(base + "/plan/drafts", headers=REQUEST, json=REASON | {"template": "sales"}).json()
        assert draft["locked"]
        assert manager.post(base + f"/plan/{draft['draft']['id']}/approve", headers=REQUEST, json=REASON).status_code == 409
        assert candidate.get(access).json()["booked"]["id"] == slot


def test_booking_link_and_plan_approval_race(environment):
    from concurrent.futures import ThreadPoolExecutor

    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_with_policy(environment, recruiter, manager)
        panel = approve_plan(recruiter, manager, base, "custom", [
            {"kind": "live_interview", "name": "Panel"}])[1]["id"]
        application, _ = shortlisted(environment, recruiter, opening, base, "Race Candidate")
        draft = recruiter.post(base + "/plan/drafts", headers=REQUEST, json=REASON | {"template": "sales"}).json()
        with ThreadPoolExecutor(max_workers=2) as pool:
            approval = pool.submit(manager.post, base + f"/plan/{draft['draft']['id']}/approve", headers=REQUEST, json=REASON)
            booking = pool.submit(recruiter.post, base + f"/applications/{application}/rounds/{panel}/booking-link", headers=REQUEST, json=REASON)
            assert (approval.result().status_code, booking.result().status_code) in {(200, 404), (409, 201)}


def photo_session(environment, recruiter, manager, candidate, outbox, *, prep_seconds=None):
    opening, base = opening_with_policy(environment, recruiter, manager)
    publish(recruiter, manager, base, SLOTS, PHOTO | {"prep_seconds": prep_seconds})
    recruiter.post(base + "/assessment/code-email/approve", headers=REQUEST, json=REASON)
    application, url = shortlisted(environment, recruiter, opening, base, "Photo Candidate")
    issued = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).json()
    access = "/api" + issued["path"]
    assert candidate.post(access + "/code", headers=REQUEST).status_code == 200
    assert candidate.post(access + "/verify", headers=REQUEST, json={"code": latest_code(outbox)}).status_code == 200
    assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True, "photos": True}).status_code == 200
    return base, application, issued["session_id"], access


def test_untimed_photo_mode_cannot_skip_identity_capture(environment, tmp_path):
    outbox = outbox_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        base, application, session, access = photo_session(environment, recruiter, manager, candidate, outbox)
        assert answer(candidate, access, 0, recording()).status_code == 409
        for kind in ("id_document", "selfie"):
            assert candidate.put(access + "/captures/" + kind, headers=REQUEST, content=JPEG).status_code == 200
        assert answer(candidate, access, 0, recording()).status_code == 200
        assert candidate.put(access + "/captures/selfie", headers=REQUEST, content=JPEG).status_code == 409
        assert answer(candidate, access, 1, recording()).status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        with environment.db.connect(write=True) as connection:
            connection.execute("DELETE FROM identity_captures WHERE session_id = ?", (session,))
        assert manager.post(base + f"/assessment/sessions/{session}/identity-review", headers=REQUEST,
                            json={"outcome": "consistent", "reason": "No evidence"}).status_code == 409


def test_photo_finalist_requires_live_confirmation(environment, tmp_path):
    from interview_mvp.assessment_analysis import AssessmentWorker
    from test_assessment_analysis import ControlledTranscriber, controlled_evaluation

    outbox = outbox_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        base, application, session, access = photo_session(environment, recruiter, manager, candidate, outbox)
        for kind in ("id_document", "selfie"):
            assert candidate.put(access + "/captures/" + kind, headers=REQUEST, content=JPEG).status_code == 200
        for index in range(2):
            assert answer(candidate, access, index, recording()).status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        clock = [100.0]
        processor = AssessmentWorker(environment.db, ControlledTranscriber({session: [(90, .95)] * 2}),
                                     controlled_evaluation, clock=lambda: clock[0])
        for _ in range(40):
            clock[0] += 5
            processor.run_once()
        assert manager.post(base + f"/assessment/sessions/{session}/identity-review", headers=REQUEST,
                            json={"outcome": "consistent", "reason": "ID and selfie match; no stills, manually reviewed"}).status_code == 200
        rounds = manager.get(base + "/plan").json()["active"]["rounds"]
        approve_shortlist(manager, base, rounds[1]["id"])
        live = rounds[2]["id"]
        assert decide(manager, base, application, live).status_code == 409
        assert manager.post(base + f"/applications/{application}/identity/confirm", headers=REQUEST,
                            json=REASON | {"round_id": live}).status_code == 200
        assert decide(manager, base, application, live).status_code == 200


def test_assessment_republication_cannot_displace_completed_round(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        voice, live = [r["id"] for r in recruiter.get(base + "/plan").json()["active"]["rounds"][1:]]
        publish_round(recruiter, manager, base, voice)
        person = shortlisted(environment, recruiter, opening, base, "Reviewed Candidate")
        answer_round(environment, recruiter, candidate, [person], [90])
        approve_shortlist(manager, base, voice)
        assert decide(manager, base, person[0], live).status_code == 200
        previous = where(recruiter, base, person[0])
        version = recruiter.get(base + "/assessment").json()["latest"]
        draft = recruiter.post(base + "/assessment/drafts", headers=REQUEST, json=REASON | {
            "questions": SLOTS, "expected_version_id": version["id"], "round_id": voice}).json()
        assert manager.post(base + f"/assessment/versions/{draft['id']}/publish", headers=REQUEST, json=REASON).status_code == 409
        assert where(recruiter, base, person[0]) == previous
        # An old deployment could have published an unused revision despite existing work.
        from interview_mvp.database import timestamp
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE assessment_versions SET approved_by = ?, approved_at = ? WHERE id = ?",
                               (environment.ids["manager"], timestamp(), draft["id"]))
        assert where(recruiter, base, person[0]) == previous
        assert recruiter.get(base + "/assessment").json()["published"]["id"] == version["id"]


def test_stale_shortlist_blocks_decisions_and_preserves_booking(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        voice, live = [r["id"] for r in recruiter.get(base + "/plan").json()["active"]["rounds"][1:]]
        publish_round(recruiter, manager, base, voice)
        people = [shortlisted(environment, recruiter, opening, base, name) for name in ("Avery Quartz", "Bailey Stone", "Casey Grove")]
        answer_round(environment, recruiter, candidate, people, [90, 80, 70])
        approve_shortlist(manager, base, voice)
        slot, access = book(recruiter, manager, candidate, base, people[0][0], live)
        comparison = manager.get(base + "/assessment/evaluation").json()
        first = next(item for item in comparison["candidates"] if item["application_id"] == people[0][0])
        for index in range(2):
            response = manager.post(base + f"/assessment/sessions/{first['session_id']}/answers/{index}/review",
                                    headers=REQUEST, json=REASON | {"score": 1})
            assert response.status_code == 200
        comparison = response.json()
        assert not comparison["approved"]["snapshot_current"]
        review_url = base + f"/assessment/sessions/{first['session_id']}/answers/0/review"
        assert manager.post(review_url, headers=REQUEST, json=REASON | {"score": 100}).status_code == 409
        assert candidate.get(access).json()["booked"]["id"] == slot
        assert decide(manager, base, people[0][0], live).status_code == 409
        request = REASON | {"snapshot": comparison["snapshot"], "session_ids": comparison["recommended"], "round_id": voice}
        assert manager.post(base + "/assessment/finalists/approve", headers=REQUEST, json=request).status_code == 409
        assert candidate.get(access).json()["booked"]["id"] == slot
        assert candidate.post(access, headers=REQUEST, json={"slot_id": slot}).status_code == 409
        revoke = base + f"/applications/{people[0][0]}/rounds/{live}/booking/revoke"
        assert recruiter.post(revoke, headers=REQUEST, json=REASON).status_code == 200
        assert recruiter.post(revoke, headers=REQUEST, json=REASON).status_code == 200
        assert candidate.get(access).status_code == 404
        work = manager.get(base + f"/rounds/{live}/work").json()
        assert not work["schedule"]["slots"][0].get("booked_by")
        assert manager.post(base + "/assessment/finalists/approve", headers=REQUEST, json=request).status_code == 200
        messages = recruiter.get(people[0][1] + "/email").json()["messages"]
        cancelled = [item for item in messages if item["template"] == "booking_cancelled"]
        assert len(cancelled) == 1 and cancelled[0]["decision_current"]
        notice = cancelled[0]
        assert recruiter.post(people[0][1] + f"/email/messages/{notice['id']}/approve", headers=REQUEST,
                              json=REASON | {"version_id": notice["current"]["id"]}).status_code == 202
        from interview_mvp.workflow import task_is_current
        with environment.db.connect() as connection:
            task = connection.execute("""SELECT t.* FROM tasks t JOIN email_sends s ON s.task_id = t.id
                WHERE s.version_id = ?""", (notice["current"]["id"],)).fetchone()
            assert task_is_current(connection, task)


def test_legacy_incomplete_advance_is_reported_and_blocks_later_round(environment):
    from interview_mvp.database import identifier, timestamp
    from interview_mvp.readiness import workflow_exceptions

    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_with_policy(environment, recruiter, manager)
        rounds = approve_plan(recruiter, manager, base, "custom", [
            {"kind": "written_test", "name": "Written"}, {"kind": "live_interview", "name": "Panel"}])
        written, panel = rounds[1]["id"], rounds[2]["id"]
        application, _ = shortlisted(environment, recruiter, opening, base, "Legacy Candidate")
        with environment.db.connect(write=True) as connection:
            connection.execute("""INSERT INTO round_decisions (id, application_id, round_id, outcome, decided_by, decided_at, justification)
                                  VALUES (?, ?, ?, 'advance', ?, ?, ?)""",
                               (identifier(), application, written, environment.ids["manager"], timestamp(), "Historical erroneous advance"))
        on_sqlite = environment.db.dialect == "sqlite"
        before = environment.db.path.read_bytes() if on_sqlite else None
        report = workflow_exceptions(environment.db.path if on_sqlite else environment.db)   # a file path or a Database
        assert report["counts"]["incomplete_advances"] == 1
        assert not on_sqlite or environment.db.path.read_bytes() == before
        assert decide(manager, base, application, panel).status_code == 409
