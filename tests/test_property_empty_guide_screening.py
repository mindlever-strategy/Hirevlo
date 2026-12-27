"""Property test for empty-guide equivalence in screening (feature: evidence-guides-and-clarification-questions)."""
from hypothesis import given, settings, strategies as st

from interview_mvp.profile_schema import Competency, GuideEntry, JobProfile, ScreeningPolicy
from interview_mvp.screening_rules import (
    Evaluation, ScreeningEvidence, local_evaluate, scored_result, screening_criteria,
)

VOCAB = ["till", "forklift", "licence", "billing", "nursing", "care", "sales", "audit", "welding", "driving"]
PHRASE = st.lists(st.sampled_from(VOCAB), min_size=1, max_size=3, unique=True).map(" ".join)
EXCERPT = st.one_of(
    PHRASE,
    st.tuples(PHRASE, PHRASE).map(lambda pair: f"Worked on {pair[0]} and {pair[1]}"),
    PHRASE.map(lambda phrase: f"No {phrase}"),
)
POLICY = ScreeningPolicy(shortlist_min_score=75, minimum_coverage=80, reject_on_mandatory_gap=True)


@st.composite
def case(draw):
    mandatory = draw(st.lists(PHRASE, max_size=3))
    preferred = draw(st.lists(PHRASE, max_size=2))
    competencies = [Competency(name=draw(PHRASE), evidence=draw(PHRASE), weight=draw(st.integers(1, 5)))
                    for _ in range(draw(st.integers(0, 3)))]
    profile = JobProfile(mandatory=mandatory, preferred=preferred, competencies=competencies)
    excerpts = draw(st.lists(EXCERPT, max_size=6))
    evidence = [ScreeningEvidence(id=f"e{i}", field="experience", location="p1", excerpt=text)
                for i, text in enumerate(excerpts, 1)]
    return profile, evidence


def empty_guides(profile):
    """Every way a guide can carry nothing: missing, an empty list, or entries with no wordings and no prompt."""
    criteria = screening_criteria(profile)
    blank = [GuideEntry(criterion_id=item.id, label=item.label) for item in criteria if item.kind != "preferred"]
    return [profile, profile.model_copy(update={"evidence_guide": []}),
            profile.model_copy(update={"evidence_guide": blank})]


# Feature: evidence-guides-and-clarification-questions, Property 4: An empty or missing guide changes nothing in screening
@settings(max_examples=150, deadline=None)
@given(case())
def test_empty_or_missing_guide_changes_nothing_in_screening(sample):
    """**Validates: Requirements 2.6**"""
    profile, evidence = sample
    results = []
    for variant in empty_guides(profile):
        criteria = screening_criteria(variant)
        evaluation = local_evaluate(criteria, evidence)
        results.append((criteria, evaluation.findings, scored_result(criteria, evidence, evaluation, POLICY, approved_policy=True)))
    base_criteria, base_findings, base_result = results[0]
    assert all(item.equivalents == [] for item in base_criteria)
    for criteria, findings, scored in results[1:]:
        assert criteria == base_criteria
        assert findings == base_findings
        assert scored == base_result
        assert all(finding.matched is None for finding in scored.findings)
