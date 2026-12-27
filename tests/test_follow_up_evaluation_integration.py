"""Integration tests: evaluating follow-up answers apart from the core score (task 9.6)."""
import json

from fastapi.testclient import TestClient

from interview_mvp.assessment_ai import AnswerEvaluation, EvaluatedAnswer, Transcript, bedrock_follow_up
from interview_mvp.assessment_analysis import AssessmentWorker, _comparison
from interview_mvp.plans import shortlist_decision
from test_audio_assessment import QUESTIONS, recording
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m2 import screen
from test_m4 import decide, opening_with_policy, review, verified_application, worker

CORE = 2
NAME, EMAIL = "Avery Quartz", "avery.quartz@example.test"
FOLLOW_UP = {"criterion_id": "mandatory-1", "label": "Kubernetes", "prompt": "Which clusters have you operated?",
             "rubric": "Names clusters and a duration", "result_id": "r1", "guide_digest": "d1"}
FOLLOW_UP_ANSWER = "I operated two production clusters for three years."


class Transcriber:
    transcriber_id = "scripted"
    requires_cleanup = False
    bucket = "b"
    region = "us-east-1"

    def poll(self, job):
        index = int(job.name.split("-")[3])
        text = "Synthetic answer evidence for 90 points." if index < CORE else FOLLOW_UP_ANSWER
        if index == 1:
            text = "Synthetic answer evidence for 80 points."
        return Transcript(text, 0.95, None)

    def cleanup(self, job):
        pass


class Evaluator:
    """Core answers are scored by a script. Follow-ups go through the real follow-up request code and its telemetry."""

    def __init__(self, converse):
        self.converse = converse

    def __call__(self, question, rubric, transcript):
        return EvaluatedAnswer(AnswerEvaluation(score=int(transcript.split()[-2]), rationale="Scripted", evidence_quotes=[transcript],
                                                strengths=["Evidence"], gaps=[], requires_review=False), "scripted-model")

    def follow_up(self, question, rubric, transcript):
        return bedrock_follow_up(self.converse, "follow-model", question, rubric, transcript)


def run_round(environment, converse):
    """Shortlist one candidate, give the session a follow-up, answer all three questions and process every answer."""
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        assessment = base + "/assessment"
        draft = recruiter.post(assessment + "/drafts", headers=REQUEST, json=REASON | {"questions": QUESTIONS[:CORE], "expected_version_id": None}).json()
        assert manager.post(assessment + "/versions/" + draft["id"] + "/publish", headers=REQUEST, json=REASON).status_code == 200
        application, url = verified_application(environment, recruiter, base, NAME, "Python, Kubernetes")
        assert screen(recruiter, base, application, opening["active_criteria_id"]).status_code == 202
        assert worker(environment).run_once()
        result = review(recruiter, url)["result"]
        assert decide(recruiter, url, recruiter.get(url).json(), result["id"], "approve").status_code == 201
        invitation = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).json()
        session_id, access = invitation["session_id"], "/api" + invitation["path"]
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE assessment_sessions SET clarifications = ? WHERE id = ?", (json.dumps([FOLLOW_UP]), session_id))
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
        for index in range(CORE + 1):
            headers = REQUEST | {"Content-Type": "audio/wav", "X-Audio-Duration-Ms": "100"}
            assert candidate.put(access + f"/answers/{index}", headers=headers, content=recording()).status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200

        def standing():
            with environment.db.connect() as connection:
                opening_row = connection.execute("SELECT * FROM openings WHERE id = ?", (opening["id"],)).fetchone()
                application_row = connection.execute("SELECT * FROM applications WHERE id = ?", (application["id"],)).fetchone()
                decision = shortlist_decision(connection, opening_row, application_row)
                return dict(application_row), decision["id"], _comparison(connection, opening_row)

        before = standing()
        clock = [1000.0]
        processor = AssessmentWorker(environment.db, Transcriber(), Evaluator(converse), clock=lambda: clock[0])
        for _ in range(60):
            clock[0] += 100
            processor.run_once()
        after = standing()
        with environment.db.connect() as connection:
            analysis = {row["question_index"]: dict(row) for row in connection.execute(
                "SELECT * FROM assessment_analysis WHERE session_id = ?", (session_id,))}
            findings = [dict(row) for row in connection.execute("SELECT * FROM clarification_findings WHERE session_id = ?", (session_id,))]
            calls = [dict(row) for row in connection.execute("SELECT * FROM model_calls WHERE stage = 'clarification_evaluation'")]
        return before, after, analysis, findings, calls


def reply(text):
    return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": text}]}}, "usage": {"inputTokens": 7, "outputTokens": 3}}


def test_failed_follow_up_evaluation_leaves_the_answer_visible_and_the_core_score_unchanged(environment):
    def failing(**request):
        raise RuntimeError("model unavailable")

    before, after, analysis, findings, calls = run_round(environment, failing)

    assert analysis[CORE]["status"] == "failed" and analysis[CORE]["phase"] == "evaluate" and analysis[CORE]["score"] is None
    assert findings == []
    candidate = after[2]["candidates"][0]
    follow_up = candidate["follow_ups"][0]
    assert follow_up["transcript"] == FOLLOW_UP_ANSWER and follow_up["outcome"] is None and follow_up["unanswered"] is False
    # The core score is the mean of the two core answers, and a failed follow-up does not block it.
    assert candidate["score"] == 85.0 and after[2]["recommended"] == [candidate["session_id"]]
    # Each failed attempt is recorded as a failed model call.
    assert len(calls) == 3 and {call["outcome"] for call in calls} == {"failed"}
    # Decision and application are untouched.
    assert after[0] == before[0] and after[1] == before[1]


def test_follow_up_finding_is_stored_apart_with_usage_and_no_contact_fields(environment):
    requests = []

    def converse(**request):
        requests.append(request)
        return reply('{"outcome": "shown", "quote": "two production clusters", "rationale": "Names clusters and a duration."}')

    before, after, analysis, findings, calls = run_round(environment, converse)

    assert [(row["question_index"], row["criterion_id"], row["outcome"], row["quote"], row["model_id"]) for row in findings] == [
        (CORE, "mandatory-1", "shown", "two production clusters", "follow-model")]
    assert analysis[CORE]["status"] == "completed" and analysis[CORE]["score"] is None
    candidate = after[2]["candidates"][0]
    assert candidate["follow_ups"][0]["outcome"] == "shown" and candidate["follow_ups"][0]["quote"] == "two production clusters"
    assert candidate["score"] == 85.0
    assert after[0] == before[0] and after[1] == before[1]
    # Usage and cost reporting sees the call.
    assert len(calls) == 1 and (calls[0]["outcome"], calls[0]["input_tokens"], calls[0]["output_tokens"]) == ("completed", 7, 3)
    # The request carries the question, rubric and transcript only. No name or email.
    assert len(requests) == 1
    body = json.loads(requests[0]["messages"][0]["content"][0]["text"])
    assert set(body) == {"question", "rubric", "transcript"}
    sent = json.dumps(requests[0]).casefold()
    assert NAME.casefold() not in sent and EMAIL not in sent and "avery" not in sent
