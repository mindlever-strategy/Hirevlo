"""Milestone 2: emailed codes on every candidate link, safe recording uploads, recovery and the written alternative."""

import io
import wave

from fastapi.testclient import TestClient
import pytest

from test_audio_assessment import recording
from test_hiring_plans import approve_plan, shortlisted
from test_identity import SLOTS, latest_code, outbox_app, publish, shortlisted as voice_shortlisted
from test_interview_panels import assign
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m4 import opening_with_policy
from test_phase_c import later
from test_round_types import SCORECARD, TEST, link, participant, publish_content

SETTINGS = {"finalist_count": 1, "max_recording_seconds": 30, "max_attempts": 1, "access_days": 2, "identity_mode": "link", "prep_seconds": None}
WRITTEN = [{"kind": "written_test", "name": "Written test"}]


def wav(seconds, rate=8000):
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(b"\0\0" * int(seconds * rate))
    return output.getvalue()


def approve_code_email(recruiter, base):
    assert recruiter.post(base + "/assessment/code-email/approve", headers=REQUEST, json=REASON).json()["approved"]


def verify(candidate, outbox, page):
    assert candidate.post(page + "/code", headers=REQUEST).status_code == 200
    verified = candidate.post(page + "/verify", headers=REQUEST, json={"code": latest_code(outbox)})
    assert verified.status_code == 200, verified.text
    return verified.json()


def test_round_links_need_an_emailed_code_that_belongs_to_that_link(environment, tmp_path):
    outbox = outbox_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate, \
            TestClient(environment.app, base_url="https://testserver") as forwarded:
        opening, base = opening_with_policy(environment, recruiter, manager, verified_access=True)
        round_id = approve_plan(recruiter, manager, base, "custom", WRITTEN)[1]["id"]
        publish_content(recruiter, manager, base, round_id, TEST)
        application, _ = shortlisted(environment, recruiter, opening, base, "Ada Coded")
        # The first link can't be issued until the one-off verification email template is approved.
        assert recruiter.post(base + f"/applications/{application}/rounds/{round_id}/link", headers=REQUEST,
                              json=REASON | {"replace": False}).status_code == 409
        approve_code_email(recruiter, base)
        page = link(recruiter, base, application, round_id)

        prompt = candidate.get(page).json()
        assert prompt["verification_required"] is True and "content" not in prompt and prompt["email_hint"].startswith("a")
        for action in (lambda: candidate.post(page + "/start", headers=REQUEST),
                       lambda: candidate.put(page + "/answers", headers=REQUEST, json={"answers": {"0": 1}}),
                       lambda: candidate.post(page + "/submit", headers=REQUEST)):
            assert action().status_code == 401
        assert candidate.post(page + "/verify", headers=REQUEST, json={"code": "123456"}).status_code == 409  # no code requested yet
        assert candidate.post(page + "/code", headers=REQUEST).status_code == 200
        wrong = "000000" if latest_code(outbox) != "000000" else "111111"
        assert candidate.post(page + "/verify", headers=REQUEST, json={"code": wrong}).status_code == 422
        assert candidate.get(page).json()["verification_required"] is True
        opened = candidate.post(page + "/verify", headers=REQUEST, json={"code": latest_code(outbox)})
        assert opened.status_code == 200 and opened.json()["kind"] == "written_test"
        # The candidate sees the deadline in UTC (the page shows it in their own zone), never scores or rubrics.
        assert opened.json()["next_deadline"]["round"] == "Written test" and opened.json()["next_deadline"]["due_at"].endswith("+00:00")
        assert opened.json()["time_zone"] == "UTC" and opened.json()["receipts"] == [] and "pass_mark" not in str(opened.json()["next_deadline"])
        assert candidate.post(page + "/start", headers=REQUEST).status_code == 200
        # The verified browser cookie is scoped to this link; a forwarded copy of the link needs its own code.
        assert forwarded.get(page).json()["verification_required"] is True
        assert forwarded.post(page + "/start", headers=REQUEST).status_code == 401

        # A replacement link invalidates the old one and the old verification.
        second = link(recruiter, base, application, round_id, replace=True)
        assert candidate.get(page).status_code == 404
        assert candidate.get(second).json()["verification_required"] is True
        with environment.db.connect(write=True) as connection:
            assert connection.execute("SELECT count(*) FROM audit_events WHERE action='identity.link_verified'").fetchone()[0] == 1
            assert latest_code(outbox) not in str(connection.execute("SELECT * FROM audit_events").fetchall())

        # Three codes an hour per candidate and purpose, however many links they hold.
        assert candidate.post(second + "/code", headers=REQUEST).status_code == 200
        assert candidate.post(second + "/code", headers=REQUEST).status_code == 200
        assert candidate.post(second + "/code", headers=REQUEST).status_code == 429


