"""Property 9: selection is ordered, capped and fits the round."""
from hypothesis import given, settings, strategies as st

from interview_mvp.clarifications import MAX_FOLLOW_UPS, MAX_QUESTIONS, Unknown, select
from interview_mvp.profile_schema import Competency, GuideEntry, JobProfile


@st.composite
def selection_case(draw):
    mandatory_count = draw(st.integers(0, 6))
    weights = draw(st.lists(st.integers(1, 10), max_size=6))
    mandatory = [f"Mandatory label {i}" for i in range(1, mandatory_count + 1)]
    competencies = [Competency(name=f"Competency label {i}", evidence="e", weight=w)
                    for i, w in enumerate(weights, 1)]
    ids = ([(f"mandatory-{i}", "mandatory", 0, mandatory[i - 1]) for i in range(1, mandatory_count + 1)]
           + [(f"competency-{i}", "competency", weights[i - 1], competencies[i - 1].name)
              for i in range(1, len(weights) + 1)])
    guide = [GuideEntry(criterion_id=cid, label=label, equivalents=[], prompt=f"What did you do for {cid}?")
             for cid, _, _, label in ids]
    profile = JobProfile(mandatory=mandatory, competencies=competencies, evidence_guide=guide)
    chosen = draw(st.lists(st.sampled_from(ids), unique=True)) if ids else []
    found = [Unknown(criterion_id=cid, kind=kind, weight=weight, label=label) for cid, kind, weight, label in chosen]
    found = draw(st.permutations(found)) if found else []
    core_count = draw(st.integers(2, 10))
    return profile, list(found), ids, core_count


# Feature: evidence-guides-and-clarification-questions, Property 9: Selection is ordered, capped and fits the round
# **Validates: Requirements 4.5, 5.1, 5.2, 5.3, 5.6**
@settings(max_examples=200, deadline=None)
@given(selection_case())
def test_selection_is_ordered_capped_and_fits(case):
    profile, found, ids, core_count = case
    selection = select(found, profile, "result-1", core_count)
    position = {cid: index for index, (cid, *_rest) in enumerate(ids)}
    expected = sorted(found, key=lambda item: (0 if item.kind == "mandatory" else 1, -item.weight,
                                               position[item.criterion_id]))
    room = min(MAX_FOLLOW_UPS, MAX_QUESTIONS - core_count)
    returned = [question.criterion_id for question in selection.questions]

    assert len(returned) <= 3
    assert len(returned) <= 10 - core_count
    assert core_count + len(returned) <= 10
    assert returned == [item.criterion_id for item in expected[:room]]
    assert selection.not_asked == len(found) - len(returned)
