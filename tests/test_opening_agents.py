"""Job setup and assessment design: drafts a hiring manager approves, and what the code refuses to offer."""

import json

import pytest

from interview_mvp.agents.assessment_design import DRAFTS, criteria_view, design_problems
from interview_mvp.agents.drafting import draft_until_clean
from interview_mvp.agents.openings import LEASE_SECONDS, OpeningAgentWorker
from interview_mvp.job_intake import DraftWorker
from interview_mvp.operations import set_agents_pause
from interview_mvp.profile_generator import local_suggestion
from interview_mvp.profile_schema import JobProfile
from test_approvals import approve, inbox, look, only, people, rows  # noqa: F401
from test_candidate_agents import Model
from test_hiring_plans import approve_plan
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m2 import create_draft, get_draft, opening_fixture, save_draft
from test_m4 import SCREENING_PROFILE, opening_with_policy
from test_round_types import SCORECARD, publish_content

NOTES = """Backend engineer for our hiring product.
Responsibilities: Build and run APIs
Must have: Python
Nice to have: Terraform"""
SETUP = {
    "role_summary": "Build the APIs behind our hiring product.", "responsibilities": ["Build and run APIs"], "mandatory": ["Python"], "preferred": ["Terraform"],
    "competencies": [{"name": "Python", "evidence": "Shipped Python services", "weight": 70}, {"name": "Operations", "evidence": "Ran services in production", "weight": 30}],
    "experience": "Two years building backend services, or equivalent projects", "availability": "Full time, within 30 days",
    "answers": [], "assumptions": ["Two years of experience is a guess for this level."], "plan_template": "engineer", "plan_reason": "A take-home shows how they build."}


@pytest.fixture(autouse=True)
def agents_on(monkeypatch):
    monkeypatch.setenv("INTERVIEW_AGENTS", "job_setup=propose,assessment_design=propose")
    monkeypatch.setenv("INTERVIEW_AGENT_MODEL_ID", "fake-model")


def run(environment, *answers, **options):  # noqa: F811
    model = Model(*answers)
    worker = OpeningAgentWorker(environment.db, converse=model, **options)
    return model, worker


def drain(worker):
    while worker.run_once():
        pass


def drafted(environment, recruiter, answer=True):  # noqa: F811
    opening, base = opening_fixture(environment, recruiter)
    draft = create_draft(recruiter, base, intake=NOTES, generate=True)
    assert DraftWorker(environment.db, local_suggestion).run_once()
    generated = get_draft(recruiter, base, draft["id"])
    questions = [{"field": item["field"], "question": item["question"], "answer": "Agreed as written."} for item in generated["profile"]["clarifications"]]
    return opening, base, generated, SETUP | {"answers": questions}


# ---- job setup -------------------------------------------------------------------------------------------------------------

def test_rough_notes_become_criteria_and_a_plan_the_manager_approves(people):  # noqa: F811
    environment, recruiter, manager = people
    opening, base, generated, setup = drafted(environment, recruiter)
    assert generated["approval_issues"]
    look(environment, opening, job_setup="propose")
    look(environment, opening, job_setup="propose")
    model, worker = run(environment, SETUP, setup)                    # the first attempt leaves the open questions unanswered
    drain(worker)
    assert len(model.requests) == 2 and "Answer all open clarification questions" in json.dumps(model.requests[1]["messages"])
    assert get_draft(recruiter, base, generated["id"]) == generated and recruiter.get(base).json()["state"] == "draft"
    criteria = only(manager, "job.criteria")
    assert "needs_attention" in {flag["id"] for flag in criteria["flags"]} and not criteria["bulk"]
    assert any("guess" in line["rationale"] for line in criteria["evidence"])
    assert not only(recruiter, "job.criteria")["can_decide"] and approve(recruiter, criteria).status_code == 403
    assert approve(manager, criteria).status_code == 200
    assert approve(manager, only(manager, "job.plan")).status_code == 200
    now = recruiter.get(base).json()
    assert now["state"] == "active" and now["active_criteria_id"] == generated["id"]
    approved = get_draft(recruiter, base, generated["id"])
    assert approved["approved_by"] == environment.ids["manager"] and approved["profile"]["mandatory"] == ["Python"]
    assert [item["kind"] for item in recruiter.get(base + "/plan").json()["active"]["rounds"]] == [
        "resume_screen", "async_voice", "take_home", "live_interview", "live_interview"]


