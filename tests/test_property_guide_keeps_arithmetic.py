import sys
from pathlib import Path

from hypothesis import given, settings, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from interview_mvp.profile_schema import ScreeningPolicy  # noqa: E402
from interview_mvp.screening_rules import (  # noqa: E402
    Criterion, Evaluation, Finding, FindingSet, ScreeningEvidence, scored_result,
)

WORDS = ["welding", "invoicing", "forklift", "tutoring", "carpentry", "bookkeeping", "plumbing", "catering", "nursing", "stocktaking"]
OUTCOMES = ["met", "partially_met", "demonstrated_gap", "insufficient_evidence"]
phrase = st.lists(st.sampled_from(WORDS), min_size=1, max_size=3, unique=True).map(" ".join)


@st.composite
def cases(draw):
    labels = draw(st.lists(phrase, min_size=1, max_size=6, unique=True))
    criteria, evidence, findings = [], [], []
    for index, label in enumerate(labels, 1):
        kind = draw(st.sampled_from(["mandatory", "preferred", "competency"]))
        criteria.append(Criterion(id=f"c{index}", kind=kind, label=label,
                                  weight=draw(st.integers(1, 5)) if kind == "competency" else 0))
        outcome = draw(st.sampled_from(OUTCOMES))
        refs = []
        if outcome != "insufficient_evidence":
            excerpt = f"No {label}" if outcome == "demonstrated_gap" else f"Worked on {label}"
            evidence.append(ScreeningEvidence(id=f"e{index}", field="experience", location="Page 1", excerpt=excerpt))
            refs = [f"e{index}"]
        findings.append(Finding(criterion_id=f"c{index}", outcome=outcome, evidence_ids=refs, rationale="Reason."))
    equivalents = [draw(st.lists(phrase, max_size=5)) for _ in criteria]
    policy = ScreeningPolicy(shortlist_min_score=draw(st.integers(1, 100)), minimum_coverage=draw(st.integers(1, 100)),
                             reject_on_mandatory_gap=draw(st.booleans()))
    return criteria, evidence, findings, equivalents, policy


def outcome_of(result):
    return (result.recommendation, result.score, result.coverage, result.reasons, result.review, result.open_points,
            [(item.criterion_id, item.outcome) for item in result.findings])


# Feature: evidence-guides-and-clarification-questions, Property 6: The guide does not change the arithmetic
# **Validates: Requirements 3.4**
@settings(max_examples=100, deadline=None)
@given(cases())
def test_equivalents_do_not_change_score_coverage_or_recommendation(case):
    criteria, evidence, findings, equivalents, policy = case
    evaluation = Evaluation(findings=FindingSet(findings=findings), source="test")
    plain = scored_result([item.model_copy() for item in criteria], evidence, evaluation, policy, approved_policy=True)
    guided = [item.model_copy(update={"equivalents": words}) for item, words in zip(criteria, equivalents)]
    with_guide = scored_result(guided, evidence, evaluation, policy, approved_policy=True)
    assert outcome_of(with_guide) == outcome_of(plain)
