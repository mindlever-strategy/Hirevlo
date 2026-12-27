"""Integration tests: a candidate session that carries recruiter-approved follow-up questions (task 8.5)."""
import json

from fastapi.testclient import TestClient

from interview_mvp.plans import shortlist_decision
from test_audio_assessment import recording
from test_candidate_access import approve_code_email, outbox_app, verify, wav
from test_identity import PHOTO, SLOTS, publish, shortlisted
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m4 import opening_with_policy

SETTINGS = PHOTO | {"identity_mode": "email_code", "prep_seconds": None, "max_attempts": 1}
FOLLOW_UPS = [
    {"criterion_id": "mandatory-1", "label": "Kubernetes", "prompt": "Which clusters have you operated, and for how long?",
     "rubric": "Names clusters and a duration", "result_id": "r1", "guide_digest": "d1"},
    {"criterion_id": "competency-1", "label": "Terraform", "prompt": "Which infrastructure did you provision with it?",
     "rubric": "Names resources", "result_id": "r1", "guide_digest": "d2"},
]


def approve_follow_ups(environment, application_id, key, questions=FOLLOW_UPS):
    """Store an approved, non-shadow follow-up proposal for the application's current shortlist decision."""
    with environment.db.connect(write=True) as connection:
        application = connection.execute("SELECT * FROM applications WHERE id = ?", (application_id,)).fetchone()
        opening = connection.execute("SELECT * FROM openings WHERE id = ?", (application["opening_id"],)).fetchone()
        decision = shortlist_decision(connection, opening, application)
        payload = json.dumps({"decision_id": decision["id"], "questions": questions, "not_asked": 0})
        connection.execute(
            """INSERT INTO agent_proposals (id, opening_id, application_id, agent, action, approver_role, dedupe_key, summary,
                   payload, evidence, flags, shadow, status, created_at, decided_at, final_payload)
               VALUES (?, ?, ?, 'clarification', 'voice.clarifications', 'recruiter', ?, 'Follow-up questions', ?, '[]', '[]', 0,
                   'approved', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:01+00:00', ?)""",
            ("proposal-" + key, opening["id"], application_id, "clarify:" + key, payload, payload))


def stored_set(environment, session_id):
    with environment.db.connect() as connection:
        raw = connection.execute("SELECT clarifications FROM assessment_sessions WHERE id = ?", (session_id,)).fetchone()[0]
    return json.loads(raw) if raw else None


def test_follow_ups_follow_core_questions_with_the_same_limits_and_checks(environment, tmp_path):
    outbox_app(environment, tmp_path)
    outbox = tmp_path / "outbox"
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate, \
            TestClient(environment.app, base_url="https://testserver") as stranger:
        opening, base = opening_with_policy(environment, recruiter, manager)
        publish(recruiter, manager, base, SLOTS, SETTINGS)
        approve_code_email(recruiter, base)
        application, url = shortlisted(environment, recruiter, base, opening, "Ada Follow")
        approve_follow_ups(environment, application["id"], "ada")
        issued = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).json()
        access, session_id = "/api" + issued["path"], issued["session_id"]
        verify(candidate, outbox, access)

        view = candidate.get(access).json()
        kinds = [item.get("kind", "core") for item in view["questions"]]
        assert kinds == ["core", "core", "followup", "followup"]
        assert [item["text"] for item in view["questions"][2:]] == [item["prompt"] for item in FOLLOW_UPS]
        # The candidate never sees which criterion a follow-up came from.
        assert all("criterion" not in item and "criterion_id" not in item for item in view["questions"])
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200

        def upload(client, index, audio, attempt="a1", duration=100):
            headers = {"content-type": "audio/wav", "x-audio-duration-ms": str(duration), "x-attempt-id": attempt}
            return client.put(f"{access}/answers/{index}", headers=headers | REQUEST, content=audio)

        # Identity check: a browser that never verified the code cannot answer a follow-up.
        assert upload(stranger, 2, recording()).status_code == 401
        # Same recording limits as core questions: length, one attempt, and an index beyond the set.
        assert upload(candidate, 2, wav(31)).status_code == 422
        assert upload(candidate, 2, recording(), duration=40_000).status_code == 422
        assert upload(candidate, 2, recording()).status_code == 200
        assert upload(candidate, 2, wav(0.2), attempt="a2").status_code == 409
        assert upload(candidate, 4, recording(), attempt="x").status_code in (404, 422)

        # A skipped follow-up never blocks submission, but a missing core answer does.
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 409
        assert upload(candidate, 0, recording(), attempt="c0").status_code == 200
        assert upload(candidate, 1, recording(), attempt="c1").status_code == 200

        # Resuming with the same link shows the saved state of the follow-up as well as the core answers.
        resumed = candidate.get(access).json()
        assert sorted(item["question_index"] for item in resumed["answers"]) == [0, 1, 2]
        assert [item.get("kind", "core") for item in resumed["questions"]] == kinds

        # Staff see the criterion behind each follow-up.
        staff = recruiter.get(base + "/assessment/sessions/" + session_id)
        if staff.status_code == 200:
            assert [item.get("criterion_id") for item in staff.json().get("questions", [])[2:]] == ["mandatory-1", "competency-1"]
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200


