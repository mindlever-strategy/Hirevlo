import io
import wave

from fastapi.testclient import TestClient

from interview_mvp.privacy import erase_candidate
from test_m1 import REASON, REQUEST, environment
from test_m2 import screen
from test_m4 import decide, opening_with_policy, review, verified_application, worker


QUESTIONS = [
    {"text": "Describe a Python project you delivered.", "rubric": "Correctness and specific evidence."},
    {"text": "Explain a Kubernetes deployment issue and your approach.", "rubric": "Reasoning and applicability."},
    {"text": "How would you validate the outcome?", "rubric": "Understanding and measurements."},
]


def recording():
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(b"\0\0" * 800)
    return output.getvalue()


def test_connected_voice_assessment_and_candidate_erasure(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as outsider, TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        application, url = verified_application(environment, recruiter, base, "Voice Candidate", "Python, Kubernetes")
        rejected, rejected_url = verified_application(environment, recruiter, base, "Declined Candidate", "Python, No Kubernetes experience")
        for item, target, expected in ((application, url, "shortlist"), (rejected, rejected_url, "reject")):
            assert screen(recruiter, base, item, opening["active_criteria_id"]).status_code == 202
            assert worker(environment).run_once()
            result = review(recruiter, target)["result"]
            assert result["recommendation"] == expected
            assert decide(recruiter, target, recruiter.get(target).json(), result["id"], "approve").status_code == 201

        assessment_url = base + "/assessment"
        assert recruiter.post(url + "/assessment/link", json=REASON, headers=REQUEST).status_code == 409
        body = REASON | {"questions": QUESTIONS, "expected_version_id": None}
        draft = recruiter.post(assessment_url + "/drafts", headers=REQUEST, json=body)
        assert draft.status_code == 201, draft.text
        version_id = draft.json()["id"]
        assert recruiter.post(assessment_url + "/drafts", headers=REQUEST, json=body).status_code == 409
        published = assessment_url + "/versions/" + version_id + "/publish"
        assert recruiter.post(published, headers=REQUEST, json=REASON).status_code == 404
        assert manager.post(published, headers=REQUEST, json=REASON).status_code == 200
        assert recruiter.post(rejected_url + "/assessment/link", headers=REQUEST, json=REASON).status_code == 409
        invitation = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON)
        assert invitation.status_code == 201, invitation.text
        access = "/api" + invitation.json()["path"]
        session_id = invitation.json()["session_id"]
        assert candidate.get(invitation.json()["path"]).status_code == 200
        assert candidate.get("/assets/candidate.js").status_code == 200
        candidate_view = candidate.get(access).json()
        assert candidate_view["questions"] == [{"text": question["text"], "max_attempts": candidate_view["max_attempts"]} for question in QUESTIONS]
        assert "rubric" not in candidate_view["questions"][0]
        assert outsider.get(assessment_url).status_code == 404

        audio = recording()
        headers = REQUEST | {"Content-Type": "audio/wav", "X-Audio-Duration-Ms": "100"}
        assert candidate.put(access + "/answers/0", headers=headers, content=audio).status_code == 409
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": False}).status_code == 422
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
        assert candidate.put(access + "/answers/0", headers=headers, content=b"invalid audio").status_code == 422
        first = candidate.put(access + "/answers/0", headers=headers, content=audio)
        assert first.status_code == 200, first.text
        assert candidate.put(access + "/answers/0", headers=headers, content=audio).json()["answers"] == first.json()["answers"]
        staff_audio = assessment_url + "/sessions/" + session_id + "/answers/0/audio"
        assert recruiter.get(staff_audio).status_code == 409
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 409

        replacement = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON | {"replace": True})
        assert replacement.status_code == 201
        assert replacement.json()["session_id"] == session_id
        assert candidate.get(access).status_code == 404
        access = "/api" + replacement.json()["path"]
        assert len(candidate.get(access).json()["answers"]) == 1
        assert candidate.get(access + "/answers/0/audio").content == audio
        for index in (1, 2):
            assert candidate.put(access + "/answers/" + str(index), headers=headers, content=audio).status_code == 200
        submitted = candidate.post(access + "/submit", headers=REQUEST)
        assert submitted.status_code == 200 and submitted.json()["submitted_at"]
        assert candidate.post(access + "/submit", headers=REQUEST).json()["submitted_at"] == submitted.json()["submitted_at"]
        assert candidate.put(access + "/answers/0", headers=headers, content=audio).status_code == 409
        assert recruiter.get(staff_audio).content == audio
        assert outsider.get(staff_audio).status_code == 404
        state = manager.get(assessment_url).json()
        assert len(state["participants"]) == 1
        assert state["participants"][0]["session"]["submitted_at"]

        erase_candidate(environment.db, application["id"], "operator:authorized-test")
        assert candidate.get(access).status_code == 404
        assert recruiter.get(staff_audio).status_code == 404
        with environment.db.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM assessment_sessions").fetchone()[0] == 0
            assert connection.execute("SELECT COUNT(*) FROM assessment_answers").fetchone()[0] == 0
            assert not connection.foreign_key_violations()
