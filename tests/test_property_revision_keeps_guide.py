import json
import sys
from pathlib import Path

from hypothesis import given, settings, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from interview_mvp.profile_schema import GuideEntry, JobProfile, profile_from_record  # noqa: E402

text = st.text(alphabet=st.characters(whitelist_categories=("L", "N"), max_codepoint=0x24F), min_size=1, max_size=40)
entries = st.builds(
    GuideEntry,
    criterion_id=st.sampled_from(["mandatory-1", "mandatory-2", "competency-1", "competency-2"]),
    label=text,
    equivalents=st.lists(text, max_size=6),
    prompt=st.one_of(st.just(""), text.map(lambda value: f"{value}?")),
)
profiles = st.builds(
    JobProfile,
    role_summary=text,
    mandatory=st.lists(text, max_size=4),
    preferred=st.lists(text, max_size=3),
    evidence_guide=st.lists(entries, max_size=8),
)


# Feature: evidence-guides-and-clarification-questions, Property 3: Revision keeps the guide
# **Validates: Requirements 2.4**
@settings(max_examples=100, deadline=None)
@given(profiles)
def test_revision_copy_keeps_guide(profile):
    # A revision is a new criteria version whose content is the stored profile JSON of the approved one.
    stored = json.dumps(profile.model_dump())
    copied, replaced = profile_from_record(stored)
    assert not replaced
    assert copied.evidence_guide == profile.evidence_guide
    assert copied == profile
    # The draft-edit path preserves the guide when other fields are copied over.
    draft = copied.model_copy(update={"role_summary": "changed"})
    assert draft.evidence_guide == profile.evidence_guide
