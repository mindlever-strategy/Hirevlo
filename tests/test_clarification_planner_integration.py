"""Integration tests for the clarification planner and its proposal (Requirements 6.1, 6.3, 6.4, 6.5, 6.7, 10.1, 10.3, 10.4)."""
import json

import pytest

from interview_mvp.agents.mode import AGENTS
from interview_mvp.agents.orchestrator import Orchestrator, run_pass
from interview_mvp.assessment import clarification_state
from interview_mvp.operations import set_agents_pause
from test_hiring_plans import publish_round
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m2 import approve, create_draft, opening_fixture, screen
from test_m4 import SCREENING_PROFILE, decide, review, verified_application, worker

GUIDE = [{"criterion_id": "mandatory-1", "label": "Kubernetes", "equivalents": ["container orchestration"],
          "prompt": "Which Kubernetes clusters have you run, and for how long?"}]
UNKNOWN_SKILLS, KNOWN_SKILLS = "Python, Terraform", "Python, Kubernetes, Terraform"


@pytest.fixture
def people(environment):  # noqa: F811
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_fixture(environment, recruiter)
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE openings SET candidate_access_mode = 'link' WHERE id = ?", (opening["id"],))
        draft = create_draft(recruiter, base, profile=SCREENING_PROFILE | {"evidence_guide": GUIDE})
        assert approve(manager, base, opening, draft).status_code == 200
        opening = recruiter.get(base).json()
        voice = next(item for item in recruiter.get(base + "/plan").json()["active"]["rounds"] if item["kind"] == "async_voice")
        publish_round(recruiter, manager, base, voice["id"])
        yield environment, recruiter, manager, opening, base


def look(environment, opening, **chosen):  # noqa: F811
    return run_pass(environment.db, opening["id"], dict.fromkeys(AGENTS, "off") | chosen)


def shortlist(environment, recruiter, opening, base, name, skills=UNKNOWN_SKILLS):  # noqa: F811
    candidate, url = verified_application(environment, recruiter, base, name, skills)
    assert screen(recruiter, base, candidate, opening["active_criteria_id"]).status_code == 202
    assert worker(environment).run_once()
    result = review(recruiter, url)["result"]
    action = ("approve", None) if result["recommendation"] == "shortlist" else ("override", "shortlist")
    decided = decide(recruiter, url, recruiter.get(url).json(), result["id"], *action)
    assert decided.status_code == 201, decided.text
    return candidate["id"], url


def rows(environment, sql, parameters=()):  # noqa: F811
    with environment.db.connect() as connection:
        return [dict(row) for row in connection.execute(sql, parameters).fetchall()]


def sets(environment, **where):  # noqa: F811
    clause = "".join(f" AND {key} = {value!r}" if isinstance(value, str) else f" AND {key} = {value}" for key, value in where.items())
    return rows(environment, "SELECT * FROM agent_proposals WHERE action = 'voice.clarifications'" + clause)


def pending_item(recruiter):
    items = [item for item in recruiter.get("/api/approvals").json()["items"] if item["action"] == "voice.clarifications"]
    assert len(items) == 1
    return items[0]


def state(environment, application_id):  # noqa: F811
    with environment.db.connect() as connection:
        return clarification_state(connection, application_id)


def test_proposal_shows_the_prompt_and_evidence_and_blocks_the_link_until_decided(people):
    environment, recruiter, manager, opening, base = people
    application_id, url = shortlist(environment, recruiter, opening, base, "Avery Stone")
    assert look(environment, opening, clarification="propose") == 1
    item = pending_item(recruiter)
    assert item["can_decide"] and item["application_id"] == application_id
    assert [question["prompt"] for question in item["payload"]["questions"]] == [GUIDE[0]["prompt"]]
    assert [(line["label"], line["outcome"]) for line in item["evidence"]] == [("Kubernetes", "insufficient_evidence")]
    # Looking again adds nothing.
    assert look(environment, opening, clarification="propose") == 0 and len(sets(environment)) == 1
    refused = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON)
    assert refused.status_code == 409 and "waiting for approval" in refused.text
    assert state(environment, application_id) == {"status": "pending"}
    # No invitation is proposed while the set waits.
    look(environment, opening, clarification="propose", communication="propose")
    assert [row for row in rows(environment, "SELECT action FROM agent_proposals") if row["action"] == "email.invite"] == []


def test_no_proposal_when_screening_left_nothing_unknown(people):
    environment, recruiter, manager, opening, base = people
    application_id, url = shortlist(environment, recruiter, opening, base, "Ria Patel", KNOWN_SKILLS)
    assert look(environment, opening, clarification="propose") == 0
    assert sets(environment) == [] and state(environment, application_id) == {"status": "none"}
    assert recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).status_code == 201


