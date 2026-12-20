"""M8: email codes, photo evidence, question versions, timed questions, the second-voice flag and identity reviews."""

from datetime import datetime, timedelta, timezone
import json
import re
from pathlib import Path
from io import BytesIO
from PIL import Image

from fastapi.testclient import TestClient

from interview_mvp.api import create_app
from interview_mvp.assessment_ai import AnswerEvaluation, EvaluatedAnswer, Transcript, second_speaker
from interview_mvp.assessment_analysis import AssessmentWorker
from interview_mvp.email_provider import LocalOutbox
from interview_mvp.identity import expire_identity_images
from interview_mvp.privacy import erase_candidate
from test_audio_assessment import recording
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m2 import screen
from test_m4 import decide, opening_with_policy, review, verified_application, worker

image_buffer = BytesIO()
Image.new("RGB", (32, 32), "white").save(image_buffer, format="JPEG")
JPEG = image_buffer.getvalue()
SLOTS = [
    {"text": "Describe a Python project you delivered.", "rubric": "Rubric A0", "variants": [
        {"text": "Describe a data pipeline you built.", "rubric": "Rubric A1"},
        {"text": "Describe an API you designed.", "rubric": "Rubric A2"}]},
    {"text": "How would you validate the outcome?", "rubric": "Rubric B0"},
]
PHOTO = {"finalist_count": 1, "max_recording_seconds": 30, "max_attempts": 1, "access_days": 2, "identity_mode": "photo", "prep_seconds": 10}


def outbox_app(environment, tmp_path):
    outbox = LocalOutbox(tmp_path / "outbox")
    environment.app = create_app(environment.path, allowed_hosts=("testserver",), generate_profiles=False, parse_resumes=False,
                                 screen_candidates=False, email_provider=outbox, process_assessments=False)
    return tmp_path / "outbox"


def latest_code(outbox):
    newest = sorted(Path(outbox).glob("*.eml"))[-1]
    return re.search(r"code is (\d{6})", newest.read_text()).group(1)


def shortlisted(environment, recruiter, base, opening, name):
    application, url = verified_application(environment, recruiter, base, name, "Python, Kubernetes")
    assert screen(recruiter, base, application, opening["active_criteria_id"]).status_code == 202
    assert worker(environment).run_once()
    result = review(recruiter, url)["result"]
    assert decide(recruiter, url, recruiter.get(url).json(), result["id"], "approve").status_code == 201
    return application, url


def publish(recruiter, manager, base, questions, settings):
    draft = recruiter.post(base + "/assessment/drafts", headers=REQUEST,
                           json=REASON | {"questions": questions, "expected_version_id": None, "settings": settings})
    assert draft.status_code == 201, draft.text
    assert manager.post(base + "/assessment/versions/" + draft.json()["id"] + "/publish", headers=REQUEST, json=REASON).status_code == 200


