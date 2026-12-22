"""Flexible workflow, phase A: hiring plans made of rounds, and candidates moving round by round."""

from fastapi.testclient import TestClient

from interview_mvp.assessment_analysis import AssessmentWorker
from interview_mvp.privacy import erase_candidate
from test_assessment_analysis import ControlledTranscriber, controlled_evaluation
from test_audio_assessment import QUESTIONS
from test_configurable_assessment import answer, recording
from test_m1 import REASON, REQUEST, environment
from test_m2 import screen
from test_m4 import decide, opening_with_policy, review, verified_application, worker

SETTINGS = {"finalist_count": 2, "max_recording_seconds": 180, "max_attempts": 2, "access_days": 7}


def approve_plan(recruiter, manager, base, template, rounds=None):
    body = REASON | {"template": template} | ({"rounds": rounds} if rounds else {})
    draft = recruiter.post(base + "/plan/drafts", headers=REQUEST, json=body)
    assert draft.status_code == 201, draft.text
    plan_id = draft.json()["draft"]["id"]
    assert recruiter.post(base + f"/plan/{plan_id}/approve", headers=REQUEST, json=REASON).status_code == 404
    approved = manager.post(base + f"/plan/{plan_id}/approve", headers=REQUEST, json=REASON)
    assert approved.status_code == 200, approved.text
    return approved.json()["active"]["rounds"]


def publish_round(recruiter, manager, base, round_id):
    draft = recruiter.post(base + "/assessment/drafts", headers=REQUEST,
                           json=REASON | {"questions": QUESTIONS[:2], "expected_version_id": None, "settings": SETTINGS, "round_id": round_id})
    assert draft.status_code == 201, draft.text
    assert manager.post(base + "/assessment/versions/" + draft.json()["id"] + "/publish", headers=REQUEST, json=REASON).status_code == 200


def shortlisted(environment, recruiter, opening, base, name):
    application, url = verified_application(environment, recruiter, base, name, "Python, Kubernetes")
    assert screen(recruiter, base, application, opening["active_criteria_id"]).status_code == 202
    assert worker(environment).run_once()
    result = review(recruiter, url)["result"]
    assert decide(recruiter, url, recruiter.get(url).json(), result["id"], "approve").status_code == 201
    return application["id"], url


def answer_round(environment, recruiter, candidate, people, scores):
    """Invite each (application_id, url) to its current voice round, answer, submit and score."""
    by_session = {}
    for (application_id, url), score in zip(people, scores):
        invitation = recruiter.post(url + "/assessment/link", headers=REQUEST, json=REASON)
        assert invitation.status_code == 201, invitation.text
        access = "/api" + invitation.json()["path"]
        assert candidate.post(access + "/consent", headers=REQUEST, json={"accepted": True}).status_code == 200
        for index in range(2):
            assert answer(candidate, access, index, recording()).status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        by_session[invitation.json()["session_id"]] = [(score, .95)] * 2
    clock = [100.0]
    processor = AssessmentWorker(environment.db, ControlledTranscriber(by_session), controlled_evaluation, clock=lambda: clock[0])
    for _ in range(40 * len(by_session)):
        clock[0] += 5
        processor.run_once()


def approve_shortlist(manager, base, round_id):
    comparison = manager.get(base + "/assessment/evaluation?round=" + round_id).json()
    approved = manager.post(base + "/assessment/finalists/approve", headers=REQUEST, json=REASON | {
        "snapshot": comparison["snapshot"], "session_ids": comparison["recommended"], "round_id": round_id})
    assert approved.status_code == 200, approved.text
    return approved.json()


def where(recruiter, base, application_id):
    plan = recruiter.get(base + "/plan").json()
    candidate = next(item for item in plan["candidates"] if item["application_id"] == application_id)
    names = {round_["id"]: round_["name"] for round_ in plan["active"]["rounds"]}
    return [(names[item["round_id"]], item["status"]) for item in candidate["rounds"]], candidate["outcome"]


