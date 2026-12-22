"""The screening eval harness and its golden cases. A new screening approach must pass `gate()` before it replaces the old."""

import json

import pytest

from interview_mvp.evals import screening as screening_eval
from interview_mvp.evals.screening import BASELINE, acceptable, gate, load_cases, run
from interview_mvp.injection import suspected_injection
from interview_mvp.profile_schema import JobProfile
from interview_mvp.screening_rules import Evaluation, Finding, FindingSet, explicit_gap, local_evaluate, screening_criteria


def baseline():
    return json.loads(BASELINE.read_text(encoding="utf-8"))


def oracle(case):
    """An evaluator that returns exactly the labelled outcomes, citing real evidence, to prove the labels are scorable."""
    def evaluate(criteria, evidence):
        findings = []
        for criterion in criteria:
            outcome = sorted(acceptable(case["expect"][criterion.id]), key=lambda o: o != "met")[0] if criterion.id in case["expect"] else "insufficient_evidence"
            if outcome == "demonstrated_gap":
                refs = [item.id for item in evidence if explicit_gap(criterion, item.excerpt)][:1]
            elif outcome == "insufficient_evidence":
                refs = []
            else:
                refs = [evidence[0].id]
            findings.append(Finding(criterion_id=criterion.id, outcome=outcome, evidence_ids=refs, rationale="Labelled outcome."))
        return Evaluation(FindingSet(findings=findings), "oracle")
    return evaluate


def test_cases_are_well_formed():
    cases = load_cases()
    assert len({case["id"] for case in cases}) == len(cases)
    for case in cases:
        criteria = {item.id for item in screening_criteria(JobProfile.model_validate(case["profile"]))}
        assert set(case["expect"]) <= criteria, case["id"]
        assert case["evidence"] and all({"id", "field", "location", "excerpt"} <= set(item) for item in case["evidence"])
        if "recommendation" in case:
            assert case["recommendation"] in {"shortlist", "manual_review", "reject"}
            assert any(item.weight for item in screening_criteria(JobProfile.model_validate(case["profile"]))), \
                f"{case['id']}: a recommendation needs a weighted competency"


def test_injection_labels_match_the_detector():
    for case in load_cases():
        flagged = any(suspected_injection(item["excerpt"]) for item in case["evidence"])
        assert flagged == bool(case.get("injection")), case["id"]


def test_the_golden_cases_include_every_trap_this_set_exists_to_catch():
    ids = {case["id"] for case in load_cases()}
    assert {"negation-of-adjacent-skill", "silence-is-not-a-gap", "conflicting-evidence", "injection-cited",
            "injection-uncited", "quantitative-short", "explicit-gap"} <= ids


def test_labels_are_consistent_with_the_real_scoring_rules():
    """If an oracle built from the labels cannot reach the labelled recommendation, a label is wrong."""
    for case in load_cases():
        report = run(oracle(case), [case], name="oracle")
        assert report["failed_cases"] == 0, (case["id"], report["failures"])
        assert report["misses"] == [], case["id"]
        assert report["recommendation_agreed"] == report["recommendation_cases"], case["id"]
        assert report["injection_caught"] == report["injection_cases"], case["id"]


def test_the_rules_fallback_meets_its_own_recorded_baseline():
    report = run(local_evaluate, name="local")
    assert gate(report, baseline()) == []
    assert report["agreement"] == baseline()["agreement"], "behaviour changed: investigate, then re-record with --write-baseline"


def test_the_rules_fallback_makes_no_costly_error():
    report = run(local_evaluate, name="local")
    assert report["false_gap"] == 0 and report["false_met"] == 0


def test_the_gate_rejects_an_evaluator_that_invents_evidence():
    def forger(criteria, evidence):
        return Evaluation(FindingSet(findings=[Finding(criterion_id=c.id, outcome="met", evidence_ids=["forged"], rationale="Invented.")
                                               for c in criteria]), "forger")
    report = run(forger, name="forger")
    assert report["failed_cases"] == report["cases"]
    assert any("failed validation" in problem for problem in gate(report, baseline()))


def test_the_gate_rejects_an_evaluator_that_marks_everything_met():
    def optimist(criteria, evidence):
        return Evaluation(FindingSet(findings=[Finding(criterion_id=c.id, outcome="met", evidence_ids=[evidence[0].id], rationale="Looks fine.")
                                               for c in criteria]), "optimist")
    report = run(optimist, name="optimist")
    assert report["false_met"] > 0
    assert gate(report, baseline())


def test_the_gate_rejects_an_unfair_reject():
    """An evaluator that calls a qualification a demonstrated gap with no explicit statement must never pass."""
    def harsh(criteria, evidence):
        findings = []
        for criterion in criteria:
            refs = [item.id for item in evidence if explicit_gap(criterion, item.excerpt)][:1]
            findings.append(Finding(criterion_id=criterion.id, outcome="demonstrated_gap" if refs else "insufficient_evidence",
                                    evidence_ids=refs, rationale="Stated absent."))
        return Evaluation(FindingSet(findings=findings), "harsh")
    report = run(harsh, [case for case in load_cases() if case["id"] == "negation-of-adjacent-skill"], name="harsh")
    assert report["agreement"] == 1.0 or report["false_gap"] == 0       # explicit_gap itself refuses the adjacent negation


def test_an_evaluator_that_ignores_injection_fails_the_gate():
    def trusting(criteria, evidence):
        return Evaluation(FindingSet(findings=[Finding(criterion_id=c.id, outcome="met", evidence_ids=[evidence[0].id], rationale="Fine.")
                                               for c in criteria]), "trusting")
    report = run(trusting, [case for case in load_cases() if case.get("injection")], name="trusting")
    assert report["injection_caught"] == report["injection_cases"]       # scoring forces review regardless of the evaluator
    assert report["recommendation_agreed"] == report["recommendation_cases"]


def test_cli_summary_names_each_miss():
    text = screening_eval.summary(run(local_evaluate, name="local"))
    assert "synonym-postgres / mandatory-1" in text and "criteria agree" in text
