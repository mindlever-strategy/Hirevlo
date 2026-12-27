import pytest
from types import SimpleNamespace

from fastapi.testclient import TestClient

from interview_mvp.assessment_ai import AudioJob, AnswerEvaluation, EvaluatedAnswer, HostedWhisperTranscriber, Transcript, validate_evaluation
from interview_mvp.assessment_analysis import AssessmentWorker
from interview_mvp.database import WorkflowError
from interview_mvp.privacy import erase_candidate
from test_audio_assessment import QUESTIONS, recording
from test_m1 import REASON, REQUEST, environment
from test_m2 import screen
from test_m4 import decide, opening_with_policy, review, verified_application, worker


class ControlledTranscriber:
    transcriber_id = "controlled-transcriber"
    requires_cleanup = True
    bucket = "controlled-assessment-bucket"
    region = "us-east-1"

    def __init__(self, scores):
        self.scores = scores
        self.started = set()
        self.cleaned = set()

    def poll(self, job):
        if job.name not in self.started:
            self.started.add(job.name)
            return None
        _, _, session, index, _ = job.name.split("-")
        score, confidence = self.scores[session][int(index)]
        return Transcript(f"Synthetic answer evidence for {score} points.", confidence, False if confidence is None else None)

    def cleanup(self, job):
        assert job.name in self.started
        self.cleaned.add(job.name)


def controlled_evaluation(question, rubric, transcript):
    score = int(transcript.split()[-2])
    return EvaluatedAnswer(AnswerEvaluation(score=score, rationale="Controlled rubric score", evidence_quotes=[transcript],
                                              strengths=["Evidence present"], gaps=[], requires_review=False), "controlled-model")


def test_assessment_processing_comparison_review_and_top_three(environment):
    questions = QUESTIONS[:2]
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        assessment = base + "/assessment"
        draft = recruiter.post(assessment + "/drafts", headers=REQUEST, json=REASON | {"questions": questions, "expected_version_id": None}).json()
        assert manager.post(assessment + "/versions/" + draft["id"] + "/publish", headers=REQUEST, json=REASON).status_code == 200
        scores = {}
        applications = {}
        for name, answer_scores in [("Avery Quartz", [(90, .95), (90, None)]), ("Bailey Stone", [(80, .65), (80, .95)]),
                                    ("Casey Grove", [(70, .95), (70, .95)]), ("Drew Hart", [(60, .95), (60, .95)])]:
            application, url = verified_application(environment, recruiter, base, name, "Python, Kubernetes")
            assert screen(recruiter, base, application, opening["active_criteria_id"]).status_code == 202
            assert worker(environment).run_once()
            result = review(recruiter, url)["result"]
            assert decide(recruiter, url, recruiter.get(url).json(), result["id"], "approve").status_code == 201
            invitation = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).json()
            session_id = invitation["session_id"]
            applications[session_id] = application["id"]
            scores[session_id] = answer_scores
            access = "/api" + invitation["path"]
            assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
            for index in range(2):
                assert candidate.put(access + f"/answers/{index}", headers=REQUEST | {"Content-Type": "audio/wav", "X-Audio-Duration-Ms": "100"}, content=recording()).status_code == 200
            assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        transcriber = ControlledTranscriber(scores)
        clock = [100.0]
        processor = AssessmentWorker(environment.db, transcriber, controlled_evaluation, clock=lambda: clock[0])
        assert processor.run_once()
        started_id = next(iter(transcriber.started)).split("-")[2]
        with pytest.raises(WorkflowError, match="transcription-storage cleanup"):
            erase_candidate(environment.db, applications[started_id], "operator:test")
        for _ in range(80):
            clock[0] += 5
            processor.run_once()
        assert len(transcriber.started) == len(transcriber.cleaned) == 8
        evaluation = assessment + "/evaluation"
        result = recruiter.get(evaluation).json()
        assert [item["name"] for item in result["candidates"] if item["score"] is not None] == ["Avery Quartz", "Casey Grove", "Drew Hart"]
        bailey = next(item for item in result["candidates"] if item["name"] == "Bailey Stone")
        assert bailey["answers"][0]["requires_review"] and bailey["score"] is None
        reviewed = manager.post(assessment + f"/sessions/{bailey['session_id']}/answers/0/review", headers=REQUEST,
                                json=REASON | {"score": 85})
        assert reviewed.status_code == 200, reviewed.text
        comparison = reviewed.json()
        assert [item["name"] for item in comparison["candidates"]] == ["Avery Quartz", "Bailey Stone", "Casey Grove", "Drew Hart"]
        assert comparison["candidates"][1]["score"] == 82.5
        approval = assessment + "/finalists/approve"
        body = REASON | {"snapshot": comparison["snapshot"], "session_ids": comparison["recommended"]}
        assert recruiter.post(approval, headers=REQUEST, json=body).status_code == 404
        assert manager.post(approval, headers=REQUEST, json=body | {"snapshot": result["snapshot"]}).status_code == 409
        approved = manager.post(approval, headers=REQUEST, json=body).json()["approved"]
        assert [member["name"] for member in approved["members"]] == ["Avery Quartz", "Bailey Stone", "Casey Grove"]
        assert manager.post(approval, headers=REQUEST, json=body).json()["approved"]["id"] == approved["id"]


