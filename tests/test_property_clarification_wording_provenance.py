import hashlib
import json
import sys
from pathlib import Path

from hypothesis import given, settings, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from interview_mvp.clarifications import Unknown, select  # noqa: E402
from interview_mvp.profile_schema import Competency, GuideEntry, JobProfile  # noqa: E402

WORDS = ["till", "invoicing", "forklift", "tutoring", "carpentry", "bookkeeping", "plumbing", "catering", "nursing", "stock"]
phrase = st.lists(st.sampled_from(WORDS), min_size=1, max_size=3, unique=True).map(" ".join)
# Prompts are arbitrary text, including odd spacing and unicode, to prove they are copied unchanged.
prompt_text = st.text(min_size=1, max_size=120).map(str.strip).filter(bool).map(lambda text: text[:300])


@st.composite
def scenarios(draw):
    mandatory = draw(st.lists(phrase, min_size=0, max_size=5, unique=True))
    names = draw(st.lists(phrase, min_size=0, max_size=5, unique=True).filter(lambda items: not set(items) & set(mandatory)))
    weights = [draw(st.integers(1, 5)) for _ in names]
    competencies = [Competency(name=name, weight=weight) for name, weight in zip(names, weights)]
    ids = [(f"mandatory-{i}", "mandatory", 0, label) for i, label in enumerate(mandatory, 1)]
    ids += [(f"competency-{i}", "competency", weight, name) for i, (name, weight) in enumerate(zip(names, weights), 1)]
    entries, found = [], []
    for criterion_id, kind, weight, label in ids:
        entries.append(GuideEntry(criterion_id=criterion_id, label=label, prompt=draw(prompt_text),
                                  equivalents=draw(st.lists(phrase, max_size=4))))
        if draw(st.booleans()):
            found.append(Unknown(criterion_id, kind, weight, label))
    profile = JobProfile(mandatory=mandatory, competencies=competencies, evidence_guide=entries)
    return profile, found, draw(st.text(min_size=1, max_size=20)), draw(st.integers(0, 10))


def digest_of(entry):
    text = json.dumps(entry.model_dump(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# Feature: evidence-guides-and-clarification-questions, Property 10: Questions keep the approved wording and carry their provenance
# **Validates: Requirements 5.4, 5.5, 9.4**
@settings(max_examples=150, deadline=None)
@given(scenarios())
def test_questions_keep_approved_wording_and_provenance(scenario):
    profile, found, result_id, core_count = scenario
    entries = {entry.criterion_id: entry for entry in profile.evidence_guide}
    selection = select(found, profile, result_id, core_count)
    asked = {item.criterion_id for item in found}
    for question in selection.questions:
        entry = entries[question.criterion_id]
        assert question.prompt == entry.prompt
        assert question.criterion_id in asked
        assert question.label == entry.label
        assert question.result_id == result_id
        assert question.guide_digest == digest_of(entry)


# Feature: evidence-guides-and-clarification-questions, Property 10: a changed guide entry changes the digest
# **Validates: Requirements 9.4**
@settings(max_examples=100, deadline=None)
@given(scenarios(), prompt_text)
def test_digest_changes_when_the_entry_changes(scenario, new_prompt):
    profile, found, result_id, core_count = scenario
    before = {q.criterion_id: q for q in select(found, profile, result_id, core_count).questions}
    if not before:
        return
    target = next(iter(before))
    edited = [entry.model_copy(update={"prompt": new_prompt}) if entry.criterion_id == target else entry
              for entry in profile.evidence_guide]
    changed = profile.model_copy(update={"evidence_guide": edited})
    after = {q.criterion_id: q for q in select(found, changed, result_id, core_count).questions}
    assert (after[target].guide_digest == before[target].guide_digest) == (new_prompt == before[target].prompt)
    assert after[target].prompt == new_prompt
