from pathlib import Path
import sqlite3

import pytest

from interview_mvp.database import INTEGRITY_ERRORS, Database, WorkflowError, encode, identifier, timestamp
from interview_mvp.job_intake import DraftWorker, JobIntake
from interview_mvp.profile_generator import DraftSuggestion, local_suggestion
from interview_mvp.profile_schema import JobProfile
from interview_mvp.resume_intake import insert_profile
from interview_mvp.resume_profile import ResumeProfile, ResumeValues
from interview_mvp.security import StaffAuth
from interview_mvp.worker import Worker, WorkResult
from interview_mvp.workflow import Workflow
from test_m1 import REQUEST, REASON, PASSWORD, VALID_PROFILE, active_opening, application, environment, stage_email, upload


def create_draft(client, base, **body):
    response = client.post(base + "/criteria", json=REASON | body, headers=REQUEST)
    assert response.status_code == 201, response.text
    return response.json()


def get_draft(client, base, criteria_id):
    return next(row for row in client.get(base + "/criteria").json() if row["id"] == criteria_id)


def save_draft(client, base, draft, profile):
    return client.put(base + "/criteria/" + draft["id"],
                      json=REASON | {"edit_version": draft["edit_version"], "profile": profile}, headers=REQUEST)


def approve(client, base, opening, draft):
    return client.post(base + "/criteria/" + draft["id"] + "/approve",
                       json=REASON | {"version": opening["version"], "edit_version": draft["edit_version"]},
                       headers=REQUEST)


def opening_fixture(environment, recruiter):
    response = recruiter.post("/api/openings", json=REASON | {"title": "Product engineering"}, headers=REQUEST)
    opening = response.json()
    environment.workflow.grant_role(opening["id"], "manager", "hiring_manager", "Assigned hiring manager")
    return opening, "/api/openings/" + opening["id"]


def screen(client, base, candidate, criteria):
    return client.post(base + "/applications/" + candidate["id"] + "/screening",
                       json=REASON | {"version": candidate["version"], "criteria_id": criteria}, headers=REQUEST)


def ready_candidate(environment, recruiter, base, name):
    candidate = upload(recruiter, base, application(recruiter, base, name))
    assert Worker(environment.db, {"parse_resume": lambda _: WorkResult("ready_to_screen")}).run_once()
    candidate = recruiter.get(base + "/applications/" + candidate["id"]).json()
    verified_fixture(environment, candidate)
    return candidate


def verified_fixture(environment, candidate):
    with environment.db.connect(write=True) as connection:
        if candidate["documents"]:
            document_id = candidate["documents"][0]["id"]
        else:
            document_id = identifier()
            connection.execute(
                "INSERT INTO documents (id, application_id, filename, contents, created_at) VALUES (?, ?, ?, ?, ?)",
                (document_id, candidate["id"], "fixture.pdf", b"%PDF-synthetic", timestamp()),
            )
        profile = ResumeProfile(values=ResumeValues(name=candidate["name"]))
        insert_profile(connection, candidate["id"], document_id, 1, environment.ids["recruiter"], profile,
                       verified_at=timestamp())


