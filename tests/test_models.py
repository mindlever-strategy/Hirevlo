"""Model differences: requests are adapted in one place, each agent can have its own model, and bad choices are reported."""

from io import BytesIO
import json
import logging
import socket
import sys

from PIL import Image
import pytest

from interview_mvp import __main__ as cli
from interview_mvp import model_client
from interview_mvp.agents import mode
from interview_mvp.agents.mode import agent_model, agent_model_id, agent_models, screening_plan
from interview_mvp.agents.openings import OpeningAgentWorker
from interview_mvp.agents.runtime import bedrock_chat_model
from interview_mvp.models import MODELS, THINKING_TOKENS, check, fitted, known, read_timeout
from interview_mvp.resume_documents import ResumeParseError, extract_sources
from interview_mvp.resume_model import resume_reader
from interview_mvp.worker import LEASE_SECONDS
from test_m1 import environment  # noqa: F401

NOVA, LUNA, HAIKU = "us.amazon.nova-2-lite-v1:0", "us.openai.gpt-6-luna", "us.anthropic.claude-haiku-5-5"


def request(model_id, tokens=900):
    return {"modelId": model_id, "messages": [{"role": "user", "content": [{"text": "x"}]}],
            "inferenceConfig": {"temperature": 0, "maxTokens": tokens}}


# ---- requests --------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("model_id", ["us.amazon.nova-micro-v1:0", "us.amazon.nova-lite-v1:0", NOVA, "new.model-v1", "fixture"])
def test_the_models_in_use_and_unlisted_ones_get_the_request_unchanged(model_id):
    assert fitted(request(model_id)) == request(model_id)
    assert read_timeout(model_id, 25) == 25


@pytest.mark.parametrize("model_id", [LUNA, HAIKU, "us.openai.gpt-6.2-sol", "us.amazon.ergo-1.0"])
def test_temperature_is_left_out_where_it_is_refused_and_thinking_gets_room(model_id):
    original = request(model_id)
    assert fitted(original)["inferenceConfig"] == {"maxTokens": 900 + THINKING_TOKENS}
    assert original == request(model_id)                        # a caller may send the same request again


def test_the_extra_room_never_passes_the_models_limit_and_a_slow_call_stays_inside_the_lease():
    assert fitted(request("qwen.qwen3-32b-v1:0", 15_000))["inferenceConfig"] == {"temperature": 0, "maxTokens": 16_384}
    for model_id in MODELS:
        assert 65 <= read_timeout(model_id, 65) < LEASE_SECONDS


def test_profiles_and_arns_are_the_same_model():
    assert known(LUNA) is known("global.openai.gpt-6-luna") is known("openai.gpt-6-luna")
    assert known("arn:aws:bedrock:us-east-1:111122223333:inference-profile/" + NOVA) is known(NOVA)
    assert known("") is None


def test_the_bedrock_client_sends_the_fitted_request(monkeypatch):
    import boto3
    seen = {}

    class Client:
        def converse(self, **sent):
            seen.update(sent)

    monkeypatch.setattr(boto3, "client", lambda name, config: seen.update(timeout=config.read_timeout) or Client())
    model_client.bedrock_converse(read_timeout=25)(**request(LUNA))
    assert "temperature" not in seen["inferenceConfig"] and seen["timeout"] == 90
    model_client.bedrock_converse(read_timeout=25)(**request(NOVA))
    assert seen["inferenceConfig"] == {"temperature": 0, "maxTokens": 900} and seen["timeout"] == 25


def test_the_tool_agents_model_is_adapted_too(monkeypatch):
    for name, value in (("AWS_REGION", "us-east-1"), ("AWS_ACCESS_KEY_ID", "test-only"), ("AWS_SECRET_ACCESS_KEY", "test-only")):
        monkeypatch.setenv(name, value)
    luna, nova = bedrock_chat_model(LUNA), bedrock_chat_model(NOVA)
    assert (luna.temperature, luna.max_tokens) == (None, 4096 + THINKING_TOKENS)
    assert (nova.temperature, nova.max_tokens) == (0, 4096)


# ---- a model per agent -----------------------------------------------------------------------------------------------------

