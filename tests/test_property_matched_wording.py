"""Property 5: a matched wording is always a known wording and needs evidence."""
from hypothesis import given, settings, strategies as st
import pytest
from interview_mvp.profile_schema import ScreeningPolicy
from interview_mvp.screening_rules import (
    Criterion, Evaluation, Finding, FindingSet, ScreeningEvidence, ScreeningFailure, scored_result,
)

POLICY = ScreeningPolicy(shortlist_min_score=75, minimum_coverage=80, reject_on_mandatory_gap=True)
EVIDENCE = [ScreeningEvidence(id="e1", field="skills", location="Page 1", excerpt="Worked on the shop floor"),
            ScreeningEvidence(id="e2", field="experience", location="Page 2", excerpt="Handled customer complaints")]
WORDING = st.text(alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ ", min_size=1, max_size=30).filter(lambda text: text.strip())


@st.composite
def scenarios(draw):
    label = draw(WORDING)
    equivalents = draw(st.lists(WORDING, max_size=5))
    known = [label, *equivalents]
    choice = draw(st.sampled_from(["none", "known", "recased", "unknown"]))
    if choice == "none":
        matched = None
    elif choice == "known":
        matched = draw(st.sampled_from(known))
    elif choice == "recased":
        matched = draw(st.sampled_from(known)).swapcase()
    else:
        matched = draw(WORDING)
    outcome = draw(st.sampled_from(["met", "partially_met", "insufficient_evidence"]))
    refs = draw(st.lists(st.sampled_from(["e1", "e2"]), unique=True, max_size=2))
    return label, equivalents, matched, outcome, refs


# Feature: evidence-guides-and-clarification-questions, Property 5: A matched wording is always a known wording and needs evidence
# **Validates: Requirements 3.2, 3.3**
@settings(max_examples=200, deadline=None)
@given(scenarios())
def test_matched_wording_is_known_and_non_empty_findings_cite_evidence(scenario):
    label, equivalents, matched, outcome, refs = scenario
    criterion = Criterion(id="competency-1", kind="competency", label=label, weight=1, equivalents=equivalents)
    finding = Finding(criterion_id=criterion.id, outcome=outcome, evidence_ids=refs, rationale="Stated in the resume.", matched=matched)
    evaluation = Evaluation(FindingSet(findings=[finding]), "test")
    known = {label.casefold(), *(item.casefold() for item in equivalents)}
    accepted = (matched is None or matched.casefold() in known) and (outcome == "insufficient_evidence" or bool(refs))
    if accepted:
        result = scored_result([criterion], EVIDENCE, evaluation, POLICY, approved_policy=True)
        assert result.findings[0].matched == matched
        assert result.findings[0].outcome == outcome
    else:
        with pytest.raises(ScreeningFailure):
            scored_result([criterion], EVIDENCE, evaluation, POLICY, approved_policy=True)