def test_discarding_the_set_issues_the_core_questions_only(people):
    environment, recruiter, manager, opening, base = people
    application_id, url = shortlist(environment, recruiter, opening, base, "Avery Stone")
    look(environment, opening, clarification="propose")
    item = pending_item(recruiter)
    rejected = recruiter.post(f"/api/approvals/{item['id']}/reject", headers=REQUEST, json=REASON)
    assert rejected.status_code == 200, rejected.text
    assert state(environment, application_id) == {"status": "discarded"}
    link = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON)
    assert link.status_code == 201, link.text
    with environment.db.connect() as connection:
        stored = connection.execute("SELECT clarifications FROM assessment_sessions WHERE application_id = ?", (application_id,)).fetchone()
    assert json.loads(stored["clarifications"] or "[]") == []


def test_approval_audit_names_the_recruiter_and_the_session_gets_the_questions(people):
    environment, recruiter, manager, opening, base = people
    application_id, url = shortlist(environment, recruiter, opening, base, "Avery Stone")
    look(environment, opening, clarification="propose")
    item = pending_item(recruiter)
    assert manager.post(f"/api/approvals/{item['id']}/approve", headers=REQUEST, json={}).status_code in {403, 404}
    approved = recruiter.post(f"/api/approvals/{item['id']}/approve", headers=REQUEST, json={})
    assert approved.status_code == 200, approved.text
    events = rows(environment, "SELECT actor FROM audit_events WHERE action = 'agent.proposal_approved' AND application_id = ?", (application_id,))
    assert [event["actor"] for event in events] == [environment.ids["recruiter"]]
    assert state(environment, application_id) == {"status": "approved", "count": 1}
    assert recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).status_code == 201
    with environment.db.connect() as connection:
        stored = connection.execute("SELECT clarifications FROM assessment_sessions WHERE application_id = ?", (application_id,)).fetchone()
    assert [question["prompt"] for question in json.loads(stored["clarifications"])] == [GUIDE[0]["prompt"]]


def test_a_new_screening_result_retires_the_proposal(people):
    environment, recruiter, manager, opening, base = people
    application_id, url = shortlist(environment, recruiter, opening, base, "Avery Stone")
    look(environment, opening, clarification="propose")
    with environment.db.connect(write=True) as connection:
        row = connection.execute("SELECT * FROM screening_results WHERE application_id = ?", (application_id,)).fetchone()
        task = dict(connection.execute("SELECT * FROM tasks WHERE id = ?", (row["task_id"],)).fetchone()) | {
            "id": "newer-task", "operation_id": "newer-operation"}
        connection.execute(f"INSERT INTO tasks ({', '.join(task)}) VALUES ({', '.join('?' * len(task))})", tuple(task.values()))
        newer = dict(row) | {"id": "newer-result", "task_id": "newer-task", "created_at": "9999-01-01T00:00:00+00:00"}
        connection.execute(f"INSERT INTO screening_results ({', '.join(newer)}) VALUES ({', '.join('?' * len(newer))})", tuple(newer.values()))
    look(environment, opening, clarification="propose")
    assert [row["status"] for row in sets(environment)] == ["stale"]
    assert recruiter.get("/api/approvals").json()["items"] == []
    assert state(environment, application_id) == {"status": "none"}


def test_shadow_mode_prepares_a_hidden_set_that_blocks_nothing(people):
    environment, recruiter, manager, opening, base = people
    application_id, url = shortlist(environment, recruiter, opening, base, "Avery Stone")
    look(environment, opening, clarification="shadow")
    assert [row["shadow"] for row in sets(environment)] == [1]
    assert recruiter.get("/api/approvals").json()["items"] == []
    assert state(environment, application_id) == {"status": "none"}
    assert recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).status_code == 201


def test_paused_and_switched_off_agents_prepare_nothing(people):
    environment, recruiter, manager, opening, base = people
    shortlist(environment, recruiter, opening, base, "Avery Stone")
    assert look(environment, opening) == 0 and sets(environment) == []
    set_agents_pause(environment.db, True, "operator:test", "Pausing for a check")
    Orchestrator(environment.db, environ={"INTERVIEW_AGENTS": "clarification=propose"}).run_once()
    assert sets(environment) == []
    set_agents_pause(environment.db, False, "operator:test", "Resuming after the check")
    Orchestrator(environment.db, environ={"INTERVIEW_AGENTS": "clarification=propose"}).run_once()
    assert len(sets(environment)) == 1


def test_a_planner_failure_is_recorded_and_shown_without_blocking_the_link(people, monkeypatch):
    environment, recruiter, manager, opening, base = people
    application_id, url = shortlist(environment, recruiter, opening, base, "Avery Stone")

    def unusable_guide(*_):
        raise ValueError("Avery Stone: the guide cannot be read")

    monkeypatch.setattr("interview_mvp.clarifications.select", unusable_guide)
    assert look(environment, opening, clarification="propose") == 0
    failed = sets(environment, status="failed")
    assert len(failed) == 1 and failed[0]["application_id"] == application_id and failed[0]["shadow"] == 0
    reason = state(environment, application_id)
    assert reason["status"] == "failed" and "ValueError" in reason["reason"] and "Avery" not in reason["reason"]
    assert recruiter.get("/api/approvals").json()["items"] == []
    # A repeat pass keeps one record, and the link still issues core questions.
    look(environment, opening, clarification="propose")
    assert len(sets(environment)) == 1
    assert recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON).status_code == 201
