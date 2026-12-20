"""M7: assessment limits become per-version settings, the shortlist size is top N, and the final round is named per opening."""

import io
from pathlib import Path
import sqlite3
import time
import wave

from fastapi.testclient import TestClient
import pytest

from interview_mvp import database as database_module
from interview_mvp.assessment_analysis import AssessmentWorker
from interview_mvp.database import Database
from test_assessment_analysis import ControlledTranscriber, controlled_evaluation
from test_audio_assessment import QUESTIONS
from test_m1 import REASON, REQUEST, environment
from test_m2 import screen
from test_m4 import decide, opening_with_policy, review, verified_application, worker

SIX_QUESTIONS = [{"text": f"Question {number}: describe something you built.", "rubric": "Specific evidence."} for number in range(1, 7)]
NAMES = ["Avery Quartz", "Bailey Stone", "Casey Grove", "Drew Hart", "Emery Lake", "Finley Moss", "Gray Fields"]
LATEST = len(list(Path(database_module.__file__).with_name("migrations").glob("*.sql")))
MIGRATED_TABLES = ("assessment_answers", "assessment_analysis", "assessment_answer_reviews", "assessment_finalists",
                   "assessment_finalist_approvals", "assessment_sessions", "assessment_versions", "openings")


def recording(tone=0):
    output = io.BytesIO()
    with wave.open(output, "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(8000)
        audio.writeframes(bytes([tone, 0]) * 800)
    return output.getvalue()


def answer(candidate, access, index, audio, duration_ms=100):
    return candidate.put(access + f"/answers/{index}", headers=REQUEST | {"Content-Type": "audio/wav", "X-Audio-Duration-Ms": str(duration_ms)},
                         content=audio)


def publish(recruiter, manager, base, questions, settings=None, *, legacy=None):
    body = REASON | {"questions": questions, "expected_version_id": None}
    if settings is not None:
        body["settings"] = settings
    draft = recruiter.post(base + "/assessment/drafts", headers=REQUEST, json=body)
    assert draft.status_code == 201, draft.text
    if legacy is not None:
        # Versions drafted before M7 have no settings. Clear them before approval, as approved versions are immutable.
        with legacy.connect(write=True) as connection:
            connection.execute("UPDATE assessment_versions SET settings = NULL WHERE id = ?", (draft.json()["id"],))
    published = manager.post(base + "/assessment/versions/" + draft.json()["id"] + "/publish", headers=REQUEST, json=REASON)
    assert published.status_code == 200, published.text
    return draft.json()


def invited(environment, recruiter, opening, base, name):
    application, url = verified_application(environment, recruiter, base, name, "Python, Kubernetes")
    assert screen(recruiter, base, application, opening["active_criteria_id"]).status_code == 202
    assert worker(environment).run_once()
    result = review(recruiter, url)["result"]
    assert decide(recruiter, url, recruiter.get(url).json(), result["id"], "approve").status_code == 201
    invitation = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON)
    assert invitation.status_code == 201, invitation.text
    return invitation.json()


def scored(environment, recruiter, opening, base, candidate, scores_by_name, question_count):
    scores = {}
    for name, score in scores_by_name:
        invitation = invited(environment, recruiter, opening, base, name)
        access = "/api" + invitation["path"]
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
        for index in range(question_count):
            assert answer(candidate, access, index, recording()).status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        scores[invitation["session_id"]] = [(score, .95)] * question_count
    clock = [100.0]
    processor = AssessmentWorker(environment.db, ControlledTranscriber(scores), controlled_evaluation, clock=lambda: clock[0])
    for _ in range(40 * len(scores) * question_count):
        clock[0] += 5
        processor.run_once()


