"""Which path a new screening task takes: `INTERVIEW_SCREENING_MODE=single|shadow|agent` (default `single`).

- single: the existing `screen_candidate` task and evaluator. Nothing else changes.
- shadow: the same, plus an `agent_run` task beside it. The agent's result is stored for comparison and is never
  shown as the recommendation.
- agent: the screening is an `agent_run` task and its result is the recommendation (recruiters still decide).

This module imports neither LangGraph nor LangChain: the workflow reads it on every start.
"""

from dataclasses import dataclass
from functools import lru_cache
import logging
import os

MODES = ("single", "shadow", "agent")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScreeningPlan:
    kind: str       # the task kind whose result is the recommendation
    shadow: bool    # also queue a non-binding agent run


SINGLE = ScreeningPlan("screen_candidate", False)
PLANS = {"single": SINGLE, "shadow": ScreeningPlan("screen_candidate", True), "agent": ScreeningPlan("agent_run", False)}


@lru_cache(maxsize=64)
def _warn_once(problem):
    logger.warning("INTERVIEW_AGENT_MODELS: %s", problem)      # the orchestrator reads the setting every few seconds


def agent_models(environ=os.environ) -> tuple[dict[str, str], list[str]]:
    """INTERVIEW_AGENT_MODELS="job_setup=MODEL_ID,answer_review=MODEL_ID": ({agent: model id}, entries that were ignored)."""
    models, ignored = {}, []
    for part in (environ.get("INTERVIEW_AGENT_MODELS") or "").split(","):
        if not part.strip():
            continue
        name, _, model_id = (item.strip() for item in part.partition("="))
        name = name.lower()
        if name in NO_MODEL:
            ignored.append(f"ignored {part.strip()!r}: this agent uses no model")
        elif name not in AGENTS or not model_id:
            ignored.append(f"ignored {part.strip()!r}; use agent=MODEL_ID with one of: " + ", ".join(item for item in AGENTS if item not in NO_MODEL))
        else:
            models[name] = model_id
    return models, ignored


def agent_model(agent, environ=os.environ) -> tuple[str, str]:
    """(model id, the setting it came from). An agent without its own model uses the shared one, then the screening model."""
    models, ignored = agent_models(environ)
    for problem in ignored:
        _warn_once(problem)
    if agent in models:
        return models[agent], "INTERVIEW_AGENT_MODELS"
    for setting in ("INTERVIEW_AGENT_MODEL_ID", "INTERVIEW_SCREENING_MODEL_ID"):
        if environ.get(setting, "").strip():
            return environ[setting].strip(), setting
    return "", ""


def agent_model_id(agent, environ=os.environ) -> str:
    return agent_model(agent, environ)[0]


def screening_mode(environ=os.environ) -> str:
    """The configured mode. An unknown value is a configuration mistake: warn and keep the existing behaviour."""
    value = (environ.get("INTERVIEW_SCREENING_MODE") or "single").strip().lower()
    if value in MODES:
        return value
    logger.warning("Unknown INTERVIEW_SCREENING_MODE %r; using single", value)
    return "single"


def screening_plan(environ=os.environ) -> ScreeningPlan:
    """The plan for a screening queued now. Without a model id the agent cannot run, so the mode is single."""
    mode = screening_mode(environ)
    if mode != "single" and not agent_model_id("screening", environ):
        logger.warning("INTERVIEW_SCREENING_MODE=%s needs a model: set INTERVIEW_AGENT_MODEL_ID or INTERVIEW_SCREENING_MODEL_ID; using single", mode)
        return SINGLE
    return PLANS[mode]


# ---- agents that prepare work for the approval inbox -----------------------------------------------------------------------
#
#   INTERVIEW_AGENTS="communication=propose,resume_check=shadow"      (default: every agent off)
#
# off: nothing changes. shadow: proposals are stored for comparison and shown to nobody. propose: they reach the inbox.
# The screening *evaluator* is still chosen by INTERVIEW_SCREENING_MODE; `screening` here starts screenings of verified
# resumes and turns their recommendations into proposals.

AGENTS = {
    "job_setup": "Job setup",
    "resume_check": "Resume check",
    "screening": "Screening",
    "communication": "Communication",
    "assessment_design": "Assessment design",
    "answer_review": "Answer evaluation",
    "scheduling": "Scheduling",
    "decision_brief": "Decision brief",
    "clarification": "Clarification questions",
}
NO_MODEL = {"scheduling", "clarification"}         # rules only
SWITCHES = ("off", "shadow", "propose")


def agent_switches(environ=os.environ) -> dict[str, str]:
    """Each agent's switch. A mistake in the setting is logged and leaves that agent off."""
    result = dict.fromkeys(AGENTS, "off")
    for part in (environ.get("INTERVIEW_AGENTS") or "").split(","):
        if not part.strip():
            continue
        name, _, value = (item.strip().lower() for item in part.partition("="))
        if (name != "all" and name not in AGENTS) or value not in SWITCHES:
            logger.warning("Ignoring %r in INTERVIEW_AGENTS; use agent=off|shadow|propose with one of: all, %s", part.strip(), ", ".join(AGENTS))
            continue
        result.update(dict.fromkeys(AGENTS, value) if name == "all" else {name: value})
    return result
