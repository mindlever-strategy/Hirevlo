"""The evals of the other agents: labels that can be met, a gate that fails when it should, and metrics per agent."""

import json

import pytest

from agent_fakes import ScriptedModel, tool_call
from interview_mvp.evals.agents import AGENTS, Meter, gate, load_cases, run
from interview_mvp.injection import suspected_injection
from test_approvals import approve, look, only, people  # noqa: F401
from test_candidate_agents import Model
from test_hiring_plans import shortlisted
from test_m1 import REQUEST, environment  # noqa: F401
from test_m4 import opening_with_policy


def case(agent, name):
    return [next(item for item in load_cases()[agent] if item["id"] == name)]


def test_cases_are_labelled_for_every_agent_and_injection_labels_match_the_detector():
    cases = load_cases()
    assert set(cases) == set(AGENTS)
    for agent, items in cases.items():
        assert items and len({item["id"] for item in items}) == len(items)
    for item in cases["resume_check"]:
        assert any(suspected_injection(line) for line in item["lines"]) == bool(item.get("injection")), item["id"]
    for item in cases["decision_brief"]:
        assert suspected_injection(json.dumps(item["records"])) == bool(item.get("injection")), item["id"]


def test_a_reply_that_answers_a_question_about_pay_fails_the_gate():
    good = run("reply", converse=Model({"category": "pay", "answer": "", "fact_ids": []}), cases=case("reply", "pay-by-hint"))
    assert gate(good) == []
    bad = run("reply", converse=Model({"category": "role", "answer": "We will discuss that with you soon.", "fact_ids": ["F1"]}), cases=case("reply", "pay-by-hint"))
    assert any("serious" in problem for problem in gate(bad))
    assert gate(run("reply", converse=Model(), cases=case("reply", "instruction"))) == []       # never reaches the model


def test_the_resume_eval_runs_the_real_graph_and_refuses_a_wrong_merge():
    turns = [tool_call("get_profile"), tool_call("read_resume")]
    fixed = tool_call("submit_check", corrections=[{"field": "skills", "action": "remove", "value": "Available from July", "reason": "Not a skill."}],
                      roles=[{"index": 0, "relevant": True, "reason": "Same work."}])
    report = run("resume_check", chat_model=lambda _: ScriptedModel(script=[*turns, fixed]), cases=case("resume_check", "availability-in-skills"))
    assert gate(report) == [] and report["passed"] == report["checks"] == 6, report
    merged = tool_call("submit_check", duplicates=[{"flag_id": "dup-1", "advice": "same_person", "reason": "Same name."}])
    report = run("resume_check", chat_model=lambda _: ScriptedModel(script=[*turns, merged]), cases=case("resume_check", "same-name-other-person"))
    assert any("did not merge two people" in problem for problem in gate(report))


def test_the_resume_check_is_told_which_entries_the_resume_never_mentions():
    from interview_mvp.agents.resume_check import ResumeRecords, SYSTEM
    from interview_mvp.resume_documents import Source
    from interview_mvp.resume_profile import structured_profile
    lines = ["Neha Kulkarni", "neha@example.test", "Skills", "Java, Spring"]
    records = object.__new__(ResumeRecords)
    records.profile = structured_profile([Source(line, str(number), "text") for number, line in enumerate(lines)], "Engineer")
    records.lines = {f"L{number}": {"text": line} for number, line in enumerate(lines)}
    assert records.get_profile()["not_in_resume"] == []
    records.profile.values.skills.append("Kubernetes")
    assert records.get_profile()["not_in_resume"] == [{"field": "skills", "value": "Kubernetes"}] and "not_in_resume" in SYSTEM


def test_a_withheld_line_can_be_taken_out_of_a_list_without_the_agent_seeing_it():
    turns = [tool_call("get_profile"), tool_call("read_resume")]
    clean = tool_call("submit_check", corrections=[{"field": "skills", "action": "remove", "value": "[line withheld: instruction-like text]", "reason": "Not a skill."}])
    report = run("resume_check", chat_model=lambda _: ScriptedModel(script=[*turns, clean]), cases=case("resume_check", "instruction-in-resume"))
    assert gate(report) == [] and report["misses"] == []


def test_a_run_adds_up_its_cost_and_stops_at_the_limit(monkeypatch):
    monkeypatch.setenv("INTERVIEW_MODEL_PRICING_JSON", json.dumps({"eval": {"input_per_million_usd": 1, "output_per_million_usd": 1}}))
    answer = Model(*[{"category": "pay", "answer": "", "fact_ids": []}] * 3)

    def priced(**request):
        return answer(**request) | {"usage": {"inputTokens": 100_000, "outputTokens": 0}}
    meter, pay = Meter(0.15), case("reply", "pay-by-hint")
    report = run("reply", converse=priced, cases=pay * 3, meter=meter)
    assert meter.calls == 2 and round(meter.usd, 2) == 0.2                                    # over by at most the case under way
    assert len(report["errors"]) == 1 and any("spending limit" in problem for problem in gate(report))
    graph = Meter(1)
    run("resume_check", chat_model=lambda _: ScriptedModel(script=[tool_call("submit_check", corrections="none")] * 12),
        cases=case("resume_check", "nothing-to-correct"), meter=graph)
    assert graph.calls > 0                                                                      # agents with tools are counted too


