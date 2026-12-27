"""Property test: a session is the core questions followed by the approved follow-ups."""
import json
from hypothesis import given, settings, strategies as st
from interview_mvp.assessment import follow_ups, planned_questions, session_questions

text = st.text(min_size=1, max_size=40)


@st.composite
def slots(draw):
    """A core question with up to two variants, plus the plan index the candidate was given."""
    variants = [{"text": draw(text), "rubric": draw(text)} for _ in range(draw(st.integers(0, 2)))]
    question = {"text": draw(text), "rubric": draw(text), "variants": variants}
    return question, draw(st.integers(0, len(variants) + 1))


followups = st.lists(st.fixed_dictionaries({
    "criterion_id": st.sampled_from(["mandatory-1", "mandatory-2", "competency-1", "competency-2"]),
    "label": text, "prompt": text, "rubric": text, "result_id": text, "guide_digest": text}), max_size=3)


# Feature: evidence-guides-and-clarification-questions, Property 13: A session is the core questions followed by the approved follow-ups
@settings(max_examples=200, deadline=None)
@given(core=st.lists(slots(), min_size=2, max_size=10), extra=followups, use_plan=st.booleans(), null_column=st.booleans())
def test_session_is_core_then_followups(core, extra, use_plan, null_column):
    """**Validates: Requirements 7.1, 7.6**"""
    questions = [question for question, _ in core]
    version = {"questions": json.dumps(questions)}
    plan = json.dumps([choice for _, choice in core]) if use_plan else None
    stored = None if (not extra and null_column) else json.dumps(extra)
    session = {"question_plan": plan, "clarifications": stored}

    result = session_questions(version, session)
    expected_core = planned_questions(version["questions"], plan)

    assert len(result) == len(core) + len(extra)
    head, tail = result[:len(core)], result[len(core):]
    assert [(item["text"], item["rubric"]) for item in head] == [(item["text"], item["rubric"]) for item in expected_core]
    assert all(item["kind"] == "core" for item in head)
    assert [item["text"] for item in tail] == [item["prompt"] for item in extra]
    assert [item["criterion_id"] for item in tail] == [item["criterion_id"] for item in extra]
    assert all(item["kind"] == "followup" for item in tail)
    if not extra:
        assert result == [{"text": item["text"], "rubric": item["rubric"], "kind": "core"} for item in expected_core]


def test_session_without_clarifications_column_has_no_followups():
    version = {"questions": json.dumps([{"text": "Q", "rubric": "R"}])}
    session = {"question_plan": None}
    assert follow_ups(session) == []
    assert session_questions(version, session) == [{"text": "Q", "rubric": "R", "kind": "core"}]
