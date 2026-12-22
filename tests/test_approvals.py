"""Agents prepare, people decide: the proposal inbox, the orchestrator and their limits."""

import json
import re
import time

import pytest

from interview_mvp.agents.mode import AGENTS, agent_switches
from interview_mvp.agents.orchestrator import Orchestrator, run_pass
from interview_mvp.agents.proposals import ACTIONS, propose, sweep
from interview_mvp.operations import set_agents_pause
from interview_mvp.privacy import erase_candidate
from interview_mvp.screening import ScreeningReview
from test_hiring_plans import approve_plan, shortlisted
from test_m1 import REASON, REQUEST, environment, opening_action  # noqa: F401
from test_m4 import decide, opening_with_policy, review, verified_application, worker
from test_round_types import TEST, publish_content

SKILLED, UNSKILLED, UNCLEAR = "Python, Kubernetes", "Python, Terraform, No Kubernetes experience", "Python, Terraform"


@pytest.fixture
def people(environment):  # noqa: F811
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        yield environment, recruiter, manager


def switches(**chosen):
    return dict.fromkeys(AGENTS, "off") | chosen


def look(environment, opening, **chosen):  # noqa: F811
    return run_pass(environment.db, opening["id"], switches(**chosen))


def inbox(client):
    return client.get("/api/approvals").json()["items"]


def only(client, action, name=None):
    matching = [item for item in inbox(client) if item["action"] == action and (name is None or item["candidate_name"] == name)]
    assert len(matching) == 1, [(item["action"], item["candidate_name"]) for item in inbox(client)]
    return matching[0]


def approve(client, item, **body):
    return client.post(f"/api/approvals/{item['id']}/approve", headers=REQUEST, json=body)


def rows(environment, sql, parameters=()):  # noqa: F811
    with environment.db.connect() as connection:
        return [dict(row) for row in connection.execute(sql, parameters).fetchall()]


def screened(environment, recruiter, opening, base, name, skills=SKILLED):  # noqa: F811
    """A verified candidate the orchestrator screened by itself."""
    candidate, url = verified_application(environment, recruiter, base, name, skills)
    look(environment, opening, screening="propose")
    runner = worker(environment)
    assert runner.run_once()
    while runner.run_once():
        pass
    look(environment, opening, screening="propose")
    return candidate["id"], url


# ---- switches --------------------------------------------------------------------------------------------------------------

def test_every_agent_is_off_unless_it_is_switched_on(caplog):
    assert set(agent_switches({}).values()) == {"off"}
    chosen = agent_switches({"INTERVIEW_AGENTS": " communication = propose, resume_check=SHADOW ,nonsense=propose, screening=maybe"})
    assert chosen["communication"] == "propose" and chosen["resume_check"] == "shadow" and chosen["screening"] == "off"
    assert caplog.text.count("Ignoring") == 2
    everything = agent_switches({"INTERVIEW_AGENTS": "all=propose,scheduling=off"})
    assert everything["job_setup"] == "propose" and everything["scheduling"] == "off"