def test_email_code_gates_the_link_and_limits_are_per_candidate(environment, tmp_path):
    outbox = outbox_app(environment, tmp_path)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate, \
            TestClient(environment.app, base_url="https://testserver") as forwarded:
        opening, base = opening_with_policy(environment, recruiter, manager)
        publish(recruiter, manager, base, SLOTS, PHOTO | {"identity_mode": "email_code", "prep_seconds": 0, "max_attempts": 2})
        _, ada_url = shortlisted(environment, recruiter, base, opening, "Ada Lovelace")
        _, ben_url = shortlisted(environment, recruiter, base, opening, "Ben Okafor")
        refused = recruiter.post(ada_url + "/assessment/link", headers=REQUEST, json=REASON)
        assert refused.status_code == 409 and "verification code email" in refused.json()["detail"]
        assert manager.post(base + "/assessment/code-email/approve", headers=REQUEST, json=REASON).status_code == 404
        assert recruiter.post(base + "/assessment/code-email/approve", headers=REQUEST, json=REASON).json()["approved"]
        ada = "/api" + recruiter.post(ada_url + "/assessment/link", headers=REQUEST, json=REASON).json()["path"]
        ben = "/api" + recruiter.post(ben_url + "/assessment/link", headers=REQUEST, json=REASON).json()["path"]

        before = candidate.get(ada).json()
        assert before["verification_required"] and "candidate_name" not in before and before["email_hint"] == "a***@example.test"
        assert candidate.post(ada + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 401
        assert candidate.post(ada + "/verify", headers=REQUEST, json={"code": "000000"}).status_code == 409

        # Five wrong codes lock that code; the attempts belong to Ada's session, not to the shared network.
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 200
        first = latest_code(outbox)
        wrong = "111111" if first != "111111" else "222222"
        for left in (4, 3, 2, 1):
            assert str(left) in candidate.post(ada + "/verify", headers=REQUEST, json={"code": wrong}).json()["detail"]
        assert "new code" in candidate.post(ada + "/verify", headers=REQUEST, json={"code": wrong}).json()["detail"]
        assert candidate.post(ada + "/verify", headers=REQUEST, json={"code": first}).status_code == 429

        # Ben, on the same network, is not affected.
        assert candidate.post(ben + "/code", headers=REQUEST).status_code == 200
        ben_verified = candidate.post(ben + "/verify", headers=REQUEST, json={"code": latest_code(outbox)})
        assert ben_verified.status_code == 200 and ben_verified.json()["candidate_name"] == "Ben Okafor"

        # An expired code is refused; three sends an hour at most.
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 200
        second = latest_code(outbox)
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE candidate_verifications SET code_expires = 1")
        assert "expired" in candidate.post(ada + "/verify", headers=REQUEST, json={"code": second}).json()["detail"]
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 200
        third = latest_code(outbox)
        assert candidate.post(ada + "/code", headers=REQUEST).status_code == 429
        verified = candidate.post(ada + "/verify", headers=REQUEST, json={"code": third})
        assert verified.status_code == 200 and "candidate_session" in verified.headers["set-cookie"]
        assert candidate.post(ada + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200

        # A forwarded link without the verified browser gets nothing.
        assert forwarded.get(ada).json()["verification_required"]
        assert forwarded.post(ada + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 401
        assert forwarded.put(ada + "/answers/0", headers=REQUEST | {"Content-Type": "audio/wav", "X-Audio-Duration-Ms": "100"},
                             content=recording()).status_code == 401

        with environment.db.connect() as connection:
            logged = " ".join(row[0] for row in connection.execute("SELECT updated_value FROM audit_events"))
            sent = connection.execute("SELECT COUNT(*) FROM audit_events WHERE action = 'identity.code_sent'").fetchone()[0]
        assert sent == 4 and not any(code in logged for code in (first, second, third))


class SecondVoiceTranscriber:
    transcriber_id = "controlled-transcriber"
    requires_cleanup = False
    bucket = None
    region = None

    def poll(self, job):
        question = int(job.name.split("-")[-2])
        return Transcript("Synthetic answer with 70 points of evidence.", 0.95, multiple_voices=question == 0)

    def cleanup(self, job):
        pass


def test_photo_mode_versions_timing_second_voice_and_identity_review(environment, tmp_path):
    outbox = outbox_app(environment, tmp_path)
    rubrics = []

    def evaluate(question, rubric, transcript):
        rubrics.append((question, rubric))
        return EvaluatedAnswer(AnswerEvaluation(score=70, rationale="Controlled", evidence_quotes=[transcript], strengths=[], gaps=[],
                                                requires_review=False), "controlled-model")

    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, environment.client("outsider") as outsider, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        publish(recruiter, manager, base, SLOTS, PHOTO)
        recruiter.post(base + "/assessment/code-email/approve", headers=REQUEST, json=REASON)
        ada, ada_url = shortlisted(environment, recruiter, base, opening, "Ada Lovelace")
        ben, ben_url = shortlisted(environment, recruiter, base, opening, "Ben Okafor")
        link = recruiter.post(ada_url + "/assessment/link", headers=REQUEST, json=REASON).json()
        access = "/api" + link["path"]
        candidate.post(access + "/code", headers=REQUEST)
        assert candidate.post(access + "/verify", headers=REQUEST, json={"code": latest_code(outbox)}).status_code == 200

        # Questions stay hidden until started; photos come first and need their own consent.
        state = candidate.get(access).json()
        assert [item["text"] for item in state["questions"]] == [None, None] and state["identity_mode"] == "photo"
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 422
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True, "photos": True}).status_code == 200
        assert candidate.post(access + "/questions/0/start", headers=REQUEST).status_code == 409
        assert candidate.put(access + "/captures/selfie", headers=REQUEST | {"Content-Type": "image/png"}, content=b"\x89PNG" + b"0" * 100).status_code == 422
        assert candidate.put(access + "/captures/selfie", headers=REQUEST, content=b"\xff\xd8\xff" + b"0" * 600_000).status_code == 413
        for kind in ("id_document", "selfie"):
            assert candidate.put(access + "/captures/" + kind, headers=REQUEST | {"Content-Type": "image/jpeg"}, content=JPEG).json()["stored"]
        answer = {"Content-Type": "audio/wav", "X-Audio-Duration-Ms": "100"}
        assert "Start the question" in candidate.put(access + "/answers/0", headers=REQUEST | answer, content=recording()).json()["detail"]

        started = candidate.post(access + "/questions/0/start", headers=REQUEST).json()
        with environment.db.connect() as connection:
            plan = json.loads(connection.execute("SELECT question_plan FROM assessment_sessions WHERE id = ?", (link["session_id"],)).fetchone()[0])
        versions = [SLOTS[0]] + SLOTS[0]["variants"]
        assert started["questions"][0]["text"] == versions[plan[0]]["text"] and started["questions"][1]["text"] is None
        assert candidate.put(access + "/captures/selfie", headers=REQUEST, content=JPEG).status_code == 409
        assert candidate.put(access + "/captures/answer_still?question=0", headers=REQUEST, content=JPEG).json()["stored"]
        assert candidate.put(access + "/answers/0", headers=REQUEST | answer | {"X-Tab-Switches": "2"}, content=recording()).status_code == 200

        # A question's time runs out: the answer is refused, and submitting counts it as unanswered.
        candidate.post(access + "/questions/1/start", headers=REQUEST)
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE assessment_question_starts SET started_epoch = started_epoch - 1000 WHERE question_index = 1")
        assert "over" in candidate.put(access + "/answers/1", headers=REQUEST | answer, content=recording()).json()["detail"]
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200

        # A recruiter can lower photo checks to an email code for a candidate who can't use a camera.
        lowered = recruiter.post(ben_url + "/assessment/link", headers=REQUEST, json=REASON | {"identity_mode": "email_code"})
        assert lowered.status_code == 201
        ben_session = next(item["session"] for item in recruiter.get(base + "/assessment").json()["participants"] if item["application_id"] == ben["id"])
        assert ben_session["identity_mode"] == "email_code" and ben_session["lowered"]

        processor = AssessmentWorker(environment.db, SecondVoiceTranscriber(), evaluate)
        for _ in range(10):
            processor.run_once()
        assert rubrics == [(versions[plan[0]]["text"], versions[plan[0]]["rubric"])]
        comparison = recruiter.get(base + "/assessment/evaluation").json()
        result = next(item for item in comparison["candidates"] if item["application_id"] == ada["id"])
        identity = result["identity"]
        assert [item["kind"] for item in identity["captures"]] == ["id_document", "selfie", "answer_still"]
        assert identity["tab_switches"] == {"0": 2} and identity["multiple_voices"] == [0] and result["missed"] == [1]
        assert result["answers"][0]["requires_review"] and result["answers"][0]["evaluation"]["multiple_voices"] and result["score"] is None
        image = recruiter.get(base + "/identity/captures/" + identity["captures"][0]["id"])
        assert image.status_code == 200 and image.headers["content-type"] == "image/jpeg" and image.content == JPEG
        assert outsider.get(base + "/identity/captures/" + identity["captures"][0]["id"]).status_code == 404

        reviewed = manager.post(base + f"/assessment/sessions/{result['session_id']}/answers/0/review", headers=REQUEST, json=REASON | {"score": 80}).json()
        result = next(item for item in reviewed["candidates"] if item["application_id"] == ada["id"])
        assert result["score"] == 40
        approval = base + "/assessment/finalists/approve"
        body = REASON | {"snapshot": reviewed["snapshot"], "session_ids": [result["session_id"]]}
        refused = manager.post(approval, headers=REQUEST, json=body)
        assert refused.status_code == 409 and "Ada Lovelace" in refused.json()["detail"]
        review_path = base + f"/assessment/sessions/{result['session_id']}/identity-review"
        assert recruiter.post(review_path, headers=REQUEST, json={"outcome": "flag", "reason": "Selfie is blurry"}).status_code == 200
        assert manager.post(approval, headers=REQUEST, json=body).status_code == 409
        assert manager.post(review_path, headers=REQUEST, json={"outcome": "consistent", "reason": "ID, selfie and still match"}).status_code == 200
        assert manager.post(approval, headers=REQUEST, json=body).status_code == 200

        # At the live interview, the interviewer sees the photos and confirms it's the same person.
        live = next(item for item in manager.get(base + "/plan").json()["active"]["rounds"] if item["kind"] == "live_interview")
        participant = next(item for item in recruiter.get(base + f"/rounds/{live['id']}/work").json()["participants"] if item["application_id"] == ada["id"])
        assert [item["kind"] for item in participant["identity"]["captures"]] == ["id_document", "selfie"]
        confirm = base + f"/applications/{ada['id']}/identity/confirm"
        assert manager.post(confirm, headers=REQUEST, json=REASON | {"round_id": live["id"]}).status_code == 200
        participant = next(item for item in recruiter.get(base + f"/rounds/{live['id']}/work").json()["participants"] if item["application_id"] == ada["id"])
        assert len(participant["identity"]["confirmations"]) == 1

        # Erasure removes identity images.
        erase_candidate(environment.db, ada["id"], "operator:test")
        with environment.db.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM identity_captures").fetchone()[0] == 0

        # Retention: images are deleted 30 days after the opening ends, and each deletion is audited.
        with environment.db.connect(write=True) as connection:
            connection.execute("INSERT INTO identity_captures VALUES ('synthetic', ?, 'selfie', NULL, 'image/jpeg', ?, 'x', '2026-01-01')",
                               (ben_session["id"], JPEG))
        assert expire_identity_images(environment.db, now=datetime.now(timezone.utc) + timedelta(days=31)) == 0
        version = recruiter.get(base).json()["version"]
        assert recruiter.post(base + "/actions/terminate", headers=REQUEST, json=REASON | {"version": version}).status_code == 200
        assert expire_identity_images(environment.db, now=datetime.now(timezone.utc) + timedelta(days=5)) == 0
        assert expire_identity_images(environment.db, now=datetime.now(timezone.utc) + timedelta(days=31)) == 1
        with environment.db.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM audit_events WHERE action = 'identity.images_expired'").fetchone()[0] == 1


def test_second_speaker_rule():
    one_voice = {"speaker_labels": {"segments": [{"speaker_label": "spk_0", "start_time": "0", "end_time": "60"}]}}
    short_cough = {"speaker_labels": {"segments": [{"speaker_label": "spk_0", "start_time": "0", "end_time": "60"},
                                                   {"speaker_label": "spk_1", "start_time": "60", "end_time": "62"}]}}
    helper = {"speaker_labels": {"segments": [{"speaker_label": "spk_0", "start_time": "0", "end_time": "40"},
                                              {"speaker_label": "spk_1", "start_time": "40", "end_time": "55"}]}}
    assert not second_speaker(one_voice) and not second_speaker(short_cough) and second_speaker(helper)
    assert not second_speaker({})