def test_ac_2_1_ambiguous_intake_manager_resolves_questions_and_approves(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_fixture(environment, recruiter)
        draft = create_draft(recruiter, base, generate=True, intake=(
            "Role: Build tooling for team workflows.\nRequired: Python\nPreferred: Python\n"
            "Experience: Some backend experience\nAvailability: ASAP\nCompetencies: API development"
        ))
        assert draft["generation_state"] == "queued"
        assert DraftWorker(environment.db, local_suggestion).run_once()
        generated = get_draft(manager, base, draft["id"])
        assert generated["generation_state"] == "generated"
        assert generated["generation_source"] == "local"
        assert generated["intake"].startswith("Role: Build")
        assert generated["profile"]["mandatory"] == ["Python"]
        assert generated["profile"]["competencies"][0]["weight"] == 100
        questions = generated["profile"]["clarifications"]
        assert {item["field"] for item in questions} >= {"experience", "availability", "mandatory", "responsibilities"}
        assert any("mandatory or preferred" in item["question"] for item in questions)
        assert approve(manager, base, opening, generated).status_code == 422

        unfinished = save_draft(manager, base, generated, VALID_PROFILE)
        assert unfinished.status_code == 200
        assert unfinished.json()["profile"]["clarifications"] == questions
        assert approve(manager, base, opening, unfinished.json()).status_code == 422

        resolved = VALID_PROFILE | {"clarifications": [item | {"answer": "Confirmed in the updated job profile"}
                                                       for item in questions]}
        saved = save_draft(manager, base, unfinished.json(), resolved)
        assert saved.status_code == 200
        assert save_draft(manager, base, generated, resolved).status_code == 409
        assert approve(manager, base, opening, unfinished.json()).status_code == 409
        result = approve(manager, base, opening, saved.json())
        assert result.status_code == 200, result.text
        assert result.json()["active_criteria_id"] == draft["id"]
        version = get_draft(manager, base, draft["id"])
        assert version["approved_by"] == environment.ids["manager"]
        assert version["approval_issues"] == []


@pytest.mark.parametrize("failure", ["unavailable", "invalid"])
def test_ac_2_1_failed_generation_is_audited_and_manual_draft_still_works(environment, failure):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_fixture(environment, recruiter)
        draft = create_draft(recruiter, base, intake="We need a backend developer.", generate=True)

        def generator(_):
            if failure == "invalid":
                return "unstructured model response"
            raise RuntimeError("private provider failure detail")

        assert DraftWorker(environment.db, generator).run_once()
        failed = get_draft(manager, base, draft["id"])
        assert failed["generation_state"] == "failed"
        assert "edit the draft manually" in failed["generation_error"].lower()
        assert failed["profile"]["role_summary"] == "We need a backend developer."
        assert "private provider failure detail" not in str(failed)
        assert any(row["action"] == "criteria.generation_failed" for row in recruiter.get(base + "/audit").json())
        saved = save_draft(manager, base, failed, VALID_PROFILE)
        assert saved.status_code == 200
        assert approve(manager, base, opening, saved.json()).status_code == 200


def test_manual_edits_win_over_an_in_flight_generation(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_fixture(environment, recruiter)
        draft = create_draft(recruiter, base, intake="Backend engineer", generate=True)

        def generator(_):
            current = get_draft(manager, base, draft["id"])
            assert current["generation_state"] == "running"
            saved = save_draft(manager, base, current, VALID_PROFILE)
            assert saved.status_code == 200, saved.text
            return DraftSuggestion(JobProfile(role_summary="Late model response"), "model-fixture")

        assert DraftWorker(environment.db, generator).run_once()
        current = get_draft(manager, base, draft["id"])
        assert current["generation_state"] == "cancelled"
        assert current["profile"]["role_summary"] == VALID_PROFILE["role_summary"]
        assert approve(manager, base, opening, current).status_code == 200


def test_ac_2_2_screening_rejects_drafts_and_invalid_weights_and_uses_approved_snapshot(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_fixture(environment, recruiter)
        competencies = [VALID_PROFILE["competencies"][0] | {"weight": 90}]
        draft = create_draft(recruiter, base, profile=VALID_PROFILE | {"competencies": competencies})
        applicant = application(recruiter, base, "First applicant")
        assert screen(recruiter, base, applicant, draft["id"]).status_code == 409
        invalid_approval = approve(manager, base, opening, draft)
        assert invalid_approval.status_code == 422
        assert "total 100" in invalid_approval.json()["detail"]

        corrected = save_draft(manager, base, draft, VALID_PROFILE).json()
        active = approve(manager, base, opening, corrected).json()
        assert active["active_criteria_id"] == draft["id"]
        replacement_draft = create_draft(manager, base, profile=VALID_PROFILE | {"mandatory": ["Rust"]})
        edited = save_draft(manager, base, replacement_draft, VALID_PROFILE | {"mandatory": ["SQL"]})
        assert edited.status_code == 200
        assert recruiter.get(base).json()["active_criteria_id"] == draft["id"]
        assert save_draft(manager, base, corrected, VALID_PROFILE | {"mandatory": ["Rust"]}).status_code == 409
        with pytest.raises(INTEGRITY_ERRORS), environment.db.connect(write=True) as connection:
            connection.execute("UPDATE criteria_versions SET content = '{}' WHERE id = ?", (draft["id"],))

        upload(recruiter, base, applicant)
        Worker(environment.db, {"parse_resume": lambda _: WorkResult("ready_to_screen")}).run_once()
        ready = recruiter.get(base + "/applications/" + applicant["id"]).json()
        verified_fixture(environment, ready)
        assert screen(recruiter, base, ready, replacement_draft["id"]).status_code == 409
        run = screen(recruiter, base, ready, draft["id"])
        assert run.status_code == 202, run.text
        assert run.json()["criteria_id"] == draft["id"]
        assert screen(recruiter, base, ready, draft["id"]).json()["id"] == run.json()["id"]
        payloads = []
        def examine(work):
            payloads.append(work.payload)
            return WorkResult("screening_review")
        assert Worker(environment.db, {"screen_candidate": examine}).run_once()
        assert payloads[0]["criteria_id"] == draft["id"]
        assert payloads[0]["profile"]["mandatory"] == ["Python"]
        assert payloads[0]["profile"]["competencies"][0]["weight"] == 100


def test_ac_2_3_replacement_holds_old_work_and_preserves_decisions(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Versioned screening")
        prior = opening["active_criteria_id"]
        reviewed = ready_candidate(environment, recruiter, base, "Pending recommendation")
        assert screen(recruiter, base, reviewed, prior).status_code == 202
        worker = Worker(environment.db, {"screen_candidate": lambda _: WorkResult("screening_review")})
        assert worker.run_once()
        review_pending = ready_candidate(environment, recruiter, base, "In-flight screening")
        assert screen(recruiter, base, review_pending, prior).status_code == 202
        in_flight_screen = worker.claim()

        sent = application(recruiter, base, "Dispatch started")
        sent_task = stage_email(environment, opening, sent)
        mail = Worker(environment.db, {"email": lambda _: WorkResult(provider_reference="confirmation")})
        in_flight_email = mail.claim()
        assert in_flight_email.task_id == sent_task
        assert mail.start_dispatch(in_flight_email)
        held = application(recruiter, base, "Queued notice")
        verified_fixture(environment, held)
        held_task = stage_email(environment, opening, held)
        before = recruiter.get(base + "/applications/" + held["id"]).json()["decisions"]

        replacement = create_draft(manager, base, profile=VALID_PROFILE | {"mandatory": ["SQL"]})
        approval = approve(manager, base, opening, replacement)
        assert approval.status_code == 200, approval.text
        assert approval.json()["active_criteria_id"] == replacement["id"]
        assert worker.finish(in_flight_screen, WorkResult("screening_review")) is False
        assert mail.finish(in_flight_email, WorkResult(provider_reference="confirmation"))
        assert mail.run_once() is False

        for applicant in (reviewed, review_pending, held):
            current = recruiter.get(base + "/applications/" + applicant["id"]).json()
            assert current["rescreen_required"] == 1
            assert screen(recruiter, base, current, prior).status_code == 409
        held_current = recruiter.get(base + "/applications/" + held["id"]).json()
        assert held_current["decisions"] == before
        assert held_current["tasks"][0]["id"] == held_task
        assert held_current["tasks"][0]["status"] == "cancelled"
        assert "new authorized decision" in held_current["tasks"][0]["last_error"]
        sent_current = recruiter.get(base + "/applications/" + sent["id"]).json()
        assert sent_current["rescreen_required"] == 0
        assert sent_current["tasks"][0]["status"] == "succeeded"
        old_version = get_draft(manager, base, prior)
        assert old_version["profile"]["mandatory"] == ["Python"]
        history = recruiter.get(base + "/audit").json()
        assert sum(event["action"] == "criteria.approved" for event in history) == 2
        assert sum(event["action"] == "application.rescreen_required" for event in history) == 3

        queued = screen(recruiter, base, held_current, replacement["id"])
        assert queued.status_code == 202, queued.text
        assert queued.json()["criteria_id"] == replacement["id"]
        assert worker.run_once()
        rechecked = recruiter.get(base + "/applications/" + held["id"]).json()
        assert rechecked["rescreen_required"] == 0
        assert rechecked["stage"] == "screening_review"
        assert rechecked["decisions"] == before


@pytest.mark.sqlite_only
def test_m1_data_migrates_without_making_a_legacy_profile_screenable(tmp_path):
    path = tmp_path / "m1.sqlite"
    schema = Path(__file__).parents[1] / "backend" / "interview_mvp" / "migrations" / "001_foundation.sql"
    with sqlite3.connect(path) as connection:
        connection.executescript(schema.read_text(encoding="utf-8"))
        connection.execute("PRAGMA user_version = 1")
    db = Database(path)
    actor = StaffAuth(db).create_account("legacy", PASSWORD)
    opening_id, profile_id, candidate_id = identifier(), identifier(), identifier()
    with db.connect(write=True) as connection:
        connection.execute("INSERT INTO openings (id, title, state) VALUES (?, 'Legacy role', 'active')", (opening_id,))
        connection.execute("INSERT INTO opening_staff VALUES (?, ?, 'recruiter')", (opening_id, actor))
        connection.execute("INSERT INTO criteria_versions VALUES (?, ?, 1, ?, ?, ?)",
                           (profile_id, opening_id, encode({"notes": "Original M1 notes"}), actor, timestamp()))
        connection.execute("UPDATE openings SET active_criteria_id = ? WHERE id = ?", (profile_id, opening_id))
        connection.execute(
            "INSERT INTO applications (id, opening_id, name, stage) VALUES (?, ?, 'Candidate', 'ready_to_screen')",
            (candidate_id, opening_id),
        )
    db.migrate()
    row = JobIntake(db).list(actor, opening_id)[0]
    assert row["legacy"] is True
    assert row["profile"]["role_summary"] == "Original M1 notes"
    with pytest.raises(WorkflowError, match="current approved profile"):
        Workflow(db).queue_screening(actor, opening_id, candidate_id, profile_id, 1, REASON["justification"])
