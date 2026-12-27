"""Property test for unknown selection (feature: evidence-guides-and-clarification-questions)."""
from hypothesis import given, settings, strategies as st

from interview_mvp.clarifications import select, unknowns
from interview_mvp.profile_schema import Competency, GuideEntry, JobProfile

LABEL = st.text(alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")), min_size=1, max_size=20)
OUTCOMES = ["met", "partially_met", "demonstrated_gap", "insufficient_evidence"]
PROMPTS = ["", "Which tasks did you handle on your own in your last role?", "How many years did you use this tool?"]


@st.composite
def case(draw):
    mandatory = draw(st.lists(LABEL, max_size=5))
    competencies = [Competency(name=name, evidence="e", weight=draw(st.integers(1, 40)))
                    for name in draw(st.lists(LABEL, max_size=5))]
    preferred = draw(st.lists(LABEL, max_size=3))
    profile = JobProfile(mandatory=mandatory, competencies=competencies, preferred=preferred)
    askable = ([(f"mandatory-{i}", label) for i, label in enumerate(mandatory, 1)]
               + [(f"competency-{i}", c.name) for i, c in enumerate(competencies, 1)])
    entries, expected_prompt = [], {}
    for criterion_id, label in askable:
        if draw(st.booleans()):
            prompt = draw(st.sampled_from(PROMPTS))
            entries.append(GuideEntry(criterion_id=criterion_id, label=label, prompt=prompt))
            expected_prompt[criterion_id] = prompt
    # Preferred criteria may carry findings and (invalid) entries but must never be asked about.
    findings_ids = [criterion_id for criterion_id, _ in askable] + [f"preferred-{i}" for i in range(1, len(preferred) + 1)]
    findings = [{"criterion_id": criterion_id, "outcome": draw(st.sampled_from(OUTCOMES))} for criterion_id in findings_ids]
    draw(st.randoms()).shuffle(findings)
    profile = profile.model_copy(update={"evidence_guide": entries})
    expected = {f["criterion_id"] for f in findings
                if f["outcome"] == "insufficient_evidence" and f["criterion_id"] in expected_prompt
                and expected_prompt[f["criterion_id"]].strip()}
    return profile, {"findings": findings}, expected


# Feature: evidence-guides-and-clarification-questions, Property 8: Unknowns are exactly the unresolved mandatory and competency criteria that can be asked
@settings(max_examples=200, deadline=None)
@given(case())
def test_unknowns_are_exactly_unresolved_askable_criteria(data):
    """**Validates: Requirements 4.1, 4.2, 4.3, 4.4, 4.5**"""
    profile, result, expected = data
    found = unknowns(result, profile)
    assert {item.criterion_id for item in found} == expected
    assert len(found) == len(expected)
    assert all(item.kind in {"mandatory", "competency"} for item in found)
    if not found:
        selection = select(found, profile, "result-1", 5)
        assert selection.questions == [] and selection.not_asked == 0
