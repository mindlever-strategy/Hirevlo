"""What differs between the models this app can use, and a free check of the configured ones.

Callers write one request for every model. `fitted` adapts it just before it leaves the app, so changing a model is a
setting and never a change to an agent. A model that is not listed gets the request exactly as it was written.

    python -m interview_mvp models          # which model each step uses, and what will not work. No AWS call, no cost.
"""

from dataclasses import dataclass
import os
import re

REGION = re.compile(r"^(?:us|us-gov|eu|apac|jp|au|ca|global)\.")
THINKING_TOKENS = 4000          # extra output for models that think before they answer: thinking counts as output
THINKING_TIMEOUT = 90           # seconds. Shorter than the shortest work lease (worker.LEASE_SECONDS, 120)


@dataclass(frozen=True)
class Model:
    company: str
    max_output: int
    temperature: bool = True    # accepts `temperature`
    thinks: bool = False        # thinks without being asked to
    images: bool = False
    pdf: bool = False           # accepts a PDF attachment; otherwise its pages are sent as images
    tools: bool = True


# From the model profiles in langchain-aws 1.10.4, which list PDF support for GPT-6 Luna inconsistently: "no" is the safe
# reading. Nova 2 Lite, DeepSeek V3.2 and Sonnet 4.6 can think, but only when a request asks for it, and none does.
MODELS = {
    "amazon.nova-micro-v1:0": Model("Amazon", 10_000),
    "amazon.nova-lite-v1:0": Model("Amazon", 10_000, images=True, pdf=True),
    "amazon.nova-2-lite-v1:0": Model("Amazon", 65_535, images=True, pdf=True),
    "amazon.ergo-1.0": Model("Amazon", 131_072, temperature=False, thinks=True),
    "anthropic.claude-haiku-5-5": Model("Anthropic", 128_000, temperature=False, thinks=True, images=True, pdf=True),
    "anthropic.claude-sonnet-4-6": Model("Anthropic", 128_000, images=True, pdf=True),
    "openai.gpt-oss-120b-1:0": Model("OpenAI", 128_000, thinks=True),
    "openai.gpt-6-luna": Model("OpenAI", 128_000, temperature=False, thinks=True, images=True),
    "openai.gpt-6.2-sol": Model("OpenAI", 128_000, temperature=False, thinks=True, images=True),
    "xai.grok-4.7": Model("xAI", 524_288, thinks=True, images=True),
    "mistral.mistral-large-3-675b-instruct": Model("Mistral", 8_192, images=True),
    "deepseek.v3.2": Model("DeepSeek", 81_920),
    "qwen.qwen3-32b-v1:0": Model("Alibaba", 16_384, thinks=True),
    "qwen.qwen3-vl-235b-a22b": Model("Alibaba", 262_000, images=True),
}


def known(model_id) -> Model | None:
    """The entry for a model id, an inference profile id (`us.…`) or the ARN of either."""
    return MODELS.get(REGION.sub("", str(model_id).rsplit("/", 1)[-1]))


def output_limit(model_id, wanted: int) -> int:
    """`wanted` tokens of answer, with room to think first where the model does that."""
    model = known(model_id)
    return min(wanted + THINKING_TOKENS, model.max_output) if model and model.thinks else wanted


def read_timeout(model_id, wanted: int) -> int:
    model = known(model_id)
    return max(wanted, THINKING_TIMEOUT) if model and model.thinks else wanted


def fitted(request: dict) -> dict:
    """A Converse request as this model accepts it. The original is left alone: a caller may send it again."""
    model, config = known(request.get("modelId", "")), request.get("inferenceConfig")
    if model is None or not config:
        return request
    config = dict(config)
    if not model.temperature:
        config.pop("temperature", None)
    if "maxTokens" in config:
        config["maxTokens"] = output_limit(request["modelId"], config["maxTokens"])
    return request | {"inferenceConfig": config}


# ---- the check ---------------------------------------------------------------------------------------------------------------

STEPS = (       # (name, setting, what does the work when it is blank)
    ("Job description writer", "INTERVIEW_BEDROCK_MODEL_ID", "none: labelled notes are read by rules"),
    ("Resume reader", "INTERVIEW_RESUME_MODEL_ID", "none: only files with readable text"),
    ("Screening", "INTERVIEW_SCREENING_MODEL_ID", "none: matching by rules"),
    ("Voice answer scoring", "INTERVIEW_ASSESSMENT_MODEL_ID", "none: people score"),
)
TOOL_AGENTS = {"screening", "resume_check", "decision_brief"}


def check(environ=os.environ) -> tuple[list[str], list[str]]:
    """(one line per step, problems). Reads settings only: it cannot see whether AWS terms were accepted."""
    from .agents.mode import AGENTS, NO_MODEL, agent_model, agent_models, agent_switches
    from .model_telemetry import estimated_cost

    rows = []           # (name, model id, setting, needs, note when blank)
    for name, setting, blank in STEPS:
        rows.append((name, environ.get(setting, "").strip(), setting, "images" if setting == "INTERVIEW_RESUME_MODEL_ID" else None, blank))
    switches = agent_switches(environ)
    for agent, label in AGENTS.items():
        if agent in NO_MODEL:
            continue
        model_id, setting = agent_model(agent, environ)
        # The orchestrator's switch does not govern the screening agent run: INTERVIEW_SCREENING_MODE does.
        state = (environ.get("INTERVIEW_SCREENING_MODE") or "single").strip().lower() if agent == "screening" else switches[agent]
        rows.append((f"{label} agent ({state})", model_id, setting, "tools" if agent in TOOL_AGENTS else None, "none: the agent does not run"))

    lines = [f"{name:<34} {model_id or blank}" + (f"   [{setting}]" if model_id else "") for name, model_id, setting, _, blank in rows]
    problems = [f"INTERVIEW_AGENT_MODELS: {problem}" for problem in agent_models(environ)[1]]
    for name, model_id, _, needs, _ in rows:
        model = known(model_id)
        if model_id and model and needs and not getattr(model, needs):
            problems.append(f"{name}: {model_id} cannot {'read images or scanned resumes' if needs == 'images' else 'use tools, which this agent needs'}")
    for model_id in dict.fromkeys(row[1] for row in rows if row[1]):
        if known(model_id) is None:
            problems.append(f"{model_id} is not in models.py, so its requests are not adapted and its abilities are unknown")
        if estimated_cost(model_id, 1, 1, environ) is None:
            problems.append(f"{model_id} has no price in INTERVIEW_MODEL_PRICING_JSON, so its spending limit cannot work")
    first, second = known(environ.get("INTERVIEW_ASSESSMENT_MODEL_ID", "").strip()), known(agent_model("answer_review", environ)[0])
    if first and second and first.company == second.company:
        problems.append(f"Voice answer scoring and its second opinion both use {first.company} models, so they may share a mistake")
    return lines, problems