def test_the_agent_leaves_a_draft_a_person_edited_and_a_later_edit_retires_its_proposal(people):  # noqa: F811
    environment, recruiter, manager = people
    opening, base, generated, setup = drafted(environment, recruiter)
    look(environment, opening, job_setup="propose")
    _, worker = run(environment, setup)
    drain(worker)
    item = only(manager, "job.criteria")
    assert save_draft(recruiter, base, generated, SCREENING_PROFILE).status_code == 200
    assert approve(manager, item).status_code == 409
    look(environment, opening, job_setup="propose")
    assert get_draft(recruiter, base, generated["id"])["profile"]["mandatory"] == ["Kubernetes"]
    assert len(rows(environment, "SELECT * FROM opening_agent_runs")) == 1


def test_keeping_the_criteria_as_a_draft_and_choosing_another_plan(people):  # noqa: F811
    environment, recruiter, manager = people
    opening, base, generated, setup = drafted(environment, recruiter)
    look(environment, opening, job_setup="propose")
    _, worker = run(environment, setup)
    drain(worker)
    assert approve(manager, only(manager, "job.criteria"), changes={"as_draft": True}, justification="To edit").status_code == 200
    draft = get_draft(recruiter, base, generated["id"])
    assert draft["approved_at"] is None and draft["profile"]["availability"] == SETUP["availability"]
    plan = only(manager, "job.plan")
    assert approve(manager, plan, changes={"template": "nonsense"}, justification="x").status_code == 422
    assert approve(manager, plan, changes={"template": "frontline"}, justification="Short process").status_code == 200
    assert [item["kind"] for item in recruiter.get(base + "/plan").json()["active"]["rounds"]] == ["resume_screen", "knockout", "live_interview"]


@pytest.mark.parametrize("change, told", [
    ({"mandatory": ["Python", "Ten years in fintech"]}, "from mandatory to preferred"),
    ({"preferred": ["Unmarried candidates"], "competencies": [{"name": "Python", "evidence": "Male, aged under 30", "weight": 100}]}, "personal characteristic"),
    ({"competencies": [{"name": "Python", "evidence": "Services", "weight": 90}]}, "must total 100")])
def test_criteria_that_raise_the_bar_or_discriminate_are_never_offered(people, change, told):  # noqa: F811
    environment, recruiter, manager = people
    opening, base, generated, setup = drafted(environment, recruiter)
    look(environment, opening, job_setup="propose")
    model, worker = run(environment, *[setup | change] * 3)
    drain(worker)
    assert told in json.dumps(model.requests[1]["messages"], ensure_ascii=False) and inbox(manager) == []
    assert "agent.nothing_prepared" in {event["action"] for event in recruiter.get(base + "/audit").json()}


# ---- assessment design -----------------------------------------------------------------------------------------------------

RUBRIC = "Strong: names the trade-offs and a measured result. Partial: describes the work without a result. Weak: general statements only."
VOICE = {"questions": [
    {"text": "Tell me about a Python service you built and the hardest decision in it.", "rubric": RUBRIC,
     "variants": [{"text": "Describe a Python program you are proud of and what you would change.", "rubric": RUBRIC}], "covers": ["competency-1"]},
    {"text": "Walk me through how you would set up continuous integration for a new team.", "rubric": RUBRIC, "variants": [], "covers": ["competency-2"]}]}