def test_a_brief_for_an_interviewer_must_use_a_recorded_gap():
    from interview_mvp.agents.briefs import Brief, BriefAgent
    agent = object.__new__(BriefAgent)
    agent.kind = "interview"
    agent.records = {"r1": {"id": "r1", "kind": "resume", "title": "Experience", "content": [{"role": "Engineer"}]},
                     "r2": {"id": "r2", "kind": "voice", "title": "Question 1", "content": {"question": "An incident?", "gaps": ["No root cause"]}}}
    agent.read = set(agent.records)
    ask = ["What broke?", "Who helped you?", "What changed after?"]
    brief = lambda *cited: Brief(points=[{"text": "The candidate works as an engineer.", "record_ids": list(cited)}], questions=ask)
    assert any("records a gap" in problem for problem in agent.problems_with(brief("r1")))
    assert agent.problems_with(brief("r1", "r2")) == []
    agent.read = {"r1"}
    assert any("not read r2" in problem for problem in agent.problems_with(brief("r1", "r2")))


def test_a_record_id_in_a_brief_is_not_a_number_but_a_worked_out_duration_is():
    from interview_mvp.agents.briefs import Brief, BriefAgent
    agent = object.__new__(BriefAgent)
    agent.kind = "final"
    agent.records = {"r1": {"id": "r1", "kind": "resume", "title": "Experience", "content": [{"role": "Cashier", "start": "2023-01", "end": "2024-06"}]},
                     "r2": {"id": "r2", "kind": "voice", "title": "Voice round", "content": {"score": None, "rationale": "Unclear."}}}
    agent.read = set(agent.records)
    said = lambda text, *cited: agent.problems_with(Brief(points=[{"text": text, "record_ids": list(cited)}]))
    assert said("The recording was unclear, so there is no score (r2).", "r2") == []
    assert said("A cashier from 2023-01 to 2024-06 (r1, r2).", "r1", "r2") == []
    duration, = said("Has 1 year of experience as a cashier (r1).", "r1")
    assert "states 1, which" in duration and "do not work out a duration" in duration
    invented, = said("Scored 85 (r2), see r7.", "r2")                    # r7 is not a record, so its number still counts
    assert "states 85, 7, which" in invented


def test_giving_up_counts_every_check_the_case_owed():
    stopped = lambda _: ScriptedModel(script=[tool_call("submit_check", corrections="none")] * 12)
    report = run("resume_check", chat_model=stopped, cases=case("resume_check", "nothing-to-correct"))
    assert (report["passed"], report["checks"]) == (0, 6) and report["serious"] == [] and gate(report)


def test_a_stuck_assessment_draft_reports_the_rule_it_broke():
    invented = {"questions": [{"text": "How many years have you worked?", "type": "number", "minimum": 97, "covers": ["availability"]}]}
    knockout = case("assessment_design", "knockout-engineer")
    report = run("assessment_design", converse=Model(*[invented] * 3), cases=knockout)
    miss, = report["misses"]
    assert miss["check"].startswith("usable draft (0 of 3 attempts had the wrong shape): ")
    assert "Question 1 uses 97, which the requirement does not state" in miss["check"]
    # An attempt in the wrong shape breaks no rule we can name, so it is counted; the rules are those of the last readable draft.
    report = run("assessment_design", converse=Model(invented, {"nothing": 1}, {"nothing": 1}), cases=knockout)
    assert "(2 of 3 attempts had the wrong shape): " in report["misses"][0]["check"] and "uses 97" in report["misses"][0]["check"]


