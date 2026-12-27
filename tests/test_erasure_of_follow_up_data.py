"""Erasing a candidate removes the follow-up set, recordings, transcripts and findings (Requirement 11.2)."""
import json

from fastapi.testclient import TestClient

from interview_mvp.privacy import erase_candidate
from test_audio_assessment import QUESTIONS, recording
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m2 import screen
from test_m4 import decide, opening_with_policy, review, verified_application, worker

CORE = 2
FOLLOW_UP = {"criterion_id": "competency-1", "label": "Customer handling", "prompt": "Which tasks did you handle on your own?",
             "rubric": "Customer handling", "result_id": "r1", "guide_digest": "d1"}


def count(connection, table):
    return connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def test_erasure_removes_follow_up_set_recordings_transcripts_and_findings(environment):  # noqa: F811
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        assessment = base + "/assessment"
        draft = recruiter.post(assessment + "/drafts", headers=REQUEST,
                               json=REASON | {"questions": QUESTIONS[:CORE], "expected_version_id": None}).json()
        assert manager.post(assessment + "/versions/" + draft["id"] + "/publish", headers=REQUEST, json=REASON).status_code == 200
        application, url = verified_application(environment, recruiter, base, "Follow Up Candidate", "Python, Kubernetes")
        assert screen(recruiter, base, application, opening["active_criteria_id"]).status_code == 202
        assert worker(environment).run_once()
        result = review(recruiter, url)["result"]
        assert decide(recruiter, url, recruiter.get(url).json(), result["id"], "approve").status_code == 201
        invitation = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).json()
        session_id = invitation["session_id"]
        access = "/api" + invitation["path"]
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE assessment_sessions SET clarifications = ? WHERE id = ?",
                               (json.dumps([FOLLOW_UP]), session_id))
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
        headers = REQUEST | {"Content-Type": "audio/wav", "X-Audio-Duration-Ms": "100"}
        for index in range(CORE + 1):
            assert candidate.put(access + f"/answers/{index}", headers=headers, content=recording()).status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        with environment.db.connect(write=True) as connection:
            connection.execute("""UPDATE assessment_analysis SET status = 'completed', transcript = 'I handled the till on my own.'
                                  WHERE session_id = ? AND question_index = ?""", (session_id, CORE))
            assert connection.execute("SELECT COUNT(*) FROM assessment_analysis WHERE session_id = ? AND question_index = ?",
                                      (session_id, CORE)).fetchone()[0] == 1
            connection.execute("""INSERT INTO clarification_findings (session_id, question_index, criterion_id, outcome, quote, rationale, created_at)
                                  VALUES (?, ?, 'competency-1', 'shown', 'handled the till', 'Direct experience.', '2026-01-01T00:00:00Z')""",
                               (session_id, CORE))
        with environment.db.connect() as connection:
            stored = connection.execute("SELECT clarifications FROM assessment_sessions WHERE id = ?", (session_id,)).fetchone()[0]
            assert json.loads(stored) == [FOLLOW_UP]
            assert count(connection, "assessment_answers") == CORE + 1
            assert count(connection, "clarification_findings") == 1

        erase_candidate(environment.db, application["id"], "operator:authorized-test")

        assert candidate.get(access).status_code == 404
        with environment.db.connect() as connection:
            for table in ("assessment_sessions", "assessment_answers", "assessment_analysis", "clarification_findings"):
                assert count(connection, table) == 0, table
            assert not connection.foreign_key_violations()