CHOICE = {"type": "choice", "options": ["A list", "A tuple", "A set", "A string"], "covers": ["competency-1"]}
WRITTEN = {"questions": [CHOICE | {"text": "Which of these Python values can be changed in place and keeps order?", "correct": 0},
                         {"type": "short", "text": "Explain what a CI pipeline should block.", "rubric": "Failing tests and unreviewed changes", "points": 5,
                          "covers": ["competency-2"]}], "time_limit_minutes": 20, "pass_mark": 60}


def designing(people, template="campus", rounds=None):  # noqa: F811
    environment, recruiter, manager = people
    opening, base = opening_with_policy(environment, recruiter, manager)
    return environment, recruiter, manager, opening, base, approve_plan(recruiter, manager, base, template, rounds)


def test_voice_questions_are_drafted_checked_and_published_on_approval(people):  # noqa: F811
    environment, recruiter, manager, opening, base, rounds = designing(people, "custom", [{"kind": "async_voice", "name": "Voice round"}])
    look(environment, opening, assessment_design="propose")
    thin = {"questions": [VOICE["questions"][0] | {"rubric": "Good answer"}, VOICE["questions"][0] | {"text": "Do you know Python?"}]}
    model, worker = run(environment, thin, VOICE, {"same": [False]})
    drain(worker)
    problems = model.requests[1]["messages"][-1]["content"][0]["text"]
    for expected in ("No question covers: CI", "needs a rubric that describes", "yes or no"):
        assert expected in problems
    assert recruiter.get(base + "/assessment").json()["latest"] is None                # nothing is saved before approval
    item = only(manager, "round.content")
    assert approve(recruiter, item).status_code == 403 and approve(manager, item).status_code == 200
    published = recruiter.get(base + "/assessment").json()["published"]
    assert [question["text"] for question in published["questions"]] == [question["text"] for question in VOICE["questions"]]
    assert published["questions"][0]["variants"] == []                                 # the second reading found it asked for something else
    assert published["approved_by"] == environment.ids["manager"] and published["settings"]["identity_mode"] == "email_code"
    look(environment, opening, assessment_design="propose")
    assert len(rows(environment, "SELECT * FROM opening_agent_runs")) == 1


def test_a_test_is_solved_blind_and_a_doubtful_key_is_flagged(people):  # noqa: F811
    environment, recruiter, manager, opening, base, rounds = designing(people, "custom", [{"kind": "written_test", "name": "Test"}])
    look(environment, opening, assessment_design="propose")
    model, worker = run(environment, WRITTEN, {"answers": [2]})
    drain(worker)
    assert "correct" not in model.requests[1]["messages"][0]["content"][0]["text"]
    item = only(manager, "round.content")
    assert {flag["id"] for flag in item["flags"]} == {"needs_attention"} and "question 1" in item["evidence"][0]["rationale"]
    assert approve(manager, item, changes={"as_draft": True}, justification="To check the key").status_code == 200
    state = recruiter.get(base + f"/rounds/{rounds[1]['id']}/work").json()
    assert state["published"] is None and state["latest"]["content"]["questions"][0]["correct"] == 0


def test_content_a_person_started_is_never_replaced_and_scorecards_need_no_model(people):  # noqa: F811
    environment, recruiter, manager, opening, base, rounds = designing(people, "custom", [
        {"kind": "live_interview", "name": "Panel"}, {"kind": "live_interview", "name": "Founder"}])
    publish_content(recruiter, manager, base, rounds[1]["id"], SCORECARD)
    look(environment, opening, assessment_design="propose")
    model, worker = run(environment)
    drain(worker)
    item = only(manager, "round.content")
    assert model.requests == [] and item["payload"]["content"]["focus_areas"] == ["Python", "CI"]
    publish_content(recruiter, manager, base, rounds[2]["id"], SCORECARD)
    assert approve(manager, item).status_code == 409


def voice(text=None, rubric=RUBRIC, main=None):
    first = VOICE["questions"][0]
    first = first | {"text": main or first["text"], "variants": [{"text": text or first["variants"][0]["text"], "rubric": rubric}]}
    return DRAFTS["async_voice"].model_validate({"questions": [first, VOICE["questions"][1]]})