def test_each_agent_uses_its_own_model_then_the_shared_one_then_the_screening_one():
    settings = {"INTERVIEW_AGENT_MODELS": " Job_Setup = a-v1:0 , communication=b", "INTERVIEW_AGENT_MODEL_ID": "shared",
                "INTERVIEW_SCREENING_MODEL_ID": "screen"}
    assert agent_model("job_setup", settings) == ("a-v1:0", "INTERVIEW_AGENT_MODELS")
    assert agent_model_id("communication", settings) == "b" and agent_model_id("decision_brief", settings) == "shared"
    assert agent_model_id("decision_brief", settings | {"INTERVIEW_AGENT_MODEL_ID": " "}) == "screen"
    assert agent_model_id("job_setup", {}) == ""
    # The screening agent can run on a model of its own, without a shared one.
    assert screening_plan({"INTERVIEW_SCREENING_MODE": "agent", "INTERVIEW_AGENT_MODELS": "screening=c"}).kind == "agent_run"
    assert screening_plan({"INTERVIEW_SCREENING_MODE": "agent", "INTERVIEW_AGENT_MODELS": "job_setup=c"}).kind == "screen_candidate"


def test_a_mistake_is_logged_once_and_that_agent_keeps_the_shared_model(caplog):
    mode._warn_once.cache_clear()
    settings = {"INTERVIEW_AGENT_MODELS": "scheduling=a,nobody=b,job_setup=,resume_check=c", "INTERVIEW_AGENT_MODEL_ID": "shared"}
    models, ignored = agent_models(settings)
    assert models == {"resume_check": "c"} and len(ignored) == 3
    with caplog.at_level(logging.WARNING):
        assert agent_model_id("job_setup", settings) == agent_model_id("job_setup", settings) == "shared"
    assert len(caplog.records) == 3


def test_two_agents_in_one_opening_call_their_own_models_and_usage_says_which(environment, monkeypatch):  # noqa: F811
    from interview_mvp.agents import openings
    from interview_mvp.model_telemetry import observed_converse
    from test_m2 import opening_fixture

    with environment.client("recruiter") as recruiter:
        opening, _ = opening_fixture(environment, recruiter)

    def runner(database, run, converse, model_id):
        observed_converse(converse, modelId=model_id)
        return []

    monkeypatch.setattr(openings, "RUNNERS", dict.fromkeys(("job_setup", "assessment_design"), runner))
    with environment.db.connect(write=True) as connection:
        for agent in ("job_setup", "assessment_design"):
            openings.queue_opening_run(connection, opening["id"], agent, "test:" + agent, {})
    worker = OpeningAgentWorker(environment.db, converse=lambda **_: {}, environ={
        "INTERVIEW_AGENTS": "all=propose", "INTERVIEW_AGENT_MODELS": "job_setup=model-a", "INTERVIEW_AGENT_MODEL_ID": "model-b"})
    while worker.run_once():
        pass
    with environment.db.connect() as connection:
        used = {row["stage"]: row["model_id"] for row in connection.execute("SELECT stage, model_id FROM model_calls").fetchall()}
    assert used == {"job_setup": "model-a", "assessment_design": "model-b"}


def test_replies_use_the_communication_agents_model(environment, monkeypatch):  # noqa: F811
    from types import SimpleNamespace
    from interview_mvp.agents import replies, tasks

    seen = []
    monkeypatch.setattr(replies, "run_reply", lambda database, work, converse, model_id: seen.append(model_id) or [])
    work = SimpleNamespace(payload={"agent": "reply", "switch": "communication"}, opening_id=None, operation_id="o", task_id="t",
                           lease_token="l", application_id=None)
    tasks.run_agent_work(environment.db, work, converse=lambda **_: {}, environ={
        "INTERVIEW_AGENTS": "communication=shadow", "INTERVIEW_AGENT_MODELS": "communication=model-c", "INTERVIEW_AGENT_MODEL_ID": "shared"})
    assert seen == ["model-c"]


# ---- the check -------------------------------------------------------------------------------------------------------------

def priced(*model_ids):
    return json.dumps(dict.fromkeys(model_ids, {"input_per_million_usd": 1, "output_per_million_usd": 1}))


GOOD = {"INTERVIEW_BEDROCK_MODEL_ID": NOVA, "INTERVIEW_RESUME_MODEL_ID": LUNA, "INTERVIEW_SCREENING_MODEL_ID": NOVA,
        "INTERVIEW_ASSESSMENT_MODEL_ID": NOVA, "INTERVIEW_AGENT_MODEL_ID": LUNA, "INTERVIEW_MODEL_PRICING_JSON": priced(NOVA, LUNA)}


