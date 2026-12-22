"""The single-call screening keeps a usable result when the model over-cites or overclaims, without crediting the claim."""
import json

import pytest

from interview_mvp.screening_model import MAX_CITATIONS, conservative_findings, model_evaluator
from interview_mvp.screening_rules import (
    Criterion, ScreeningEvidence, ScreeningFailure, ScreeningPolicy, scored_result,
)

CRITERIA = [
    Criterion(id="mandatory-1", kind="mandatory", label="SQL"),
    Criterion(id="mandatory-2", kind="mandatory", label="Kubernetes"),
    Criterion(id="competency-1", kind="competency", label="Learning ability", weight=100),
]
EVIDENCE = [ScreeningEvidence(id=f"e{n}", field="skills", location="Page 1", excerpt=text) for n, text in enumerate([
    "SQL, PostgreSQL", "No Kubernetes experience", "Python", "Power BI", "Excel", "Git", "pandas", "statistics",
    "Self-taught Tableau", "Certified in R",
], start=1)]
POLICY = ScreeningPolicy(shortlist_min_score=75, minimum_coverage=80, reject_on_mandatory_gap=True)


def answer(*findings):
    return json.dumps({"findings": [
        {"criterion_id": criterion, "outcome": outcome, "evidence_ids": refs, "rationale": "Model rationale"}
        for criterion, outcome, refs in findings
    ]})


def by_id(findings):
    return {item.criterion_id: item for item in findings.findings}


def test_extra_citations_are_trimmed_instead_of_failing_the_result():
    many = [item.id for item in EVIDENCE[2:]] + ["e3"]               # nine IDs, one repeated
    findings = by_id(conservative_findings(answer(
        ("mandatory-1", "met", ["e1"]), ("mandatory-2", "met", ["e3"]), ("competency-1", "met", many),
    ), CRITERIA, EVIDENCE))
    assert findings["competency-1"].evidence_ids == many[:MAX_CITATIONS]
    assert findings["competency-1"].outcome == "met"


def test_an_uncited_claim_becomes_insufficient_evidence():
    findings = by_id(conservative_findings("```json\n" + answer(
        ("mandatory-1", "demonstrated_gap", []), ("mandatory-2", "met", []), ("competency-1", "partially_met", []),
    ) + "\n```", CRITERIA, EVIDENCE))
    assert {item.outcome for item in findings.values()} == {"insufficient_evidence"}
    assert findings["mandatory-1"].rationale.startswith("No resume excerpt was cited")


def test_a_gap_needs_an_excerpt_that_states_the_absence():
    findings = by_id(conservative_findings(answer(
        ("mandatory-1", "demonstrated_gap", ["e3"]),                  # "Python" says nothing about SQL
        ("mandatory-2", "demonstrated_gap", ["e2"]),                  # "No Kubernetes experience" does
        ("competency-1", "met", ["e9"]),
    ), CRITERIA, EVIDENCE))
    assert findings["mandatory-1"].outcome == "insufficient_evidence"
    assert findings["mandatory-1"].rationale.startswith("No cited excerpt states this is missing")
    assert findings["mandatory-2"].outcome == "demonstrated_gap"


def test_overclaims_go_to_manual_review_not_rejection():
    findings = conservative_findings(answer(
        ("mandatory-1", "demonstrated_gap", []), ("mandatory-2", "demonstrated_gap", []), ("competency-1", "met", ["e9"]),
    ), CRITERIA, EVIDENCE)
    result = scored_result(CRITERIA, EVIDENCE, type("E", (), {"findings": findings, "source": "bedrock"})(), POLICY,
                           approved_policy=True)
    assert result.recommendation == "manual_review"


@pytest.mark.parametrize(("text", "message"), [
    ("not JSON", "malformed"),
    (answer(("mandatory-1", "met", ["forged"]), ("mandatory-2", "met", ["e1"]), ("competency-1", "met", ["e9"])),
     "invalid evidence reference"),
])
def test_malformed_output_and_invented_citations_still_fail(text, message):
    def converse(**_):
        return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": text}]}}}

    with pytest.raises(ScreeningFailure, match=message):
        evaluation = model_evaluator(converse, "fixture-model")(CRITERIA, EVIDENCE)
        scored_result(CRITERIA, EVIDENCE, evaluation, POLICY, approved_policy=True)