def test_a_problem_in_an_alternative_version_names_and_quotes_that_version():
    assert design_problems("async_voice", voice(), CRITERIA) == []
    closed, = design_problems("async_voice", voice("Have you ever used a till?"), CRITERIA)
    assert closed.startswith("The alternative version of question 1 can be answered with yes or no") and "“Have you ever used a till?”" in closed
    thin, = design_problems("async_voice", voice(rubric="Good answer"), CRITERIA)
    assert thin.startswith("The alternative version of question 1 needs a rubric") and "“Good answer”" in thin
    main, = design_problems("async_voice", voice(main="Do you know Python?"), CRITERIA)
    assert main.startswith("Question 1 can be answered")


@pytest.mark.parametrize("text, open_question", [
    ("Can you describe a time you dealt with an upset customer?", True), ("Could you please walk me through closing a till?", True),
    ("Would you tell us about a busy shift?", True), ("Can you give an example of a mistake you corrected?", True),
    ("Can you tell me if you have used a till?", False), ("Can you use a till?", False), ("Would you work weekends?", False),
    ("Have you ever used a till?", False), ("Are you comfortable with customers?", False)])
def test_a_polite_invitation_is_an_open_question(text, open_question):
    assert (design_problems("async_voice", voice(text), CRITERIA) == []) is open_question


def test_a_reply_in_the_wrong_shape_does_not_lose_the_draft_or_its_problems():
    draft = voice("Have you ever used a till?").model_dump(mode="json")
    check = lambda candidate: design_problems("async_voice", candidate, CRITERIA)
    model = Model({"zebra": 1}, draft, {"zebra": 1}, VOICE)
    done, problems = draft_until_clean(model, "fake", DRAFTS["async_voice"], "system", {"task": 1}, check, attempts=4)
    assert problems == [] and done.model_dump(mode="json") == VOICE
    said = [json.dumps(request["messages"], ensure_ascii=False) for request in model.requests]
    assert "That was not valid" in said[1] and "Fix these problems" not in said[1]          # nothing readable yet
    assert "Fix these problems" in said[2] and "That was not valid" not in said[2]
    assert all(part in said[3] for part in ("That was not valid", "Fix these problems", "Have you ever used a till?"))
    assert "zebra" not in said[3]                                                           # the unreadable reply is not echoed
    assert [message["role"] for message in model.requests[3]["messages"]] == ["user", "assistant", "user"]


CRITERIA = criteria_view(JobProfile.model_validate(SCREENING_PROFILE | {"availability": "Within 30 days", "experience": "2 years"}))


@pytest.mark.parametrize("kind, draft, problem", [
    ("knockout", {"questions": [{"text": "How many years have you worked?", "type": "number", "minimum": 2, "covers": ["experience"]}]}, None),
    ("knockout", {"questions": [{"text": "How many years have you worked?", "type": "number", "minimum": 5, "covers": ["experience"]}]}, "does not state"),
    ("knockout", {"questions": [{"text": "Know Terraform?", "type": "yes_no", "required": "yes", "covers": ["preferred-1"]}]}, "only test a mandatory"),
    ("knockout", {"questions": [{"text": "Are you married?", "type": "yes_no", "required": "no", "covers": ["availability"]}]}, "personal characteristic"),
    ("knockout", {"questions": [{"text": "Know Kubernetes?", "type": "yes_no", "covers": ["mandatory-1"]}]}, "breaks the round's limits"),
    ("written_test", WRITTEN, None),
    ("written_test", {"questions": [CHOICE | {"text": "Which?", "correct": 7}, WRITTEN["questions"][1]]}, "breaks the round's limits"),
    ("written_test", {"questions": [WRITTEN["questions"][0], WRITTEN["questions"][0], WRITTEN["questions"][1]]}, "nearly the same"),
    ("written_test", {"questions": [CHOICE | {"text": "Which skill is most important for learning new tools?", "correct": 2}, WRITTEN["questions"][1]]},
     "asks for an opinion"),
    ("written_test", {"questions": [CHOICE | {"text": "What is the first step in an incident?", "correct": 2}, WRITTEN["questions"][1]]}, "asks for an opinion"),
    ("written_test", {"questions": [CHOICE | {"text": "Which of these best describes your availability to start?", "correct": 2}, WRITTEN["questions"][1]]},
     "asks about the candidate"),
    ("written_test", {"questions": [CHOICE | {"text": "Which type keeps insertion order and can change?", "correct": 0}, *WRITTEN["questions"][1:]]}, None),
    ("take_home", {"brief": "Explain a race condition in Python.", "rubric": "Clarity", "due_days": 5, "covers": ["competency-1"]}, None),
    ("take_home", {"brief": "Do it.", "rubric": "Clarity", "due_days": 90, "covers": ["competency-1"]}, "breaks the round's limits"),
    ("manual_step", {"instructions": "Call the referee.", "covers": ["nonsense"]}, "unknown criterion ids")])
