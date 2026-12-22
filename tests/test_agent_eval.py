"""The screening agent through the eval gate, with a scripted model. The real-Bedrock run is a documented command, not a test."""

import json
import sys

import pytest

from agent_fakes import ScriptedModel, submit, tool_call
from interview_mvp.agents.evaluator import AgentEvaluator, bedrock_agent_evaluator
from interview_mvp.agents.runtime import Budget, bedrock_chat_model
from interview_mvp.evals import screening as screening_eval
from interview_mvp.evals.screening import BASELINE, acceptable, gate, load_cases, run
from interview_mvp.profile_schema import JobProfile
from interview_mvp.screening_rules import explicit_gap, screening_criteria


def baseline():
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def labelled_turns(case):
    """What a faithful agent would do for this case: read every section, then submit the labelled outcomes with real citations."""
    criteria = screening_criteria(JobProfile.model_validate(case["profile"]))
    findings = []
    for criterion in criteria:
        outcome = sorted(acceptable(case["expect"][criterion.id]), key=lambda value: value != "met")[0] if criterion.id in case["expect"] else "insufficient_evidence"
        if outcome == "demonstrated_gap":
            refs = [item["id"] for item in case["evidence"] if explicit_gap(criterion, item["excerpt"])][:1]
        elif outcome == "insufficient_evidence":
            refs = []
        else:
            refs = [case["evidence"][0]["id"]]
        findings.append((criterion.id, outcome, refs, "Labelled outcome."))
    sections = sorted({item["field"] for item in case["evidence"]})
    return [tool_call("get_section", field=section) for section in sections] + [submit(*findings)]


def labelled_agent(cases, **options):
    """An evaluator that picks the scripted model matching the case it is given, then runs the real graph."""
    evaluator = AgentEvaluator(None, model_id="fake-model", **options)

    def evaluate(criteria, evidence):
        case = next(item for item in cases if [e["excerpt"] for e in item["evidence"]] == [e.excerpt for e in evidence])
        evaluator.model = ScriptedModel(script=labelled_turns(case))
        return evaluator(criteria, evidence)

    evaluate.adapter = evaluator
    return evaluate


def test_the_agent_passes_the_gate_through_the_real_graph_and_scoring_with_a_scripted_model():
    cases = load_cases()
    evaluate = labelled_agent(cases)
    report = run(evaluate, cases, name="agent:fake")
    assert report["failed_cases"] == 0 and report["false_gap"] == 0 and report["injection_caught"] == report["injection_cases"]
    assert gate(report, baseline()) == []
    assert len(evaluate.adapter.outcomes) == len(cases) and not any(outcome.halt for outcome in evaluate.adapter.outcomes)
    assert "agent runs 17, halted 0" in evaluate.adapter.summary()


def test_the_gate_fails_an_agent_that_marks_everything_met():
    cases = load_cases()

    def over_eager(criteria, evidence):
        case = next(item for item in cases if [e["excerpt"] for e in item["evidence"]] == [e.excerpt for e in evidence])
        findings = [(item.id, "met", [evidence[0].id], "Looks fine.") for item in criteria]
        adapter = AgentEvaluator(ScriptedModel(script=[submit(*findings)]), model_id="fake-model")
        return adapter(criteria, evidence)

    problems = gate(run(over_eager, cases, name="agent:over-eager"), baseline())
    assert any("wrongly marked as met" in item for item in problems)


def test_a_halted_agent_is_conservative_in_the_eval_and_visible_in_its_summary():
    cases = load_cases()[:3]
    adapter = AgentEvaluator(ScriptedModel(script=[tool_call("get_section", field="skills")] * 40), model_id="fake-model",
                             budget=Budget(max_steps=1))
    report = run(adapter, cases, name="agent:halting")
    assert report["failed_cases"] == 0 and f"halted {len(cases)}" in adapter.summary()
    assert all(outcome.halt == "budget:steps" for outcome in adapter.outcomes)


def test_the_command_line_runs_the_agent_and_applies_the_gate(monkeypatch, capsys):
    cases = load_cases()
    evaluate = labelled_agent(cases)
    monkeypatch.setattr("interview_mvp.agents.evaluator.bedrock_agent_evaluator", lambda model_id: evaluate.adapter)
    monkeypatch.setattr(screening_eval, "run", lambda evaluator, *args, **kwargs: run(evaluate, cases, **kwargs))
    monkeypatch.setattr(sys, "argv", ["screening", "--agent", "some.model-id"])
    with pytest.raises(SystemExit) as exit_info:
        screening_eval.main()
    output = capsys.readouterr().out
    assert exit_info.value.code == 0 and "agent:some.model-id" in output and "gate: PASS" in output and "agent runs 17" in output

    monkeypatch.setattr(sys, "argv", ["screening", "--agent", "m", "--bedrock", "m"])
    with pytest.raises(SystemExit):
        screening_eval.main()
    monkeypatch.setattr(sys, "argv", ["screening", "--agent", "m", "--write-baseline"])
    with pytest.raises(SystemExit):
        screening_eval.main()


def test_the_bedrock_chat_model_is_built_for_converse_with_tools_and_no_network(monkeypatch):
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-only")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-only")
    model = bedrock_chat_model("us.example.model-v1:0")
    assert (model.model_id, model.temperature, model.region_name) == ("us.example.model-v1:0", 0, "us-east-1")
    from interview_mvp.agents.tools import ScreeningTools
    assert model.bind_tools(ScreeningTools([]).tools()) is not None
    assert bedrock_agent_evaluator("us.example.model-v1:0").model_id == "us.example.model-v1:0"
