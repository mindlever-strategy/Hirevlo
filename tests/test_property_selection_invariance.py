import sys
from pathlib import Path

from hypothesis import given, settings, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from interview_mvp.clarifications import select, unknowns  # noqa: E402
from interview_mvp.profile_schema import Competency, GuideEntry, JobProfile, guide_criteria  # noqa: E402

WORDS = ["welding", "invoicing", "forklift", "tutoring", "carpentry", "bookkeeping", "plumbing", "catering", "nursing", "stocktaking"]
OUTCOMES = ["met", "partially_met", "demonstrated_gap", "insufficient_evidence"]
phrase = st.lists(st.sampled_from(WORDS), min_size=1, max_size=3, unique=True).map(" ".join)
text = st.text(min_size=1, max_size=20)


@st.composite
def cases(draw):
    labels = draw(st.lists(phrase, min_size=1, max_size=10, unique=True))
    split = draw(st.integers(0, len(labels)))
    weights = [draw(st.integers(1, 5)) for _ in labels[split:]]
    profile = JobProfile(
        mandatory=labels[:split],
        competencies=[Competency(name=name, weight=weight) for name, weight in zip(labels[split:], weights)],
    )
    entries = []
    for criterion_id, label in guide_criteria(profile).items():
        if draw(st.booleans()):
            entries.append(GuideEntry(criterion_id=criterion_id, label=label,
                                      equivalents=draw(st.lists(phrase, max_size=3)),
                                      prompt=draw(st.sampled_from(["", "Which tools did you use?", "How long did you do this?"]))))
    profile = profile.model_copy(update={"evidence_guide": entries})
    findings = [{"criterion_id": criterion_id, "outcome": draw(st.sampled_from(OUTCOMES))}
                for criterion_id in guide_criteria(profile)]
    core_count = draw(st.integers(2, 10))
    return profile, findings, core_count


def personal():
    return st.fixed_dictionaries({"name": text, "gender": text, "age": st.integers(18, 70),
                                  "college": text, "nationality": text})


# Feature: evidence-guides-and-clarification-questions, Property 11: Selection depends only on the unknowns and the guide
# **Validates: Requirements 9.1, 9.2, 9.3**
@settings(max_examples=100, deadline=None)
@given(cases(), st.randoms(use_true_random=False), personal(), personal())
def test_selection_ignores_input_order_and_personal_fields(case, rng, first, second):
    profile, findings, core_count = case
    shuffled = list(findings)
    rng.shuffle(shuffled)
    result_a = {"findings": findings, **first}
    result_b = {"findings": shuffled, **second}

    found_a = unknowns(result_a, profile)
    found_b = unknowns(result_b, profile)
    reordered = list(found_a)
    rng.shuffle(reordered)

    expected = select(found_a, profile, "result-1", core_count)
    assert select(reordered, profile, "result-1", core_count) == expected
    assert select(found_b, profile, "result-1", core_count) == expected
