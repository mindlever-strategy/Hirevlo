"""The `agent_task` task: work a model-using agent does about one candidate. It ends in proposals, never in a change.

    payload {"agent": "resume_check" | "reply" | "answer_review" | "decision_brief", "switch": its name in INTERVIEW_AGENTS, ...}

The task queue supplies the lease, retries and stale checks. The orchestrator queues these tasks.
LangGraph loads when a run starts, so an install without it can still import the app.
"""

import logging
import os
import time

from ..database import WorkflowError, audit
from ..model_client import bedrock_converse
from ..model_telemetry import model_context
from ..worker import RetryableTaskError, WorkResult
from .mode import agent_model_id, agent_switches
from .orchestrator import write_proposals
from .runtime import Budget, LeaseLost, ModelCallFailed, TaskHooks, checkpointer_scope, configured_chat_model

logger = logging.getLogger(__name__)


def graph_runner(database, work, stage, model_id, model_factory, clock, environ):
    """Run a ToolAgent for this task and return its final state, or None when the graph itself gave up."""
    def run(build):
        from langgraph.errors import GraphRecursionError

        hooks = TaskHooks(database, work, model_id, clock=clock, stage=stage)
        with checkpointer_scope(database, environ) as saver:
            agent = build(model=model_factory(model_id), model_id=model_id, hooks=hooks, budget=Budget.from_env(environ), checkpointer=saver)
            try:
                state, _ = agent.run(work.task_id)
            except GraphRecursionError:
                state = None
            saver.delete_thread(work.task_id)       # a finished run no longer needs it, and it holds candidate text
            return state
    return run


def run_agent_work(database, work, *, model_factory=None, converse=None, clock=time.time, environ=os.environ) -> WorkResult:
    agent, switch = work.payload["agent"], agent_switches(environ)[work.payload["switch"]]
    model_id = agent_model_id(work.payload["switch"], environ)
    if switch == "off" or not model_id:
        return WorkResult()                         # switched off after it was queued
    shadow = switch == "shadow"
    hooks, call = TaskHooks(database, work, model_id, clock=clock, stage=agent), converse or bedrock_converse()

    def leased(**request):
        hooks.heartbeat()                           # several slow calls in a row must not outlast the task's lease
        return call(**request)

    try:
        if agent == "resume_check":
            from .resume_check import run_resume_check
            drafts = run_resume_check(database, work, graph_runner(database, work, "resume_check", model_id,
                                                                   model_factory or configured_chat_model, clock, environ))
        elif agent == "decision_brief":
            from .briefs import run_brief
            drafts = run_brief(database, work, graph_runner(database, work, "decision_brief", model_id,
                                                            model_factory or configured_chat_model, clock, environ))
        elif agent == "answer_review":
            from .answer_review import run_answer_review
            with model_context(database, work.opening_id, work.operation_id, "answer_review"):
                try:
                    drafts = run_answer_review(database, work, leased, model_id)
                except (KeyError, LeaseLost, WorkflowError):
                    raise
                except Exception as error:
                    raise RetryableTaskError(type(error).__name__) from error
        elif agent == "reply":
            from .replies import run_reply
            with model_context(database, work.opening_id, work.operation_id, "reply"):
                drafts = run_reply(database, work, leased, model_id)
        else:
            raise ValueError("Unknown agent")
    except ModelCallFailed as error:
        raise RetryableTaskError(str(error)) from error
    except (LeaseLost, RetryableTaskError):
        raise
    except Exception:
        if not shadow:
            raise
        logger.exception("A shadow agent run failed")
        return WorkResult()
    if not drafts and not shadow:
        with database.connect(write=True) as connection:
            audit(connection, work.opening_id, f"system:agent:{work.payload['switch']}", "agent.nothing_prepared",
                  "The agent could not finish, so this step is left to a person", None, {"task_id": work.task_id, "agent": agent},
                  application_id=work.application_id)
    write_proposals(database, work.opening_id, work.payload["switch"], shadow, drafts)
    return WorkResult()


def agent_task_handler(database, *, model_factory=None, converse=None, clock=time.time, environ=os.environ):
    return lambda work: run_agent_work(database, work, model_factory=model_factory, converse=converse, clock=clock, environ=environ)
