"""The shared Bedrock helpers: one place for how a model response is read and validated."""

import pytest
from pydantic import BaseModel, ConfigDict

from interview_mvp import model_client
from interview_mvp.model_client import ModelOutputError, bedrock_converse, parse_json, parse_response, response_text, structured_converse


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    score: int
    note: str


def reply(text, stop="end_turn"):
    return {"stopReason": stop, "output": {"message": {"content": [{"text": text}]}}, "usage": {"inputTokens": 3, "outputTokens": 4}}


def test_plain_and_fenced_json_are_both_accepted():
    body = '{"score": 7, "note": "ok"}'
    assert parse_json(body, Answer).score == 7
    assert parse_json("```json\n" + body + "\n```", Answer).note == "ok"
    assert parse_json("```\n" + body + "\n```", Answer).score == 7


def test_text_around_the_fence_is_not_silently_trimmed():
    with pytest.raises(ValueError):
        parse_json('Here you go: {"score": 7, "note": "ok"}', Answer)


@pytest.mark.parametrize("stop", ["max_tokens", "content_filtered", "tool_use", "guardrail_intervened"])
def test_an_incomplete_response_is_never_parsed(stop):
    with pytest.raises(ModelOutputError):
        parse_response(reply('{"score": 7, "note": "ok"}', stop), Answer)


@pytest.mark.parametrize("broken", [{}, {"stopReason": "end_turn"}, {"stopReason": "end_turn", "output": {}},
                                    {"stopReason": "end_turn", "output": {"message": {"content": None}}}, None])
def test_a_malformed_response_raises_one_error_type(broken):
    with pytest.raises(ModelOutputError):
        response_text(broken)


def test_schema_violations_are_value_errors_so_callers_can_catch_them_together():
    for bad in ('{"score": "7", "note": "ok"}', '{"score": 7}', '{"score": 7, "note": "ok", "extra": 1}', "not json"):
        with pytest.raises(ValueError):
            parse_response(reply(bad), Answer)


def test_citation_blocks_are_read_as_text():
    response = {"stopReason": "end_turn", "output": {"message": {"content": [
        {"text": '{"score": 1, '}, {"citationsContent": {"content": [{"text": '"note": "cited"}'}]}},
    ]}}}
    assert parse_response(response, Answer).note == "cited"


def test_structured_converse_passes_the_request_through_and_returns_a_validated_object():
    seen = {}

    def converse(**request):
        seen.update(request)
        return reply('{"score": 9, "note": "fine"}')

    result = structured_converse(converse, Answer, modelId="fixture", inferenceConfig={"temperature": 0})
    assert result == Answer(score=9, note="fine")
    assert seen["modelId"] == "fixture" and seen["inferenceConfig"] == {"temperature": 0}


def test_call_failures_are_not_disguised_as_output_errors():
    def converse(**_):
        raise TimeoutError("provider timed out")

    with pytest.raises(TimeoutError):
        structured_converse(converse, Answer, modelId="fixture")


def test_calls_still_flow_through_model_telemetry(monkeypatch):
    calls = []
    monkeypatch.setattr(model_client, "observed_converse", lambda converse, **request: calls.append(request) or converse(**request))
    structured_converse(lambda **_: reply('{"score": 1, "note": "x"}'), Answer, modelId="fixture")
    assert calls and calls[0]["modelId"] == "fixture"


def test_building_the_client_does_not_import_aws_until_a_call_is_made():
    import sys
    sys.modules.pop("boto3", None)
    bedrock_converse(read_timeout=25)
    assert "boto3" not in sys.modules


def test_job_profile_generation_uses_the_shared_helper(monkeypatch):
    import json
    from interview_mvp import profile_generator

    draft = {"role_summary": "Builds APIs", "responsibilities": ["Ship"], "mandatory": ["Python"], "preferred": [],
             "competencies": [{"name": "Python", "evidence": "", "weight": 100}], "experience": "", "availability": "",
             "clarifications": [{"field": "role_summary", "question": "Which team?", "answer": "model invented this"}]}
    seen = {}

    def fake_converse(**request):
        seen.update(request)
        return reply("```json\n" + json.dumps(draft) + "\n```")

    monkeypatch.setattr(profile_generator, "bedrock_converse", lambda read_timeout=65: fake_converse)
    suggestion = profile_generator.bedrock_suggestion("We need a backend engineer", "fixture-model")
    assert suggestion.source == "bedrock" and suggestion.profile.role_summary == "Builds APIs"
    assert suggestion.profile.clarifications[0].answer == ""          # a model never answers its own questions
    assert seen["modelId"] == "fixture-model" and seen["inferenceConfig"]["temperature"] == 0


def test_job_profile_generation_rejects_a_truncated_answer(monkeypatch):
    from interview_mvp import profile_generator

    monkeypatch.setattr(profile_generator, "bedrock_converse", lambda read_timeout=65: (lambda **_: reply("{", "max_tokens")))
    with pytest.raises(ValueError):
        profile_generator.bedrock_suggestion("anything", "fixture-model")