def test_design_rules(kind, draft, problem):
    found = design_problems(kind, DRAFTS[kind].model_validate(draft), CRITERIA)
    assert (found == []) if problem is None else any(problem in item for item in found)


def test_rounds_that_give_points_never_test_availability_or_years():
    profile = JobProfile.model_validate(SCREENING_PROFILE | {"availability": "Within 30 days", "experience": "2 years"})
    assert {"availability", "experience"} <= set(criteria_view(profile, "knockout"))
    assert not {"availability", "experience"} & set(criteria_view(profile, "written_test"))


# ---- the queue -------------------------------------------------------------------------------------------------------------

def test_runs_retry_with_a_wait_give_up_and_respect_the_pause(people):  # noqa: F811
    environment, recruiter, manager, opening, base, rounds = designing(people, "custom", [{"kind": "async_voice", "name": "Voice round"}])
    look(environment, opening, assessment_design="propose")
    now = [rows(environment, "SELECT ready_at FROM opening_agent_runs")[0]["ready_at"] + 1]
    model, worker = run(environment, *[RuntimeError("down")] * 3, clock=lambda: now[0])
    set_agents_pause(environment.db, True, "operator:test", "Holding")
    assert not worker.run_once()
    set_agents_pause(environment.db, False, "operator:test", "Going on")
    assert worker.run_once() and not worker.run_once()                                 # waits before the next attempt
    now[0] += 10_000
    assert worker.run_once()
    now[0] += 10_000
    assert worker.run_once()
    now[0] += 10_000
    assert not worker.run_once() and rows(environment, "SELECT status, attempts FROM opening_agent_runs") == [{"status": "failed", "attempts": 3}]
    assert inbox(manager) == []


def test_a_run_that_lost_its_lease_writes_nothing_and_the_next_worker_finishes_it(people):  # noqa: F811
    environment, recruiter, manager, opening, base, rounds = designing(people, "custom", [{"kind": "async_voice", "name": "Voice round"}])
    look(environment, opening, assessment_design="propose")
    start = rows(environment, "SELECT ready_at FROM opening_agent_runs")[0]["ready_at"] + 1
    _, second = run(environment, VOICE, {"same": [True]}, clock=lambda: start + LEASE_SECONDS + 5000)
    slow = Model(VOICE | {"questions": []}, VOICE)                                    # the second worker also asks if the versions are equal

    def stalled(**request):
        answer = slow(**request)
        if len(slow.requests) == 1:
            with environment.db.connect(write=True) as connection:                     # the lease ran out during the first call
                connection.execute("UPDATE opening_agent_runs SET status = 'queued', lease_token = NULL, lease_until = NULL")
            assert second.run_once()
        return answer
    first = OpeningAgentWorker(environment.db, converse=stalled, clock=lambda: start)
    assert first.run_once() and len(slow.requests) == 1
    assert len(inbox(manager)) == 1
