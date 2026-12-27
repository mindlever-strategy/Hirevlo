"""Property 7: silence is never a gap, however many equivalent wordings a criterion carries."""
from hypothesis import given, settings, strategies as st

from interview_mvp.screening_rules import Criterion, ScreeningEvidence, local_evaluate, tokens

# Invented words: none is a generic word or a negation, so only the property's own rules are in play.
POOL = ["alpha", "bravo", "cobalt", "delta", "ember", "fjord", "garnet", "harbor", "indigo", "juniper",
        "kestrel", "lantern", "meadow", "nimbus", "orchid", "pewter"]
words = st.sampled_from(POOL)
phrase = st.lists(words, min_size=1, max_size=3, unique=True).map(" ".join)


def without_any_phrase(candidate, phrases):
    """Drop words until no phrase has all of its tokens in the excerpt. Nothing else is filtered out."""
    present = list(candidate)
    while True:
        found = next((p for p in phrases if p and p <= set(present)), None)
        if found is None:
            return present
        present = [word for word in present if word != sorted(found)[0]]


@st.composite
def silent_case(draw):
    kind = draw(st.sampled_from(["mandatory", "competency"]))
    label = draw(phrase)
    equivalents = draw(st.lists(phrase, max_size=6))
    expected = draw(st.one_of(st.just(""), phrase)) if kind == "competency" else ""
    criterion = Criterion(id=f"{kind}-1", kind=kind, label=label, expected_evidence=expected,
                          weight=3 if kind == "competency" else 0, equivalents=equivalents)
    phrases = [tokens(label)] + [tokens(item) for item in equivalents]
    excerpts = []
    for text in draw(st.lists(st.lists(words, max_size=12), max_size=5)):
        excerpts.append(" ".join(without_any_phrase(text, phrases)))
    return criterion, excerpts


# Feature: evidence-guides-and-clarification-questions, Property 7: Silence is never a gap
# **Validates: Requirements 3.6**
@settings(max_examples=200, deadline=None)
@given(silent_case())
def test_silence_is_insufficient_evidence_never_a_gap(case):
    criterion, excerpts = case
    evidence = [ScreeningEvidence(id=f"e{index}", field="experience", location=f"Page {index}", excerpt=text)
                for index, text in enumerate(excerpts, 1)]
    (finding,) = local_evaluate([criterion], evidence).findings.findings
    assert finding.outcome == "insufficient_evidence"
    assert finding.outcome != "demonstrated_gap"
    assert finding.matched is None