def test_six_questions_with_recording_length_link_and_attempt_limits(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        drafts = base + "/assessment/drafts"
        eleven = SIX_QUESTIONS + SIX_QUESTIONS[:5]
        assert recruiter.post(drafts, headers=REQUEST, json=REASON | {"questions": eleven, "expected_version_id": None}).status_code == 422
        assert recruiter.post(drafts, headers=REQUEST, json=REASON | {"questions": SIX_QUESTIONS[:1], "expected_version_id": None}).status_code == 422
        for wrong in ({"finalist_count": 51}, {"max_recording_seconds": 20}, {"max_attempts": 4}, {"access_days": 15}, {"prep": 5}):
            assert recruiter.post(drafts, headers=REQUEST, json=REASON | {"questions": SIX_QUESTIONS, "expected_version_id": None,
                                                                         "settings": wrong}).status_code == 422
        settings = {"finalist_count": 3, "max_recording_seconds": 30, "max_attempts": 1, "access_days": 2}
        version = publish(recruiter, manager, base, SIX_QUESTIONS, settings)
        assert version["settings"] == settings | {"identity_mode": "link", "prep_seconds": None}
        assert recruiter.get(base + "/assessment").json()["published"]["settings"] == settings | {"identity_mode": "link", "prep_seconds": None}

        invitation = invited(environment, recruiter, opening, base, "Avery Quartz")
        assert abs(invitation["expires_at"] - (time.time() + 2 * 86400)) < 60
        access = "/api" + invitation["path"]
        view = candidate.get(access).json()
        assert len(view["questions"]) == 6
        assert (view["max_recording_seconds"], view["max_attempts"]) == (30, 1)

        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
        assert answer(candidate, access, 6, recording()).status_code == 404
        assert answer(candidate, access, 0, recording(), duration_ms=31_000).status_code == 422
        first = answer(candidate, access, 0, recording())
        assert first.status_code == 200, first.text
        # A network retry of the same recording is not a second attempt.
        assert answer(candidate, access, 0, recording()).status_code == 200
        second = answer(candidate, access, 0, recording(tone=7))
        assert second.status_code == 409
        assert "limit" in second.json()["detail"]
        saved = candidate.get(access).json()["answers"]
        assert [(item["question_index"], item["attempts"]) for item in saved] == [(0, 1)]
        for index in range(1, 6):
            assert answer(candidate, access, index, recording()).status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200


def test_top_five_shortlist_with_tie_and_named_final_round(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        publish(recruiter, manager, base, QUESTIONS[:2], {"finalist_count": 5, "max_recording_seconds": 180, "max_attempts": 2, "access_days": 7})
        scored(environment, recruiter, opening, base, candidate, zip(NAMES, [95, 90, 85, 80, 70, 70, 60]), 2)

        comparison = recruiter.get(base + "/assessment/evaluation").json()
        ranked = [item for item in comparison["candidates"] if item["score"] is not None]
        assert [item["name"] for item in ranked] == NAMES
        assert comparison["finalist_count"] == 5 and comparison["tie_at_cutoff"]
        # The tied fifth place is the hiring manager's call, so only the four clear places are recommended.
        assert comparison["recommended"] == [item["session_id"] for item in ranked[:4]]

        approval = base + "/assessment/finalists/approve"
        body = REASON | {"snapshot": comparison["snapshot"]}
        for wrong in (ranked[:4], ranked[:6]):
            refused = manager.post(approval, headers=REQUEST, json=body | {"session_ids": [item["session_id"] for item in wrong]})
            assert refused.status_code == 422 and "exactly 5" in refused.json()["detail"]
        chosen = ranked[:4] + [ranked[5]]
        approved = manager.post(approval, headers=REQUEST, json=body | {"session_ids": [item["session_id"] for item in chosen]})
        assert approved.status_code == 200, approved.text
        members = approved.json()["approved"]["members"]
        assert [(member["rank"], member["name"]) for member in members] == [(rank, item["name"]) for rank, item in enumerate(chosen, 1)]

        # The final round is the plan's last round. Its name and interviewer can be changed by the hiring manager only.
        final = recruiter.get(base).json()["rounds"][-1]
        assert (final["kind"], final["name"], final["interviewer"]) == ("live_interview", "CEO interview", None)
        details = base + "/rounds/" + final["id"] + "/details"
        change = REASON | {"name": "Founder interview", "interviewer": "Harshit"}
        assert recruiter.post(details, headers=REQUEST, json=change).status_code == 404
        named = manager.post(details, headers=REQUEST, json=change)
        assert named.status_code == 200, named.text
        renamed = recruiter.get(base).json()["rounds"][-1]
        assert (renamed["name"], renamed["interviewer"]) == ("Founder interview", "Harshit")
        with environment.db.connect() as connection:
            event = connection.execute("SELECT previous_value, updated_value FROM audit_events WHERE action = 'round.details_changed'").fetchone()
        assert '"name": "CEO interview"' in event["previous_value"] and "Founder interview" in event["updated_value"]


@pytest.mark.sqlite_only
def test_versions_without_settings_keep_old_behaviour_and_v10_data_migrates_intact(environment, tmp_path):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        publish(recruiter, manager, base, QUESTIONS[:2], legacy=environment.db)
        assert recruiter.get(base + "/assessment").json()["published"]["settings"]["max_attempts"] is None

        scored(environment, recruiter, opening, base, candidate, [("Avery Quartz", 90)], 2)
        invitation = invited(environment, recruiter, opening, base, "Bailey Stone")
        access = "/api" + invitation["path"]
        view = candidate.get(access).json()
        assert (view["max_recording_seconds"], view["max_attempts"]) == (180, None)
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
        for tone in range(4):  # unlimited re-recording, as before M7
            assert answer(candidate, access, 0, recording(tone)).status_code == 200
        assert answer(candidate, access, 1, recording()).status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200

        comparison = recruiter.get(base + "/assessment/evaluation").json()
        assert comparison["finalist_count"] == 3
        session = next(item for item in comparison["candidates"] if item["score"] is not None)
        assert manager.post(base + f"/assessment/sessions/{session['session_id']}/answers/0/review", headers=REQUEST,
                            json=REASON | {"score": 88}).status_code == 200
        comparison = recruiter.get(base + "/assessment/evaluation").json()
        assert manager.post(base + "/assessment/finalists/approve", headers=REQUEST, json=REASON | {
            "snapshot": comparison["snapshot"], "session_ids": comparison["recommended"]}).status_code == 200

    # Rebuild this data in a database at schema 10, as staging is today, then migrate it.
    old_path = tmp_path / "v10.db"
    old = Database(old_path)
    for number, migration in enumerate(sorted(Path(database_module.__file__).with_name("migrations").glob("*.sql"))[:10], 1):
        old._apply(migration, number)
    connection = sqlite3.connect(old_path)
    connection.execute("PRAGMA foreign_keys = OFF")
    connection.execute("ATTACH DATABASE ? AS source", (str(environment.path),))
    tables = [row[0] for row in connection.execute("SELECT name FROM main.sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
    for table in tables:
        columns = ", ".join(f'"{row[1]}"' for row in connection.execute(f'PRAGMA main.table_info("{table}")'))
        connection.execute(f'DELETE FROM main."{table}"')  # some migrations seed rows of their own
        connection.execute(f'INSERT INTO main."{table}" ({columns}) SELECT {columns} FROM source."{table}"')
    connection.commit()
    connection.execute("DETACH DATABASE source")
    assert connection.execute("PRAGMA user_version").fetchone()[0] == 10
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    before = {table: connection.execute(f'SELECT * FROM "{table}" ORDER BY 1, 2').fetchall() for table in MIGRATED_TABLES}
    assert len(before["assessment_answers"]) == 4 and len(before["assessment_analysis"]) == 4
    # Bailey submitted after scoring ran, so only Avery is scored and approved; Bailey's analysis is still queued.
    assert len(before["assessment_answer_reviews"]) == 1 and len(before["assessment_finalists"]) == 1
    connection.close()

    old.migrate()
    connection = sqlite3.connect(old_path)
    assert connection.execute("PRAGMA user_version").fetchone()[0] == LATEST
    assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
    assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    for table, rows in before.items():
        after = connection.execute(f'SELECT * FROM "{table}" ORDER BY 1, 2').fetchall()
        assert [row[:len(rows[0])] for row in after] == rows, table
    assert {row[0] for row in connection.execute("SELECT attempts FROM assessment_answers")} == {1}
    assert {row[0] for row in connection.execute("SELECT settings FROM assessment_versions")} == {None}
    # Migration 012 puts every opening on the current-flow plan and links its question sets to the voice round.
    assert connection.execute("SELECT COUNT(*) FROM openings WHERE active_plan_id IS NULL").fetchone()[0] == 0
    assert connection.execute("""SELECT COUNT(*) FROM assessment_versions v JOIN hiring_rounds r ON r.id = v.round_id
                                 WHERE r.kind = 'async_voice'""").fetchone()[0] == len(before["assessment_versions"])
    connection.close()


@pytest.mark.sqlite_only
def test_foreign_key_off_migration_rolls_back_when_references_break(environment, tmp_path):
    broken = tmp_path / "099_broken.sql"
    broken.write_text("-- foreign_keys: off\nINSERT INTO assessment_finalists VALUES ('missing', 'missing', 1, 50);\n", encoding="utf-8")
    with pytest.raises(RuntimeError, match="broken references"):
        environment.db._apply(broken, LATEST + 1)
    with environment.db.connect() as connection:
        assert connection.execute("PRAGMA user_version").fetchone()[0] == LATEST
        assert connection.execute("SELECT COUNT(*) FROM assessment_finalists").fetchone()[0] == 0
