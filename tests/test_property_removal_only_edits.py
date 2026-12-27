import sys
from pathlib import Path

import pytest
from hypothesis import given, settings, strategies as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))

from interview_mvp.agents.actions import _clarifications_edit  # noqa: E402
from interview_mvp.database import WorkflowError  # noqa: E402

ids = st.lists(st.sampled_from([f"{kind}-{n}" for kind in ("mandatory", "competency") for n in range(1, 7)]),
               min_size=1, max_size=3, unique=True)
text = st.text(min_size=1, max_size=40)


@st.composite
def proposals(draw):
    chosen = draw(ids)
    questions = [{"criterion_id": cid, "label": draw(text), "prompt": draw(text) + "?", "rubric": draw(text)} for cid in chosen]
    return {"decision_id": "d1", "result_id": "r1", "not_asked": 0, "questions": questions}


json_values = st.recursive(st.none() | st.booleans() | st.integers() | st.text(max_size=10),
                           lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=5), inner, max_size=3),
                           max_leaves=5)
outside = st.sampled_from(["other-1", "preferred-1", "x"])


def snapshot(payload):
    return [dict(item) for item in payload["questions"]], {key: value for key, value in payload.items() if key != "questions"}


# Feature: evidence-guides-and-clarification-questions, Property 12: A recruiter can only remove questions
# **Validates: Requirements 6.2, 6.6**
@settings(max_examples=150, deadline=None)
@given(proposals(), st.data())
def test_valid_removal_keeps_order_and_wording(payload, data):
    present = [item["criterion_id"] for item in payload["questions"]]
    remove = data.draw(st.lists(st.sampled_from(present), max_size=len(present), unique=True))
    before = snapshot(payload)
    if len(remove) == len(present):
        with pytest.raises(WorkflowError):
            _clarifications_edit(payload, {"remove": remove})
    else:
        result = _clarifications_edit(payload, {"remove": remove})
        assert result["questions"] == [item for item in payload["questions"] if item["criterion_id"] not in remove]
        assert {key: value for key, value in result.items() if key != "questions"} == before[1]
    assert snapshot(payload) == before


# Feature: evidence-guides-and-clarification-questions, Property 12: A recruiter can only remove questions
# **Validates: Requirements 6.2, 6.6**
@settings(max_examples=150, deadline=None)
@given(proposals(), st.dictionaries(st.text(max_size=8), json_values, max_size=4), st.data())
def test_other_payloads_are_refused_and_leave_set_unchanged(payload, changes, data):
    present = [item["criterion_id"] for item in payload["questions"]]
    if data.draw(st.booleans()):
        changes = changes | {"remove": data.draw(st.lists(st.sampled_from(present), max_size=1))}
    before = snapshot(payload)
    if set(changes) == {"remove"}:
        return  # the accepted shape is covered by the first property
    with pytest.raises(WorkflowError):
        _clarifications_edit(payload, changes)
    assert snapshot(payload) == before


# Feature: evidence-guides-and-clarification-questions, Property 12: A recruiter can only remove questions
# **Validates: Requirements 6.2, 6.6**
@settings(max_examples=100, deadline=None)
@given(proposals(), outside)
def test_removing_unknown_id_is_refused(payload, stranger):
    before = snapshot(payload)
    with pytest.raises(WorkflowError):
        _clarifications_edit(payload, {"remove": [stranger]})
    assert snapshot(payload) == before