def test_switched_off_agents_change_nothing(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    verified_application(environment, recruiter, base, "Quiet Person", SKILLED)
    before = rows(environment, "SELECT COUNT(*) AS n FROM audit_events")
    look(environment, opening)
    assert recruiter.get("/api/approvals").json() == {"enabled": False, "items": []}
    assert before == rows(environment, "SELECT COUNT(*) AS n FROM audit_events")


# ---- preparing changes nothing ---------------------------------------------------------------------------------------------

def test_a_verified_resume_is_screened_and_waits_for_a_person(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    application_id, url = screened(environment, recruiter, opening, base, "Ria Patel")
    item = only(recruiter, "screening.decide")
    assert item["payload"]["disposition"] == "shortlist" and item["can_decide"] and item["bulk"] and not item["flags"]
    assert {line["label"] for line in item["evidence"]} and any(line["excerpts"] for line in item["evidence"])
    record = recruiter.get(url).json()
    assert record["stage"] == "screening_review" and record["decisions"] == []
    assert rows(environment, "SELECT * FROM email_messages") == []
    queued = rows(environment, "SELECT * FROM audit_events WHERE action = 'screening.queued'")
    assert [event["actor"] for event in queued] == ["system:orchestrator"]
    # Looking again, or from a second process, adds nothing.
    for _ in range(3):
        look(environment, opening, screening="propose")
    assert len(rows(environment, "SELECT * FROM agent_proposals")) == 1
    assert len(rows(environment, "SELECT * FROM tasks WHERE kind = 'screen_candidate'")) == 1


def test_shadow_agents_start_nothing_and_show_nobody_anything(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    verified_application(environment, recruiter, base, "Not Started", SKILLED)
    look(environment, opening, screening="shadow")
    assert rows(environment, "SELECT * FROM tasks WHERE kind = 'screen_candidate'") == []
    shortlisted_id, url = screened(environment, recruiter, opening, base, "Seen Person")
    assert only(recruiter, "screening.decide", "Seen Person")
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE agent_proposals SET shadow = 1")
    assert inbox(recruiter) == []
    hidden = rows(environment, "SELECT id FROM agent_proposals WHERE application_id = ?", (shortlisted_id,))[0]
    assert approve(recruiter, hidden).status_code == 404
    # A person decides by hand; the shadow proposal is kept to compare.
    result = review(recruiter, url)["result"]
    assert decide(recruiter, url, recruiter.get(url).json(), result["id"], "approve").status_code == 201
    look(environment, opening, screening="shadow")
    kept = rows(environment, "SELECT status, outcome FROM agent_proposals WHERE id = ?", (hidden["id"],))[0]
    assert kept["status"] == "stale" and json.loads(kept["outcome"]) == {"done_by_person": True}


# ---- who may decide, and what is refused -----------------------------------------------------------------------------------

def test_only_the_right_person_decides_and_the_audit_names_them(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    application_id, url = screened(environment, recruiter, opening, base, "Ria Patel")
    item = only(recruiter, "screening.decide")
    seen = only(manager, "screening.decide")
    assert not seen["can_decide"]
    assert approve(manager, item).status_code == 403
    with environment.client("outsider") as outsider:
        assert inbox(outsider) == [] and approve(outsider, item).status_code == 404
        assert outsider.get("/api/approvals?opening=" + opening["id"]).status_code == 404
    assert recruiter.get(url).json()["decisions"] == []
    assert approve(recruiter, item).status_code == 200
    record = recruiter.get(url).json()
    assert [decision["disposition"] for decision in record["decisions"]] == ["shortlist"]
    assert record["decisions"][0]["approved_by"] == environment.ids["recruiter"]
    history = recruiter.get(base + "/audit").json()
    assert {"agent.proposed", "agent.proposal_approved", "screening.approve"} <= {event["action"] for event in history}
    assert approve(recruiter, item).status_code == 409
    assert len(recruiter.get(url).json()["decisions"]) == 1


def test_an_account_with_both_roles_cannot_decide(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    screened(environment, recruiter, opening, base, "Ria Patel")
    with environment.db.connect(write=True) as connection:
        connection.execute("INSERT INTO opening_staff VALUES (?, ?, 'hiring_manager')", (opening["id"], environment.ids["recruiter"]))
    item = only(recruiter, "screening.decide")
    assert not item["can_decide"] and approve(recruiter, item).status_code == 409


def test_changing_the_recommendation_needs_a_reason_and_is_an_override(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    _, url = screened(environment, recruiter, opening, base, "Ria Patel")
    item = only(recruiter, "screening.decide")
    assert approve(recruiter, item, changes={"disposition": "hire"}, justification="No").status_code == 422
    assert approve(recruiter, item, changes={"disposition": "reject"}).status_code == 422
    accepted = approve(recruiter, item, changes={"disposition": "reject"}, justification="The portfolio does not match")
    assert accepted.status_code == 200 and accepted.json()["edited"]
    decision = review(recruiter, url)["decision"]
    assert decision["disposition"] == "reject" and decision["review_action"] == "override"
    stored = rows(environment, "SELECT payload, final_payload FROM agent_proposals")[0]
    assert json.loads(stored["payload"])["disposition"] == "shortlist" and json.loads(stored["final_payload"])["disposition"] == "reject"


def test_manual_review_stays_manual(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    _, url = screened(environment, recruiter, opening, base, "Avery Stone", UNCLEAR)
    item = only(recruiter, "screening.decide")
    assert item["needs_choice"] and not item["bulk"] and {"manual_review", "incomplete_evidence"} <= {flag["id"] for flag in item["flags"]}
    assert approve(recruiter, item).status_code == 422
    assert approve(recruiter, item, changes={"disposition": "clarification"}, justification="Ask about Kubernetes").status_code == 200
    assert review(recruiter, url)["decision"]["disposition"] == "clarification"


def test_rejecting_a_proposal_leaves_the_step_to_a_person(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    _, url = screened(environment, recruiter, opening, base, "Ria Patel")
    item = only(recruiter, "screening.decide")
    assert recruiter.post(f"/api/approvals/{item['id']}/reject", headers=REQUEST, json={}).status_code == 422
    assert recruiter.post(f"/api/approvals/{item['id']}/reject", headers=REQUEST, json=REASON).status_code == 200
    look(environment, opening, screening="propose")
    assert inbox(recruiter) == [] and recruiter.get(url).json()["stage"] == "screening_review"
    result = review(recruiter, url)["result"]
    assert decide(recruiter, url, recruiter.get(url).json(), result["id"], "approve").status_code == 201


def test_bulk_approval_refuses_what_needs_opening(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    screened(environment, recruiter, opening, base, "Ria Patel")
    screened(environment, recruiter, opening, base, "Jordan Smith", UNSKILLED)
    screened(environment, recruiter, opening, base, "Avery Stone", UNCLEAR)
    items = {item["candidate_name"]: item for item in inbox(recruiter)}
    assert items["Jordan Smith"]["rejects"]
    ids = [item["id"] for item in items.values()]

    def bulk(**body):
        response = recruiter.post("/api/approvals/bulk", headers=REQUEST, json={"proposal_ids": ids} | body)
        return {result["id"]: result["status"] for result in response.json()["results"]}
    first = bulk()
    assert first == {items["Ria Patel"]["id"]: "approved", items["Jordan Smith"]["id"]: "refused", items["Avery Stone"]["id"]: "refused"}
    second = bulk(evidence_reviewed=True)
    assert second[items["Jordan Smith"]["id"]] == "approved" and second[items["Avery Stone"]["id"]] == "refused"


def test_a_different_second_opinion_keeps_a_candidate_out_of_bulk(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    application_id, _ = screened(environment, recruiter, opening, base, "Ria Patel")
    result = rows(environment, "SELECT * FROM screening_results")[0]
    with environment.db.connect(write=True) as connection:
        connection.execute("""INSERT INTO agent_results (task_id, application_id, criteria_id, profile_revision, binding, status,
            recommendation, usage, created_at) VALUES (?, ?, ?, ?, 0, 'completed', 'reject', '{}', 'now')""",
                           (result["task_id"], application_id, result["criteria_id"], result["profile_revision"]))
    item = only(recruiter, "screening.decide")
    assert [flag["id"] for flag in item["flags"]] == ["disagreement"] and not item["bulk"]
    response = recruiter.post("/api/approvals/bulk", headers=REQUEST, json={"proposal_ids": [item["id"]]})
    assert response.json()["results"][0]["status"] == "refused"
    assert approve(recruiter, item).status_code == 200


# ---- out of date, interrupted, repeated ------------------------------------------------------------------------------------

def test_a_changed_record_makes_the_proposal_unusable(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    _, url = screened(environment, recruiter, opening, base, "Ria Patel")
    item = only(recruiter, "screening.decide")
    reopened = recruiter.post(url + "/screening/reopen", headers=REQUEST, json=REASON | {"version": recruiter.get(url).json()["version"]})
    assert reopened.status_code == 200, reopened.text
    assert inbox(recruiter) == []                              # hidden before any sweep has run
    assert approve(recruiter, item).status_code == 409
    assert rows(environment, "SELECT status FROM agent_proposals") == [{"status": "stale"}]
    assert recruiter.get(url).json()["decisions"] == []


def interrupt(environment, item, *, after_effect):  # noqa: F811
    """A process that dies between claiming a proposal and recording its result."""
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE agent_proposals SET status = 'applying', decided_by = ?, decided_at = ? WHERE id = ?",
                           (environment.ids["recruiter"], "2020-01-01T00:00:00.000+00:00", item["id"]))
    if after_effect:
        payload = item["payload"]
        ScreeningReview(environment.db).decide(environment.ids["recruiter"], item["opening_id"], item["application_id"],
                                               payload["result_id"], payload["version"], "approve", None, "Before the crash")


@pytest.mark.parametrize("after_effect", [False, True])
def test_an_interrupted_approval_is_settled_without_a_second_effect(people, after_effect):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    _, url = screened(environment, recruiter, opening, base, "Ria Patel")
    item = only(recruiter, "screening.decide")
    interrupt(environment, item, after_effect=after_effect)
    sweep(environment.db, opening["id"])
    if after_effect:
        assert rows(environment, "SELECT status FROM agent_proposals") == [{"status": "approved"}]
    else:
        assert "interrupted" in only(recruiter, "screening.decide")["last_error"]
        assert approve(recruiter, item).status_code == 200
    assert len(recruiter.get(url).json()["decisions"]) == 1


def test_a_refusal_by_the_guarded_function_is_reported_and_can_be_retried(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    _, url = screened(environment, recruiter, opening, base, "Ria Patel")
    item = only(recruiter, "screening.decide")
    state = recruiter.get(base).json()
    assert opening_action(recruiter, base, "pause", state["version"]).status_code == 200
    refused = approve(recruiter, item)
    assert refused.status_code == 409 and "paused" in refused.json()["detail"]
    assert "paused" in only(recruiter, "screening.decide")["last_error"]
    assert opening_action(recruiter, base, "resume", state["version"] + 1).status_code == 200
    assert approve(recruiter, item).status_code == 200


def test_pausing_an_opening_or_the_agents_stops_new_work(people, monkeypatch):
    environment, recruiter, manager = people
    monkeypatch.setenv("INTERVIEW_AGENTS", "screening=propose")
    opening, base = opening_with_policy(environment, recruiter, manager)
    verified_application(environment, recruiter, base, "Waiting Person", SKILLED)
    started = lambda: len(rows(environment, "SELECT * FROM tasks WHERE kind = 'screen_candidate'"))  # noqa: E731
    set_agents_pause(environment.db, True, "operator:test", "Checking the pause")
    Orchestrator(environment.db).run_once()
    assert started() == 0
    set_agents_pause(environment.db, False, "operator:test", "Checked")
    version = recruiter.get(base).json()["version"]
    assert opening_action(recruiter, base, "pause", version).status_code == 200
    Orchestrator(environment.db).run_once()
    assert started() == 0
    assert opening_action(recruiter, base, "resume", version + 1).status_code == 200
    Orchestrator(environment.db).run_once()
    assert started() == 1


# ---- email -----------------------------------------------------------------------------------------------------------------

def sends(environment):  # noqa: F811
    return rows(environment, """SELECT v.subject, v.body, v.recipient, s.approved_by FROM email_sends s
                                JOIN email_versions v ON v.id = s.version_id ORDER BY s.approved_at, v.subject""")


def test_nothing_is_emailed_until_a_person_approves_the_exact_text(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    _, url = shortlisted(environment, recruiter, opening, base, "Ria Patel")
    look(environment, opening, communication="propose")
    item = only(recruiter, "email.outcome")
    assert rows(environment, "SELECT * FROM email_messages") == [] and "Ria Patel" in item["payload"]["body"]
    assert approve(recruiter, item, changes={"body": "Hi Ria, good news."}).status_code == 422
    assert approve(recruiter, item, changes={"recipient": "someone@example.test"}, justification="x").status_code == 422
    assert approve(recruiter, item, changes={"body": "Hi Ria, good news."}, justification="Friendlier").status_code == 200
    assert sends(environment) == [{"subject": item["payload"]["subject"], "body": "Hi Ria, good news.",
                                   "recipient": item["payload"]["recipient"], "approved_by": environment.ids["recruiter"]}]
    look(environment, opening, communication="propose")
    assert inbox(recruiter) == [] and len(sends(environment)) == 1


def test_a_draft_a_person_started_is_offered_as_they_wrote_it(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    _, url = shortlisted(environment, recruiter, opening, base, "Ria Patel")
    look(environment, opening, communication="propose")
    prepared = only(recruiter, "email.outcome")
    draft = recruiter.post(url + "/email/messages", headers=REQUEST, json=REASON).json()["messages"][0]
    assert approve(recruiter, prepared).status_code == 409          # it must not replace the person's draft
    look(environment, opening, communication="propose")
    offered = only(recruiter, "email.send")
    assert offered["payload"]["version_id"] == draft["current"]["id"]
    edited = recruiter.put(url + "/email/messages/" + draft["id"], headers=REQUEST, json=REASON | {
        "version_id": draft["current"]["id"], "recipient": draft["current"]["recipient"], "subject": "Next steps", "body": "Hello"})
    assert edited.status_code == 200
    assert approve(recruiter, offered).status_code == 409
    look(environment, opening, communication="propose")
    assert approve(recruiter, only(recruiter, "email.send")).status_code == 200
    assert [send["subject"] for send in sends(environment)] == ["Next steps"]


def invited_opening(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    written = approve_plan(recruiter, manager, base, "custom", [{"kind": "written_test", "name": "Aptitude test", "decided_by": "recruiter"}])[1]["id"]
    application_id, url = shortlisted(environment, recruiter, opening, base, "Ada Mailer")
    return opening, base, written, application_id, url


def test_an_invitation_waits_for_its_round_and_creates_its_link_only_on_approval(people):
    environment, recruiter, manager = people
    opening, base, written, application_id, url = invited_opening(people)
    look(environment, opening, communication="propose")
    assert [item["action"] for item in inbox(recruiter)] == ["email.outcome"]          # nothing is published behind a link yet
    publish_content(recruiter, manager, base, written, TEST)
    look(environment, opening, communication="propose")
    item = only(recruiter, "email.invite")
    assert "[private link]" in item["payload"]["body"] and rows(environment, "SELECT * FROM round_sessions") == []
    assert approve(recruiter, item, changes={"body": "Please start soon."}, justification="Shorter").status_code == 422
    body = item["payload"]["body"] + "\n\nGood luck!"
    assert approve(recruiter, item, changes={"body": body}, justification="Warmer").status_code == 200
    message = sends(environment)[-1]["body"]
    path = re.search(r"https://testserver(/round/\S+)", message).group(1)
    assert message.endswith("Good luck!") and "[" not in message and recruiter.get("/api" + path).status_code == 200
    with environment.db.connect() as connection:                     # the link reaches the candidate, never the trail or the inbox
        token = path.split("/")[-1]
        for table in ("audit_events", "agent_proposals"):
            assert token not in str([tuple(row) for row in connection.execute(f"SELECT * FROM {table}").fetchall()])
    look(environment, opening, communication="propose")
    assert [entry["action"] for entry in inbox(recruiter)] == ["email.outcome"]


def test_a_reminder_is_offered_once_when_a_link_is_about_to_close(people):
    environment, recruiter, manager = people
    opening, base, written, application_id, url = invited_opening(people)
    publish_content(recruiter, manager, base, written, TEST)
    look(environment, opening, communication="propose")
    assert approve(recruiter, only(recruiter, "email.invite")).status_code == 200
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE round_sessions SET expires_at = ?, created_at = '2020-01-01T00:00:00.000+00:00'", (time.time() + 3600,))
    look(environment, opening, communication="propose")
    assert approve(recruiter, only(recruiter, "email.reminder")).status_code == 200
    look(environment, opening, communication="propose")
    assert not [item for item in inbox(recruiter) if item["action"] in {"email.reminder", "email.send", "email.invite"}]
    # A link that ran out is offered again, and says why.
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE round_sessions SET expires_at = ?", (time.time() - 1,))
    look(environment, opening, communication="propose")
    again = only(recruiter, "email.invite")
    assert [flag["id"] for flag in again["flags"]] == ["expired_link"] and not again["bulk"]


def test_a_protected_link_first_asks_for_the_code_email(people):
    environment, recruiter, manager = people
    opening, base, written, application_id, url = invited_opening(people)
    publish_content(recruiter, manager, base, written, TEST)
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE openings SET candidate_access_mode = 'email_code'")
    look(environment, opening, communication="propose")
    item = only(recruiter, "email.code_template")
    assert "123456" in item["payload"]["body"] and approve(recruiter, item).status_code == 200
    look(environment, opening, communication="propose")
    assert only(recruiter, "email.invite")


# ---- erasure ---------------------------------------------------------------------------------------------------------------

def test_erasing_a_candidate_removes_their_proposals_and_group_proposals_naming_them(people):
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    erased, _ = screened(environment, recruiter, opening, base, "Ria Patel")
    kept, _ = screened(environment, recruiter, opening, base, "Jordan Smith", UNSKILLED)
    with environment.db.connect(write=True) as connection:
        propose(connection, opening_id=opening["id"], agent="communication", action="email.code_template", dedupe_key="group",
                summary="Names both", payload={"application_ids": [erased, kept]})
    erase_candidate(environment.db, erased, "operator:fixture", provider=None)
    left = rows(environment, "SELECT * FROM agent_proposals")
    assert [item["application_id"] for item in left] == [kept] and erased not in json.dumps(left)


def test_every_action_names_a_role_and_unknown_flags_are_refused(people):
    environment, _, _ = people
    assert {action.role for action in ACTIONS.values()} <= {"recruiter", "hiring_manager"}
    with environment.db.connect(write=True) as connection, pytest.raises(ValueError):
        propose(connection, opening_id="x", agent="screening", action="screening.decide", dedupe_key="x", summary="", payload={}, flags=["odd"])
