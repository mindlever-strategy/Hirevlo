"""One candidate from upload to the final decision: agents prepare every step, people only approve in the inbox.

People still do what is theirs: the candidate answers, the interviewer confirms and reports, the manager makes the final
decision. Everything else happens through the approval inbox, and nothing is emailed that nobody approved.
"""

import re

from fastapi.testclient import TestClient

from agent_fakes import tool_call
from test_approvals import approve, inbox, look, only, people, rows, sends  # noqa: F401
from test_candidate_agents import Model, agent_worker, check, uploaded
from test_evaluation_agents import brief, listed
from test_final_decisions import final
from test_hiring_plans import approve_plan, where
from test_interview_panels import RATINGS, assign
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m4 import opening_with_policy, worker
from test_round_types import SCORECARD, TEST, publish_content

ON = dict.fromkeys(("resume_check", "screening", "communication", "answer_review", "scheduling", "decision_brief"), "propose")


def test_a_candidate_goes_from_upload_to_hire_through_the_inbox_alone(people, monkeypatch, tmp_path):  # noqa: F811
    environment, recruiter, manager = people  # noqa: F811
    monkeypatch.setenv("INTERVIEW_AGENTS", ",".join(f"{name}={mode}" for name, mode in ON.items()))
    monkeypatch.setenv("INTERVIEW_AGENT_MODEL_ID", "fake-model")
    monkeypatch.setenv("INTERVIEW_AGENT_CHECKPOINT_PATH", str(tmp_path / "agent-checkpoints.sqlite"))
    opening, base = opening_with_policy(environment, recruiter, manager)
    test_round, panel = (item["id"] for item in approve_plan(recruiter, manager, base, "custom", [
        {"kind": "written_test", "name": "Test"}, {"kind": "live_interview", "name": "Panel"}])[1:])
    publish_content(recruiter, manager, base, test_round, TEST)
    publish_content(recruiter, manager, base, panel, SCORECARD)
    assert assign(manager, base, panel).status_code == 200
    clicks = []

    def agents(*script, converse=()):
        """What the background does by itself: look for work, do it, look again."""
        look(environment, opening, **ON)
        _, runner = agent_worker(environment, *script, converse=Model(*converse))
        while runner.run_once():
            pass
        screener = worker(environment)
        while screener.run_once():
            pass
        look(environment, opening, **ON)

    def click(client, action, **body):
        response = approve(client, only(client, action), **body)
        assert response.status_code == 200, (action, response.text)
        clicks.append(action)

    item, _ = uploaded(environment, recruiter, base)
    ada = item["application_id"]
    agents(tool_call("get_profile"), tool_call("read_resume"), check(roles=[{"index": 0, "relevant": True, "reason": "Platform work."}]))
    click(recruiter, "resume.verify")
    agents()                                                                    # the screening starts by itself
    click(recruiter, "screening.decide")
    agents()
    click(recruiter, "email.outcome")
    click(recruiter, "email.invite")
    with TestClient(environment.app, base_url="https://testserver") as candidate, environment.client("outsider") as interviewer:
        link = "/api" + re.search(r"https://testserver(/round/\S+)", sends(environment)[-1]["body"]).group(1)
        assert candidate.post(link + "/start", headers=REQUEST).status_code == 200
        answers = {"0": 1, "1": 0, "2": "The first item in is the first out."}
        assert candidate.put(link + "/answers", headers=REQUEST, json={"answers": answers}).status_code == 200
        assert candidate.post(link + "/submit", headers=REQUEST).status_code == 200
        agents(converse=[{"marks": [{"item": "2", "points": 4, "reason": "Names the order.", "quote": "first item in"}]}])
        click(manager, "work.marks")
        agents()
        click(manager, "round.decide")
        agents()
        click(recruiter, "schedule.slots", changes={"location": "https://meet.example/room"}, justification="Usual room")
        slot = manager.get(base + f"/rounds/{panel}/work").json()["schedule"]["slots"][0]["id"]
        assert interviewer.post(f"/api/interviews/{panel}/slots/{slot}/confirm", headers=REQUEST, json=REASON).status_code == 200
        assert recruiter.post(base + f"/rounds/{panel}/slots/{slot}/external-check", headers=REQUEST, json=REASON).status_code == 200
        agents()
        click(recruiter, "email.invite")
        page = "/api" + re.search(r"https://testserver(/book/\S+)", sends(environment)[-1]["body"]).group(1)
        assert candidate.post(page, headers=REQUEST, json={"slot_id": slot}).status_code == 200
        booking = rows(environment, "SELECT * FROM interview_bookings")[0]
        assert interviewer.post(f"/api/interviews/{panel}/bookings/{booking['id']}/confirm", headers=REQUEST,
                                json=REASON | {"revision": booking["revision"]}).status_code == 200
        questions = ["What did you automate first?", "What broke?", "How did you find out?"]
        agents(tool_call("list_records"), lambda messages: tool_call("read_records", record_ids=sum(listed(messages).values(), [])),
               lambda messages: brief([("Built a CI pipeline.", listed(messages)["resume"])], questions=questions))
        address = f"/api/interviews/{panel}/applications/{ada}"
        assert interviewer.get(address + "/briefing").json()["brief"]["questions"] == questions
        assert "round.decide" not in {entry["action"] for entry in inbox(manager)}           # not before the interviewer reports
        assert interviewer.post(address + "/feedback", headers=REQUEST, json={
            "notes": "Clear about failures.", "scorecard": RATINGS, "expected_revision": 0}).status_code == 200
    agents()
    outcome = only(manager, "round.decide")
    assert outcome["needs_choice"] and outcome["payload"]["scorecard"] == RATINGS            # evidence and ratings, no suggested outcome
    assert approve(manager, outcome, changes={"outcome": "advance", "scorecard": {"Problem solving": 9}}, justification="x").status_code == 422
    click(manager, "round.decide", changes={"outcome": "advance", "scorecard": RATINGS}, justification="Strong on failures")
    assert where(recruiter, base, ada)[1] == "ready_for_final_review"
    agents(tool_call("list_records"), lambda messages: tool_call("read_records", record_ids=sum(listed(messages).values(), [])),
           lambda messages: brief([("The interviewer noted clear answers about failures.", listed(messages)["feedback"])]))
    assert only(manager, "final.brief") and rows(environment, "SELECT * FROM final_hiring_decisions") == []
    assert final(manager, base, ada, "hire").status_code == 200
    assert clicks == ["resume.verify", "screening.decide", "email.outcome", "email.invite", "work.marks", "round.decide",
                      "schedule.slots", "email.invite", "round.decide"]

    # Everything sent was approved by a person, and no agent stands behind a decision.
    people_ids = {environment.ids["recruiter"], environment.ids["manager"]}
    assert {send["approved_by"] for send in sends(environment)} == {environment.ids["recruiter"]}
    assert {row["decided_by"] for row in rows(environment, "SELECT decided_by FROM round_decisions")} == {environment.ids["manager"]}
    assert {row["decided_by"] for row in rows(environment, "SELECT decided_by FROM agent_proposals WHERE status = 'approved'")} == people_ids
    by_agents = rows(environment, "SELECT DISTINCT action FROM audit_events WHERE actor LIKE 'system:agent:%'")
    assert {row["action"] for row in by_agents} <= {"agent.proposed", "agent.nothing_prepared"}
    counted = {entry["agent"]: entry for entry in recruiter.get(base + "/operations").json()["agent_work"]}
    assert counted["resume_check"]["unchanged"] == 1 and counted["scheduling"]["filled_in"] == 1
    assert counted["answer_review"]["edited"] == 0 and counted["decision_brief"]["for_reading"] == 2
