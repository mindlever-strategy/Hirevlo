"""Property 14: follow-up answers never change the core score."""
import json
import uuid

import pytest
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, given, settings, strategies as st

from interview_mvp.assessment_ai import AnswerEvaluation, EvaluatedAnswer, Transcript
from interview_mvp.assessment_analysis import AssessmentWorker, _comparison
from test_audio_assessment import QUESTIONS, recording
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m2 import screen
from test_m4 import decide, opening_with_policy, review, verified_application, worker

CORE = 2


class Scripted:
    transcriber_id = "scripted"
    requires_cleanup = False
    bucket = "b"
    region = "us-east-1"

    def __init__(self, scores):
        self.scores = scores

    def poll(self, job):
        _, _, session, index, _ = job.name.split("-")
        score, confidence = self.scores[session][int(index)]
        return Transcript(f"Synthetic answer evidence for {score} points.", confidence, None)

    def cleanup(self, job):
        pass


def evaluate(question, rubric, transcript):
    return EvaluatedAnswer(AnswerEvaluation(score=int(transcript.split()[-2]), rationale="Scripted", evidence_quotes=[transcript],
                                            strengths=["Evidence"], gaps=[], requires_review=False), "scripted-model")


def core_view(comparison):
    """Everything the Core_Score, ranking and snapshot are made of."""
    return {"recommended": comparison["recommended"], "snapshot": comparison["snapshot"], "tie": comparison["tie_at_cutoff"],
            "candidates": [{key: item[key] for key in ("session_id", "score", "rank", "missed", "answers", "submitted_at")}
                           for item in comparison["candidates"]]}


follow_up = st.fixed_dictionaries({
    "answered": st.booleans(),
    "analysis_score": st.one_of(st.none(), st.integers(0, 100)),
    "status": st.sampled_from(["queued", "completed", "failed"]),
    "finding": st.one_of(st.none(), st.sampled_from(["shown", "partly_shown", "not_shown", "unclear"])),
})
follow_ups = st.lists(follow_up, min_size=0, max_size=3)


@pytest.fixture
def scenario(environment):  # noqa: F811
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        assessment = base + "/assessment"
        draft = recruiter.post(assessment + "/drafts", headers=REQUEST, json=REASON | {"questions": QUESTIONS[:CORE], "expected_version_id": None}).json()
        assert manager.post(assessment + "/versions/" + draft["id"] + "/publish", headers=REQUEST, json=REASON).status_code == 200
        scores, sessions = {}, []
        for name, answer_scores in [("Avery Quartz", [(90, .95), (80, .95)]), ("Bailey Stone", [(70, .95), (60, .95)])]:
            application, url = verified_application(environment, recruiter, base, name, "Python, Kubernetes")
            assert screen(recruiter, base, application, opening["active_criteria_id"]).status_code == 202
            assert worker(environment).run_once()
            result = review(recruiter, url)["result"]
            assert decide(recruiter, url, recruiter.get(url).json(), result["id"], "approve").status_code == 201
            invitation = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).json()
            sessions.append(invitation["session_id"])
            scores[invitation["session_id"]] = answer_scores
            access = "/api" + invitation["path"]
            assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
            for index in range(CORE):
                assert candidate.put(access + f"/answers/{index}", headers=REQUEST | {"Content-Type": "audio/wav", "X-Audio-Duration-Ms": "100"},
                                     content=recording()).status_code == 200
            assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        processor = AssessmentWorker(environment.db, Scripted(scores), evaluate, clock=lambda: 1000.0)
        for _ in range(60):
            processor.run_once()
        with environment.db.connect() as connection:
            opening_row = connection.execute("SELECT * FROM openings WHERE id = ?", (opening["id"],)).fetchone()
            baseline = core_view(_comparison(connection, opening_row))
        assert all(item["score"] is not None for item in baseline["candidates"])
        yield environment, opening["id"], sessions, baseline


# Feature: evidence-guides-and-clarification-questions, Property 14: Follow-up answers never change the core score
# **Validates: Requirements 8.1, 8.2, 8.6**
def test_follow_up_answers_never_change_the_core_score(scenario):
    environment, opening_id, sessions, baseline = scenario

    class Rollback(Exception):
        pass

    @settings(max_examples=100, deadline=None, suppress_health_check=list(HealthCheck))
    @given(first=follow_ups, second=follow_ups)
    def check(first, second):
        try:
            with environment.db.connect(write=True) as connection:
                for session_id, items in zip(sessions, (first, second)):
                    connection.execute("UPDATE assessment_sessions SET clarifications = ? WHERE id = ?", (json.dumps([
                        {"criterion_id": f"competency-{n}", "label": f"Criterion {n}", "prompt": f"Question {n}?"}
                        for n, _ in enumerate(items, 1)]) if items else None, session_id))
                    for offset, item in enumerate(items):
                        index = CORE + offset
                        if item["answered"] and index <= 3:
                            connection.execute("""INSERT INTO assessment_answers (session_id, question_index, mime_type, duration_ms, audio, digest, saved_at)
                                                  VALUES (?, ?, 'audio/wav', 100, ?, ?, '2026-01-01T00:00:00Z')""",
                                               (session_id, index, b"x", uuid.uuid4().hex))
                            connection.execute("""INSERT INTO assessment_analysis (session_id, question_index, operation_id, status, transcript, score)
                                                  VALUES (?, ?, ?, ?, 'I did this work.', ?)""",
                                               (session_id, index, uuid.uuid4().hex, item["status"], item["analysis_score"]))
                        if item["finding"]:
                            connection.execute("""INSERT INTO clarification_findings (session_id, question_index, criterion_id, outcome, created_at)
                                                  VALUES (?, ?, ?, ?, '2026-01-01T00:00:00Z')""",
                                               (session_id, index, f"competency-{offset + 1}", item["finding"]))
                opening_row = connection.execute("SELECT * FROM openings WHERE id = ?", (opening_id,)).fetchone()
                comparison = _comparison(connection, opening_row)
                assert core_view(comparison) == baseline
                for candidate in comparison["candidates"]:
                    assert len(candidate["follow_ups"]) == len(first if candidate["session_id"] == sessions[0] else second)
                raise Rollback
        except Rollback:
            pass

    check()