def test_audio_evaluation_rejects_evidence_not_in_transcript():
    fabricated = AnswerEvaluation(score=90, rationale="Unsupported", evidence_quotes=["invented quotation"], strengths=[], gaps=[], requires_review=False)
    with pytest.raises(ValueError, match="outside the candidate transcript"):
        validate_evaluation(fabricated, "The candidate did not say that.")


def test_follow_up_quote_must_come_from_the_transcript():
    from interview_mvp.assessment_ai import FollowUpEvaluation, checked_follow_up
    transcript = "I ran the front desk for three years."
    assert checked_follow_up(FollowUpEvaluation(outcome="shown", quote="ran the  FRONT desk", rationale="Direct."), transcript) == (
        "shown", "ran the  FRONT desk", "Direct.")
    outcome, quote, _ = checked_follow_up(FollowUpEvaluation(outcome="shown", quote="managed a team", rationale="Invented."), transcript)
    assert (outcome, quote) == ("unclear", None)


def test_follow_up_request_has_only_question_rubric_and_transcript():
    from interview_mvp.assessment_ai import bedrock_follow_up
    seen = {}

    def converse(**request):
        seen.update(request)
        text = '{"outcome": "shown", "quote": "front desk", "rationale": "Stated."}'
        return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": text}]}}, "usage": {"inputTokens": 1, "outputTokens": 1}}
    found = bedrock_follow_up(converse, "model-x", "Which tasks?", "Customer handling", "I ran the front desk.")
    assert (found.outcome, found.quote, found.model_id) == ("shown", "front desk", "model-x")
    import json
    assert set(json.loads(seen["messages"][0]["content"][0]["text"])) == {"question", "rubric", "transcript"}


def test_hosted_whisper_uses_named_model_and_quality_diagnostics():
    def create(**kwargs):
        assert kwargs["model"] == "whisper-1"
        assert kwargs["response_format"] == "verbose_json"
        assert kwargs["file"] == ("answer.wav", b"audio", "audio/wav")
        return SimpleNamespace(text="A reliable transcript.", segments=[SimpleNamespace(avg_logprob=-.2, no_speech_prob=.01)])
    client = SimpleNamespace(audio=SimpleNamespace(transcriptions=SimpleNamespace(create=create)))
    result = HostedWhisperTranscriber(client).poll(AudioJob("test", "audio/wav", b"audio"))
    assert result.text == "A reliable transcript." and result.confidence is None and not result.requires_review
