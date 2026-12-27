import sys
from pathlib import Path

from hypothesis import given, settings, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from interview_mvp.assessment_ai import FollowUpEvaluation, checked_follow_up  # noqa: E402

OUTCOMES = ["shown", "partly_shown", "not_shown", "unclear"]
words = st.text(alphabet="abcdefghij KLMNO.,'", min_size=1, max_size=12)
transcripts = st.lists(words, min_size=0, max_size=12).map(" ".join)
rationales = st.text(min_size=1, max_size=40).map(str.strip).filter(bool)


def norm(text):
    return " ".join(text.casefold().split())


@st.composite
def cases(draw):
    transcript = draw(transcripts)
    kind = draw(st.sampled_from(["inside", "outside", "none", "blank"]))
    if kind == "inside" and transcript.strip():
        parts = transcript.split()
        start = draw(st.integers(0, len(parts) - 1))
        end = draw(st.integers(start + 1, len(parts)))
        quote = " ".join(parts[start:end])
        if draw(st.booleans()):
            quote = quote.upper()
    elif kind == "outside":
        quote = draw(st.text(min_size=1, max_size=40))
    elif kind == "blank":
        quote = "   "
    else:
        quote = None
    result = FollowUpEvaluation(outcome=draw(st.sampled_from(OUTCOMES)), quote=quote, rationale=draw(rationales))
    return transcript, result


# Feature: evidence-guides-and-clarification-questions, Property 15: A follow-up quote is always taken from the transcript
# **Validates: Requirements 8.3**
@settings(max_examples=200, deadline=None)
@given(cases())
def test_follow_up_quote_is_always_taken_from_the_transcript(case):
    transcript, result = case
    outcome, quote, rationale = checked_follow_up(result, transcript)
    if quote is not None:
        assert quote.strip()
        assert norm(quote) in norm(transcript)
        assert (outcome, rationale) == (result.outcome, result.rationale)
    else:
        assert outcome == "unclear"
        assert rationale
        given_quote = (result.quote or "").strip()
        # A quote that was supplied but is not in the transcript must never survive.
        assert not (given_quote and norm(given_quote) in norm(transcript))


def test_quote_missing_from_transcript_becomes_unclear():
    result = FollowUpEvaluation(outcome="shown", quote="ran the till", rationale="Stated.")
    outcome, quote, _ = checked_follow_up(result, "I stacked shelves.")
    assert (outcome, quote) == ("unclear", None)


def test_quote_in_transcript_is_kept():
    result = FollowUpEvaluation(outcome="shown", quote="Ran the  till", rationale="Stated.")
    assert checked_follow_up(result, "I ran the till for two years.") == ("shown", "Ran the  till", "Stated.")
