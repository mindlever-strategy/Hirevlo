"""Which path a new screening task takes: `INTERVIEW_SCREENING_MODE=single|shadow|agent` (default `single`).

- single: the existing `screen_candidate` task and evaluator. Nothing else changes.
- shadow: the same, plus an `agent_run` task beside it. The agent's result is stored for comparison and is never
  shown as the recommendation.
- agent: the screening is an `agent_run` task and its result is the recommendation (recruiters still decide).

This module imports neither LangGraph nor LangChain: the workflow reads it on every start.
"""

from dataclasses import dataclass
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


def agent_model_id(environ=os.environ) -> str:
    return (environ.get("INTERVIEW_AGENT_MODEL_ID") or environ.get("INTERVIEW_SCREENING_MODEL_ID") or "").strip()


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
    if mode != "single" and not agent_model_id(environ):
        logger.warning("INTERVIEW_SCREENING_MODE=%s needs INTERVIEW_AGENT_MODEL_ID or INTERVIEW_SCREENING_MODEL_ID; using single", mode)
        return SINGLE
    return PLANS[mode]