def test_booking_links_need_a_code_before_a_time_can_be_chosen(environment, tmp_path):
    outbox = outbox_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as interviewer, TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager, verified_access=True)
        round_id = approve_plan(recruiter, manager, base, "custom", [{"kind": "live_interview", "name": "Panel interview"}])[1]["id"]
        application, _ = shortlisted(environment, recruiter, opening, base, "Ada Booker")
        approve_code_email(recruiter, base)
        # With verified access, times can't be offered until someone is assigned to interview.
        assert manager.post(base + f"/rounds/{round_id}/slots", headers=REQUEST, json=REASON | {
            "starts_at": later(72), "minutes": 30, "location": "Room 9"}).status_code == 409
        assert assign(manager, base, round_id).status_code == 200
        assert manager.post(base + f"/rounds/{round_id}/slots", headers=REQUEST, json=REASON | {
            "starts_at": later(72), "minutes": 30, "location": "Room 9"}).status_code == 201
        slot = manager.get(base + f"/rounds/{round_id}/work").json()["schedule"]["slots"][0]["id"]
        assert interviewer.post(f"/api/interviews/{round_id}/slots/{slot}/confirm", headers=REQUEST, json=REASON).status_code == 200
        assert recruiter.post(base + f"/rounds/{round_id}/slots/{slot}/external-check", headers=REQUEST, json=REASON).status_code == 200
        page = "/api" + recruiter.post(base + f"/applications/{application}/rounds/{round_id}/booking-link", headers=REQUEST,
                                       json=REASON | {"replace": False}).json()["path"]
        assert candidate.get(page).json()["verification_required"] is True
        assert candidate.post(page, headers=REQUEST, json={"slot_id": slot}).status_code == 401
        assert candidate.get(page + "/calendar").status_code == 401
        verify(candidate, outbox, page)
        chosen = candidate.post(page, headers=REQUEST, json={"slot_id": slot})
        assert chosen.status_code == 200 and chosen.json()["hold_until"] is not None  # reserved until the interviewer confirms
        assert chosen.json()["booked"]["id"] == slot
        cancelled = candidate.post(page + "/cancel", headers=REQUEST)
        assert cancelled.status_code == 200 and cancelled.json()["booked"] is None


def test_uploads_are_decoded_retried_safely_and_recoverable(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        publish(recruiter, manager, base, SLOTS, SETTINGS)
        application, url = voice_shortlisted(environment, recruiter, base, opening, "Ada Recorder")
        issued = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).json()
        access, session_id = "/api" + issued["path"], issued["session_id"]
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200

        def upload(index, audio, attempt="a1", mime="audio/wav", duration=100):
            headers = {"content-type": mime, "x-audio-duration-ms": str(duration)} | ({"x-attempt-id": attempt} if attempt else {})
            return candidate.put(f"{access}/answers/{index}", headers=headers | REQUEST, content=audio)

        # Bad media: a truncated WAV, audio longer than the allowed time, and a mismatched container.
        assert upload(0, recording()[:-40]).status_code == 422
        assert upload(0, wav(31)).status_code == 422
        assert upload(0, b"not audio", mime="audio/webm").status_code == 422
        assert upload(0, recording(), duration=40_000).status_code == 422
        first = upload(0, recording())
        assert first.status_code == 200, first.text
        # A retry after a lost response reuses the attempt id and doesn't use another attempt.
        assert upload(0, recording()).status_code == 200
        assert upload(0, wav(0.2)).status_code == 409  # same attempt id, different recording
        # The single permitted attempt is used up; a new recording is refused until recruiting grants a replacement.
        assert upload(0, wav(0.2), attempt="a2").status_code == 409
        grant = base + f"/assessment/sessions/{session_id}/recover"
        assert manager.post(grant, headers=REQUEST, json=REASON | {"question_index": 0, "extra_attempts": 1}).status_code == 404
        assert recruiter.post(grant, headers=REQUEST, json=REASON | {"extra_attempts": 1}).status_code == 422
        assert recruiter.post(grant, headers=REQUEST, json=REASON | {"question_index": 0}).status_code == 409
        assert recruiter.post(grant, headers=REQUEST, json=REASON | {"question_index": 7, "extra_attempts": 1}).status_code == 404
        assert recruiter.post(grant, headers=REQUEST, json=REASON | {"question_index": 0, "extra_attempts": 1}).status_code == 200
        assert upload(0, wav(0.2), attempt="a2").status_code == 200
        with environment.db.connect(write=True) as connection:
            assert connection.execute("SELECT attempts FROM assessment_answers WHERE session_id=? AND question_index=0", (session_id,)).fetchone()[0] == 2
            audit = connection.execute("SELECT count(*) FROM audit_events WHERE action='assessment.recovery_granted'").fetchone()[0]
            assert audit == 1
        assert upload(1, recording(), attempt="b1").status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        assert recruiter.post(grant, headers=REQUEST, json=REASON | {"question_index": 0, "extra_attempts": 1}).status_code == 409