def test_new_opening_starts_on_the_current_flow_and_lists_templates(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base = opening_with_policy(environment, recruiter, manager)
        plan = recruiter.get(base + "/plan").json()
        assert [(item["kind"], item["name"]) for item in plan["active"]["rounds"]] == [
            ("resume_screen", "Resume screen"), ("async_voice", "Voice round"), ("live_interview", "CEO interview")]
        assert {item["key"] for item in plan["templates"]} == {"current", "generalist", "engineer", "sales", "campus", "frontline"}
        assert recruiter.get(base).json()["rounds"] == plan["active"]["rounds"]
        for wrong in ({"template": "unknown"}, {"template": "custom", "rounds": []},
                      {"template": "custom", "rounds": [{"kind": "coding", "name": "Code"}]},
                      {"template": "custom", "rounds": [{"kind": "live_interview", "name": "Round"}] * 8}):
            assert recruiter.post(base + "/plan/drafts", headers=REQUEST, json=REASON | wrong).status_code == 422


def test_engineer_plan_runs_through_four_rounds_with_human_decisions(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        rounds = approve_plan(recruiter, manager, base, "custom", [{"kind": "async_voice", "name": "Voice round"},
                              {"kind": "live_interview", "name": "Technical interview"}, {"kind": "live_interview", "name": "Founder interview"}])
        assert [item["name"] for item in rounds] == ["Resume screen", "Voice round", "Technical interview", "Founder interview"]
        voice, technical, founder = rounds[1]["id"], rounds[2]["id"], rounds[3]["id"]
        publish_round(recruiter, manager, base, voice)

        people = [shortlisted(environment, recruiter, opening, base, name) for name in ("Avery Quartz", "Bailey Stone", "Casey Grove")]
        avery, bailey, casey = (item[0] for item in people)
        assert where(recruiter, base, avery) == ([("Resume screen", "passed"), ("Voice round", "current"),
                                                 ("Technical interview", "not_reached"), ("Founder interview", "not_reached")], "in_progress")
        # Nobody can be moved on from an interview round they haven't reached.
        early = manager.post(base + f"/applications/{avery}/rounds/{technical}/decision", headers=REQUEST, json=REASON | {"outcome": "advance"})
        assert early.status_code == 409

        answer_round(environment, recruiter, candidate, people, [90, 80, 60])
        approve_shortlist(manager, base, voice)  # top 2
        assert where(recruiter, base, avery)[0][2] == ("Technical interview", "current")
        assert where(recruiter, base, casey)[0][1] == ("Voice round", "not_advanced")

        # Once candidates are past the resume screen, the order of rounds is fixed; names stay editable.
        locked = recruiter.post(base + "/plan/drafts", headers=REQUEST, json=REASON | {"template": "generalist"}).json()
        assert locked["locked"]
        refused = manager.post(base + "/plan/" + locked["draft"]["id"] + "/approve", headers=REQUEST, json=REASON)
        assert refused.status_code == 409
        renamed = manager.post(base + f"/rounds/{founder}/details", headers=REQUEST, json=REASON | {"name": "Founder interview", "interviewer": "Harshit"})
        assert renamed.status_code == 200
        assert renamed.json()["active"]["rounds"][3]["interviewer"] == "Harshit"

        decision = base + "/applications/{}/rounds/{}/decision"
        assert recruiter.post(decision.format(avery, technical), headers=REQUEST, json=REASON | {"outcome": "advance"}).status_code == 404
        assert manager.post(decision.format(avery, technical), headers=REQUEST, json=REASON | {"outcome": "hire"}).status_code == 422
        assert manager.post(decision.format(avery, technical), headers=REQUEST, json=REASON | {"outcome": "advance"}).status_code == 200
        assert manager.post(decision.format(bailey, technical), headers=REQUEST, json=REASON | {"outcome": "reject"}).status_code == 200
        assert manager.post(decision.format(bailey, technical), headers=REQUEST, json=REASON | {"outcome": "advance"}).status_code == 409
        assert manager.post(decision.format(avery, founder), headers=REQUEST, json=REASON | {"outcome": "advance"}).status_code == 200

        assert where(recruiter, base, avery) == ([("Resume screen", "passed"), ("Voice round", "passed"),
                                                 ("Technical interview", "passed"), ("Founder interview", "passed")], "ready_for_final_review")
        assert where(recruiter, base, bailey)[1] == "rejected"
        # A shortlist can't be re-approved without someone who has already started the next round.
        comparison = manager.get(base + "/assessment/evaluation?round=" + voice).json()
        swap = [item["session_id"] for item in comparison["candidates"] if item["name"] in ("Bailey Stone", "Casey Grove")]
        assert manager.post(base + "/assessment/finalists/approve", headers=REQUEST, json=REASON | {
            "snapshot": comparison["snapshot"], "session_ids": swap, "round_id": voice}).status_code == 409
        with environment.db.connect() as connection:
            actions = [row[0] for row in connection.execute("SELECT action FROM audit_events WHERE action LIKE 'plan.%' OR action LIKE 'round.%' ORDER BY id")]
        assert actions == ["plan.drafted", "plan.approved", "plan.drafted", "round.details_changed", "round.decided", "round.decided", "round.decided"]

        # Erasing a candidate also removes their interview outcomes.
        erase_candidate(environment.db, bailey, "operator:test")
        with environment.db.connect() as connection:
            assert connection.execute("SELECT COUNT(*) FROM round_decisions WHERE application_id = ?", (bailey,)).fetchone()[0] == 0


def test_two_voice_rounds_each_have_their_own_questions_and_shortlist(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        rounds = approve_plan(recruiter, manager, base, "custom", [
            {"kind": "async_voice", "name": "Screening questions"}, {"kind": "async_voice", "name": "Case questions"},
            {"kind": "live_interview", "name": "Founder interview", "interviewer": "Harshit"}])
        first, second = rounds[1]["id"], rounds[2]["id"]
        publish_round(recruiter, manager, base, first)
        publish_round(recruiter, manager, base, second)
        assert recruiter.get(base + "/assessment?round=" + second).json()["round"]["name"] == "Case questions"
        assert recruiter.get(base + "/assessment").json()["round"]["id"] == first  # the first voice round by default

        people = [shortlisted(environment, recruiter, opening, base, name) for name in ("Avery Quartz", "Bailey Stone", "Casey Grove")]
        # Round 2 shows nobody until round 1 moves people on.
        assert recruiter.get(base + "/assessment?round=" + second).json()["participants"] == []
        answer_round(environment, recruiter, candidate, people, [90, 80, 60])
        approve_shortlist(manager, base, first)

        state = recruiter.get(base + "/assessment?round=" + second).json()
        assert sorted(item["name"] for item in state["participants"]) == ["Avery Quartz", "Bailey Stone"]
        assert all(item["invitable"] for item in state["participants"])
        # Casey was not shortlisted in round 1, so can't be invited to round 2.
        assert recruiter.post(people[2][1] + "/assessment/link", headers=REQUEST, json=REASON).status_code == 409
        answer_round(environment, recruiter, candidate, people[:2], [70, 95])
        comparison = recruiter.get(base + "/assessment/evaluation?round=" + second).json()
        assert [item["name"] for item in comparison["candidates"]] == ["Bailey Stone", "Avery Quartz"]
        approve_shortlist(manager, base, second)
        assert where(recruiter, base, people[0][0])[0][3] == ("Founder interview", "current")
        # Each round keeps its own ranking.
        assert [item["name"] for item in recruiter.get(base + "/assessment/evaluation?round=" + first).json()["candidates"]] == [
            "Avery Quartz", "Bailey Stone", "Casey Grove"]
        assert recruiter.get(base + "/assessment/evaluation?round=unknown").status_code == 404