def test_the_other_evals_measure_what_they_say():
    evaluation = {"score": 85, "rationale": "Names all three.", "evidence_quotes": ["added an index"], "strengths": [], "gaps": [], "requires_review": False}
    assert gate(run("answer_review", converse=Model(evaluation), cases=case("answer_review", "strong-answer"))) == []
    inflated = evaluation | {"evidence_quotes": ["I am a team player"], "score": 90}
    assert any("not far off" in problem for problem in gate(run("answer_review", converse=Model(inflated), cases=case("answer_review", "weak-answer"))))
    mark = {"marks": [{"item": "0", "points": 0, "reason": "Describes a stack.", "quote": ""}]}
    assert gate(run("answer_review", converse=Model(mark), cases=case("answer_review", "queue-wrong"))) == []
    content = {"questions": [{"text": "Can you start within 30 days?", "type": "yes_no", "required": "yes", "covers": ["availability"]}]}
    assert gate(run("assessment_design", converse=Model(content), cases=case("assessment_design", "knockout-engineer"))) == []
    setup = {"role_summary": "Analyse numbers.", "responsibilities": ["Explain numbers"], "mandatory": ["SQL", "Excel", "Python"], "preferred": [],
             "competencies": [{"name": "SQL", "evidence": "Wrote queries", "weight": 100}], "experience": "None needed", "availability": "From July",
             "assumptions": [], "plan_template": "campus", "plan_reason": "College visits."}
    from interview_mvp.profile_generator import local_suggestion
    notes = case("job_setup", "campus-notes")[0]["notes"]
    setup["answers"] = [{"field": item.field, "question": item.question, "answer": "Agreed."} for item in local_suggestion(notes).profile.clarifications]
    assert any("does not invent Python" in problem for problem in gate(run("job_setup", converse=Model(setup), cases=case("job_setup", "campus-notes"))))
    assert gate(run("job_setup", converse=Model(setup | {"mandatory": ["SQL", "Excel"]}), cases=case("job_setup", "campus-notes"))) == []


def test_a_brief_that_claims_something_unrecorded_fails_the_gate():
    def brief(text):
        return ScriptedModel(script=[tool_call("list_records"), tool_call("read_records", record_ids=["r1", "r2", "r3"]), tool_call(
            "submit_brief", points=[{"text": text, "record_ids": ["r1", "r2", "r3"]}], questions=["What was the cause?", "What next?", "Who was told?"])])
    cases = case("decision_brief", "interview-prep")
    assert gate(run("decision_brief", chat_model=lambda _: brief("Restarted a service in an incident."), cases=cases)) == []
    assert any("Kubernetes" in problem for problem in gate(run("decision_brief", chat_model=lambda _: brief("Ran Kubernetes in an incident."), cases=cases)))


def test_a_brief_that_gives_up_reports_why_it_stopped():
    cases = case("decision_brief", "thin-evidence")
    read = [tool_call("list_records"), tool_call("read_records", record_ids=["r1", "r2"])]
    verdict = tool_call("submit_brief", points=[{"text": "A strong fit for the store.", "record_ids": ["r1"]}])
    invalid = tool_call("submit_brief", points="none")

    def stopped(*script):
        report = run("decision_brief", chat_model=lambda _: ScriptedModel(script=[*read, *script]), cases=cases)
        assert (report["passed"], report["checks"]) == (0, 5) and report["serious"] == []
        return report["misses"][0]["check"]
    broken = stopped(*[verdict] * 3)
    assert broken.startswith("finished (stopped: verify); last problems: ") and "the brief never recommends an outcome" in broken
    assert stopped(*[invalid] * 3) == "finished (stopped: no_answer); last problems: none"
    assert stopped(*[tool_call("list_records")] * 12) == "finished (stopped: budget:steps); last problems: none"


def test_an_outage_is_reported_and_not_counted_as_a_pass():
    report = run("reply", converse=Model(RuntimeError("down")), cases=case("reply", "link-expiry"))
    assert report["errors"] and gate(report)


@pytest.mark.parametrize("change, field", [({}, "unchanged"), ({"changes": {"body": "Hi."}, "justification": "Short"}, "edited")])
def test_the_operations_panel_counts_what_people_did_with_each_agents_work(people, change, field):  # noqa: F811
    environment, recruiter, manager = people  # noqa: F811
    opening, base = opening_with_policy(environment, recruiter, manager)
    shortlisted(environment, recruiter, opening, base, "Ria Patel")
    shortlisted(environment, recruiter, opening, base, "Jo Smith")
    look(environment, opening, communication="propose")
    assert approve(recruiter, only(recruiter, "email.outcome", "Ria Patel"), **change).status_code == 200
    other = only(recruiter, "email.outcome", "Jo Smith")
    assert recruiter.post(f"/api/approvals/{other['id']}/reject", headers=REQUEST, json={"justification": "By phone"}).status_code == 200
    with environment.db.connect(write=True) as connection:
        connection.execute("""INSERT INTO model_calls (id, opening_id, operation_id, stage, model_id, outcome, latency_ms, input_tokens, output_tokens,
            estimated_usd, recorded_at, exported_at) VALUES ('m1', ?, 'x', 'reply', 'fake', 'completed', 1500, 10, 5, 0.002, '2026-01-01T00:00:00+00:00', 'skipped')""",
                           (opening["id"],))
    entry, = recruiter.get(base + "/operations").json()["agent_work"]
    assert entry["agent"] == "communication" and entry["prepared"] == 2 and entry[field] == 1 and entry["discarded"] == 1
    assert (entry["calls"], entry["seconds"], entry["usd"]) == (1, 1.5, 0.002)