def test_the_check_shows_every_step_and_finds_nothing_wrong_with_good_settings():
    lines, problems = check(GOOD)
    assert problems == [] and len(lines) == 4 + 7               # scheduling uses no model
    assert check({})[1] == []                                   # no models at all is a valid setup: the rules do the work


@pytest.mark.parametrize("change, expected", [
    ({"INTERVIEW_RESUME_MODEL_ID": "us.amazon.nova-micro-v1:0", "INTERVIEW_MODEL_PRICING_JSON": priced(NOVA, LUNA, "us.amazon.nova-micro-v1:0")}, "cannot read images"),
    ({"INTERVIEW_MODEL_PRICING_JSON": priced(NOVA)}, LUNA + " has no price"),
    ({"INTERVIEW_AGENT_MODELS": "answer_review=" + NOVA}, "both use Amazon"),
    ({"INTERVIEW_AGENT_MODELS": "job_setup=new.model", "INTERVIEW_MODEL_PRICING_JSON": priced(NOVA, LUNA, "new.model")}, "new.model is not in models.py"),
    ({"INTERVIEW_AGENT_MODELS": "scheduling=" + NOVA}, "uses no model"),
])
def test_the_check_reports_each_problem(change, expected):
    problems = check(GOOD | change)[1]
    assert len(problems) == 1 and expected in problems[0]


def test_the_check_reports_an_agent_that_needs_tools(monkeypatch):
    from dataclasses import replace
    monkeypatch.setitem(MODELS, "openai.gpt-6-luna", replace(known(LUNA), tools=False))
    assert [problem.split(" agent")[0] for problem in check(GOOD)[1]] == ["Resume check", "Screening", "Decision brief"]


@pytest.mark.parametrize("settings, code", [(GOOD, 0), (GOOD | {"INTERVIEW_AGENT_MODELS": "nobody=x"}, 1)])
def test_the_command_needs_no_network_and_no_database(settings, code, monkeypatch, tmp_path, capsys):
    for name in ("INTERVIEW_AGENTS", "INTERVIEW_AGENT_MODELS", *GOOD):
        monkeypatch.delenv(name, raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)

    def refuse(*_, **__):
        raise AssertionError("no network")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(sys, "argv", ["interview_mvp", "--db", str(tmp_path / "none.db"), "models"])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == code and not list(tmp_path.iterdir())
    assert "Not checked" in capsys.readouterr().out


# ---- scanned resumes -------------------------------------------------------------------------------------------------------

def scan(*shades, size=(850, 1100)):
    output, pages = BytesIO(), [Image.new("RGB", size, (shade,) * 3) for shade in shades]
    pages[0].save(output, "PDF", save_all=True, append_images=pages[1:], resolution=100)
    return output.getvalue()


def read(model_id, data, pages):
    sent = []

    def converse(**call):
        sent.extend(call["messages"][0]["content"][1:])
        text = json.dumps({"pages": [{"page": number, "text": f"Skills: Python {number}"} for number in range(1, pages + 1)]})
        return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": text}]}}}

    return extract_sources("scan.pdf", data, resume_reader(converse, model_id)), sent


def test_a_model_that_reads_images_but_not_pdfs_gets_the_pages_in_order():
    sources, sent = read("qwen.qwen3-vl-235b-a22b", scan(20, 230), 2)
    assert [source.location for source in sources] == ["Page 1", "Page 2"]
    pictures = [Image.open(BytesIO(block["image"]["source"]["bytes"])) for block in sent]
    assert [block["image"]["format"] for block in sent] == ["jpeg", "jpeg"]
    assert pictures[0].getpixel((50, 50))[0] < 60 and pictures[1].getpixel((50, 50))[0] > 200
    assert max(pictures[0].size) <= 2000


@pytest.mark.parametrize("model_id, citations", [(NOVA, False), (HAIKU, True), ("fixture", True)])
def test_other_models_still_get_the_pdf_itself(model_id, citations):
    data = scan(20, 230)
    [block] = read(model_id, data, 2)[1]
    assert block["document"]["source"]["bytes"] == data and ("citations" in block["document"]) is citations


def test_limits_have_a_message_for_the_recruiter():
    with pytest.raises(ResumeParseError, match="up to 20 pages"):
        read(LUNA, scan(*[20] * 21, size=(85, 110)), 21)
    with pytest.raises(ResumeParseError, match="cannot read documents"):
        read("us.amazon.nova-micro-v1:0", scan(20), 1)