def test_an_approved_written_alternative_replaces_recording(environment, tmp_path):
    outbox = outbox_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        publish(recruiter, manager, base, SLOTS, SETTINGS)
        application, url = voice_shortlisted(environment, recruiter, base, opening, "Ada Writer")
        issued = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).json()
        access, session_id = "/api" + issued["path"], issued["session_id"]
        grant = base + f"/assessment/sessions/{session_id}/accommodation"
        assert recruiter.post(grant, headers=REQUEST, json=REASON).status_code == 404  # a hiring manager approves it
        assert manager.post(grant, headers=REQUEST, json=REASON).status_code == 409  # the code email isn't approved yet
        approve_code_email(recruiter, base)
        assert manager.post(grant, headers=REQUEST, json=REASON).json() == {"response_mode": "text"}
        assert manager.post(grant, headers=REQUEST, json=REASON).json() == {"response_mode": "text"}

        view = candidate.get(access).json()
        assert view["verification_required"] is True
        verify(candidate, outbox, access)
        view = candidate.get(access).json()
        assert view["response_mode"] == "text"
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
        audio = candidate.put(access + "/answers/0", headers={"content-type": "audio/wav", "x-audio-duration-ms": "100"} | REQUEST, content=recording())
        assert audio.status_code == 409
        for index in range(len(view["questions"])):
            assert candidate.put(f"{access}/answers/{index}/text", headers=REQUEST, json={"response": f"Answer {index}"}).status_code == 200
        assert candidate.put(access + "/answers/0/text", headers=REQUEST, json={"response": "   "}).status_code == 422
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        # Once work exists the method can't be changed, and the approver is on record.
        with environment.db.connect(write=True) as connection:
            row = connection.execute("SELECT response_mode,accommodation_by FROM assessment_sessions WHERE id=?", (session_id,)).fetchone()
            assert tuple(row) == ("text", environment.ids["manager"])
            assert connection.execute("SELECT count(*) FROM assessment_text_answers WHERE session_id=?", (session_id,)).fetchone()[0] == len(view["questions"])


def test_reminders_and_candidate_access_settings(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        round_id = approve_plan(recruiter, manager, base, "custom", WRITTEN)[1]["id"]
        publish_content(recruiter, manager, base, round_id, TEST)
        application, _ = shortlisted(environment, recruiter, opening, base, "Ada Reminded")
        page = link(recruiter, base, application, round_id)
        session = participant(manager, base, round_id, application)["session"]
        reminder = base + f"/applications/{application}/reminder"
        payload = REASON | {"kind": "round", "session_id": session["id"]}
        assert manager.post(reminder, headers=REQUEST, json=payload).status_code == 404
        first = recruiter.post(reminder, headers=REQUEST, json=payload)
        assert first.status_code == 200, first.text
        assert recruiter.post(reminder, headers=REQUEST, json=payload).json() == first.json()  # one draft a day
        assert recruiter.post(reminder, headers=REQUEST, json=payload | {"session_id": "unknown"}).status_code == 404
        assert candidate.post(page + "/start", headers=REQUEST).status_code == 200
        assert candidate.put(page + "/answers", headers=REQUEST, json={"answers": {"0": 1, "1": 0, "2": "Answer"}}).status_code == 200
        assert candidate.post(page + "/submit", headers=REQUEST).status_code == 200
        receipt = candidate.get(page).json()
        assert [item["round"] for item in receipt["receipts"]] == ["Written test"] and receipt["next_deadline"] is None
        assert recruiter.post(reminder, headers=REQUEST, json=payload).status_code == 409  # nothing is pending any more

        settings = base + "/candidate-access"
        assert manager.post(settings, headers=REQUEST, json=REASON | {"support_email": "help@example.test"}).status_code == 404
        assert recruiter.post(settings, headers=REQUEST, json=REASON | {"support_email": "not-an-address"}).status_code == 422
        saved = recruiter.post(settings, headers=REQUEST, json=REASON | {"support_email": "help@example.test", "require_code": True})
        assert saved.json() == {"support_email": "help@example.test", "candidate_access_mode": "email_code"}
        # Codes can be switched on but not off for an opening that already uses them.
        again = recruiter.post(settings, headers=REQUEST, json=REASON | {"support_email": "help@example.test", "require_code": False})
        assert again.json()["candidate_access_mode"] == "email_code"


@pytest.mark.sqlite_only
def test_the_upgraded_schema_is_consistent(environment):
    with environment.db.connect(write=True) as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] >= 17
        assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        columns = {row[1] for row in connection.execute("PRAGMA table_info(openings)")}
        assert {"closed_at", "support_email", "candidate_access_mode", "created_at", "active_plan_id", "final_round_title"} <= columns
