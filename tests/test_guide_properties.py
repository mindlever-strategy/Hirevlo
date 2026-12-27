"""Property tests for the evidence guide (feature: evidence-guides-and-clarification-questions)."""
from hypothesis import given, settings, strategies as st

from interview_mvp.profile_schema import Competency, GuideEntry, JobProfile, guide_issues

LABEL = st.text(alphabet=st.characters(whitelist_categories=("Ll", "Lu", "Nd")), min_size=1, max_size=20)
GOOD_PROMPTS = [
    "",
    "Which tasks did you handle on your own in your last role?",
    "How many years did you work with this equipment?",
]
BAD_PROMPTS = [
    "Tell me about your work.",
    "What did you do? How long?",
    "Why did you leave? Was it the pay?",
    "What did you do " + "x" * 300 + "?",
    "What is your age?",
]
WORDINGS = st.lists(LABEL, max_size=4)


@st.composite
def profile_and_guide(draw):
    mandatory = draw(st.lists(LABEL, max_size=4))
    names = draw(st.lists(LABEL, max_size=4))
    competencies = [Competency(name=name, evidence="e", weight=1) for name in names]
    profile = JobProfile(mandatory=mandatory, competencies=competencies)
    ids = [f"mandatory-{i}" for i in range(1, len(mandatory) + 1)] + [f"competency-{i}" for i in range(1, len(names) + 1)]
    labels = mandatory + names
    entries = []
    for _ in range(draw(st.integers(0, 6))):
        if ids and draw(st.booleans()):
            index = draw(st.integers(0, len(ids) - 1))
            criterion_id, label = ids[index], labels[index]
        else:
            criterion_id, label = draw(st.sampled_from(["mandatory-99", "preferred-1", "competency-0", "x"])), draw(LABEL)
        if ids and draw(st.booleans()):
            label = draw(LABEL) + "!"  # a label that may not match its criterion
        prompt = draw(st.sampled_from(GOOD_PROMPTS + BAD_PROMPTS))
        entries.append(GuideEntry(criterion_id=criterion_id, label=label, equivalents=draw(WORDINGS), prompt=prompt))
    return profile.model_copy(update={"evidence_guide": entries}), dict(zip(ids, labels))


def well_formed(entries, criteria):
    seen = set()
    for entry in entries:
        if entry.criterion_id not in criteria or entry.label != criteria[entry.criterion_id] or entry.criterion_id in seen:
            return False
        seen.add(entry.criterion_id)
        if entry.prompt and entry.prompt not in GOOD_PROMPTS:
            return False
    return True


# Feature: evidence-guides-and-clarification-questions, Property 1: Guide validation accepts exactly well-formed entries
@settings(max_examples=200, deadline=None)
@given(profile_and_guide())
def test_guide_issues_empty_iff_every_entry_is_well_formed(case):
    """**Validates: Requirements 1.1, 1.4**"""
    profile, criteria = case
    assert (guide_issues(profile) == []) == well_formed(profile.evidence_guide, criteria)


def test_guide_issues_accepts_missing_and_empty_guides():
    """**Validates: Requirements 1.1**"""
    profile = JobProfile(mandatory=["Forklift licence"])
    assert guide_issues(profile) == []
    empty = profile.model_copy(update={"evidence_guide": [GuideEntry(criterion_id="mandatory-1", label="Forklift licence")]})
    assert guide_issues(empty) == []