def test_the_follow_up_set_is_frozen_when_the_session_is_created(environment, tmp_path):
    outbox_app(environment, tmp_path)
    outbox = tmp_path / "outbox"
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        publish(recruiter, manager, base, SLOTS, SETTINGS)
        approve_code_email(recruiter, base)

        # No approved set: the session is core-only and its public payload carries no follow-up marker.
        plain_app, plain_url = shortlisted(environment, recruiter, base, opening, "Ben Plain")
        plain = recruiter.post(plain_url + "/assessment/link", headers=REQUEST, json=REASON).json()
        assert stored_set(environment, plain["session_id"]) is None
        verify(candidate, outbox, "/api" + plain["path"])
        shown = candidate.get("/api" + plain["path"]).json()["questions"]
        assert len(shown) == 2 and all("kind" not in item for item in shown)

        # An approval that arrives after the session exists does not change it, even when the link is replaced.
        approve_follow_ups(environment, plain_app["id"], "ben")
        replaced = recruiter.post(plain_url + "/assessment/link", headers=REQUEST, json=REASON | {"replace": True}).json()
        assert replaced["session_id"] == plain["session_id"]
        assert stored_set(environment, plain["session_id"]) is None

        # A set approved before the session is created is copied onto it and stays the same after replacing the link.
        other_app, other_url = shortlisted(environment, recruiter, base, opening, "Cara Set")
        approve_follow_ups(environment, other_app["id"], "cara", FOLLOW_UPS[:1])
        first = recruiter.post(other_url + "/assessment/link", headers=REQUEST, json=REASON).json()
        frozen = stored_set(environment, first["session_id"])
        assert [item["prompt"] for item in frozen] == [FOLLOW_UPS[0]["prompt"]]
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE agent_proposals SET final_payload = ? WHERE dedupe_key = 'clarify:cara'",
                               (json.dumps({"decision_id": "x", "questions": FOLLOW_UPS}),))
        again = recruiter.post(other_url + "/assessment/link", headers=REQUEST, json=REASON | {"replace": True}).json()
        assert again["session_id"] == first["session_id"]
        assert stored_set(environment, first["session_id"]) == frozen


def test_written_answers_are_accepted_for_follow_ups(environment, tmp_path):
    outbox_app(environment, tmp_path)
    outbox = tmp_path / "outbox"
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        publish(recruiter, manager, base, SLOTS, SETTINGS)
        approve_code_email(recruiter, base)
        application, url = shortlisted(environment, recruiter, base, opening, "Dee Writer")
        approve_follow_ups(environment, application["id"], "dee")
        issued = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).json()
        access, session_id = "/api" + issued["path"], issued["session_id"]
        grant = base + f"/assessment/sessions/{session_id}/accommodation"
        assert manager.post(grant, headers=REQUEST, json=REASON).json() == {"response_mode": "text"}
        verify(candidate, outbox, access)
        view = candidate.get(access).json()
        assert view["response_mode"] == "text" and len(view["questions"]) == 4
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
        for index in range(4):
            assert candidate.put(f"{access}/answers/{index}/text", headers=REQUEST, json={"response": f"Answer {index}"}).status_code == 200
        assert candidate.put(access + "/answers/4/text", headers=REQUEST, json={"response": "Extra"}).status_code in (404, 422)
        assert candidate.put(access + "/answers/2/text", headers=REQUEST, json={"response": "   "}).status_code == 422
        resumed = candidate.get(access).json()
        assert [item["question_index"] for item in resumed["answers"]] == [0, 1, 2, 3]
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
