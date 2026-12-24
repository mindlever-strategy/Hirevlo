"""The `agent_run` task: run the screening agent inside a claimed task, store what it found, report on shadow runs.

    handlers["agent_run"] = agent_run_handler(database)       # registered in api.py next to the other handlers

Binding run (mode `agent`): the handler returns the scored result and the worker records it exactly as it records a
`screen_candidate` result, so the review queue, stale-work checks and decisions behave the same.
Shadow run (mode `shadow`): the handler stores its result in `agent_results` (binding = 0) and returns nothing for the
workflow. A shadow failure is recorded and never reaches a recruiter.

LangGraph loads when a run starts, not when this module is imported: the app imports this on every start, including
in single mode on an install that has no LangGraph.
"""

from collections import defaultdict
import json
import os
import time

from ..database import WorkflowError, audit, encode, one, timestamp
from ..screening import screening_inputs
from ..screening_rules import local_evaluate, scored_result
from ..worker import RetryableTaskError, WorkResult
from ..workflow import change_task_status, opening_for
from .mode import agent_model_id
from .runtime import AgentPaused, Budget, LeaseLost, ModelCallFailed, TaskHooks, checkpointer_scope, configured_chat_model

WAITING = "Waiting for a recruiter's answer"


def clarification_enabled(environ=os.environ) -> bool:
    return environ.get("INTERVIEW_AGENT_CLARIFY", "").strip() == "1"


def run_agent_task(database, work, *, model_factory=None, clock=time.time, environ=os.environ) -> WorkResult:
    from .screening_graph import agent_result

    shadow = bool(work.payload.get("shadow"))
    criteria, sources, policy, approved_policy = screening_inputs(database, work)
    model_id = agent_model_id("screening", environ)
    started = time.monotonic()
    if not sources:
        # No evidence is a valid case with zero coverage, not a model job (the single path does the same).
        result = scored_result(criteria, sources, local_evaluate(criteria, sources), policy, approved_policy=approved_policy)
        store_result(database, work, result, None, "completed", None, started, binding=not shadow)
        return WorkResult() if shadow else WorkResult("screening_review", screening_result=result)
    try:
        outcome = execute(database, work, criteria, sources, model_id, model_factory or configured_chat_model,
                          clock=clock, environ=environ, clarify=not shadow and clarification_enabled(environ))
    except ModelCallFailed as error:
        # The agent only reads, so repeating the run cannot duplicate an external action. Its checkpoint is kept.
        raise RetryableTaskError(str(error)) from error
    except (LeaseLost, AgentPaused):
        raise
    except Exception as error:
        if not shadow:
            raise
        store_result(database, work, None, None, "failed", type(error).__name__, started, binding=False)
        return WorkResult()
    result = agent_result(outcome, criteria, sources, policy, approved_policy=approved_policy)
    store_result(database, work, result, outcome, "halted" if outcome.halt else "completed", outcome.halt, started,
                 binding=not shadow)
    return WorkResult() if shadow else WorkResult("screening_review", screening_result=result)


def execute(database, work, criteria, sources, model_id, model_factory, *, clock, environ, clarify):
    from langgraph.errors import GraphRecursionError

    from .screening_graph import AgentOutcome, ScreeningAgent

    hooks = TaskHooks(database, work, model_id, clock=clock)
    with checkpointer_scope(database, environ) as saver:
        agent = ScreeningAgent(model=model_factory(model_id), model_id=model_id, criteria=criteria, evidence=sources,
                               hooks=hooks, budget=Budget.from_env(environ), clarify=clarify, checkpointer=saver)
        try:
            outcome, questions = agent.run(work.task_id, resume=work.payload.get("clarification"))
        except GraphRecursionError:
            return AgentOutcome(None, "recursion", False, (), {})
        if outcome is None:
            raise AgentPaused(questions)
        # The finished run no longer needs its checkpoint, and it holds candidate text.
        saver.delete_thread(work.task_id)
        return outcome


def store_result(database, work, result, outcome, status, halt, started, *, binding):
    usage = dict(outcome.usage) if outcome else {}
    usage["seconds"] = round(time.monotonic() - started, 2)
    with database.connect(write=True) as connection:
        connection.execute(
            """INSERT INTO agent_results (task_id, application_id, criteria_id, profile_revision, binding, status,
                   halt_reason, recommendation, score, coverage, result, usage, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(task_id) DO UPDATE SET status = excluded.status, halt_reason = excluded.halt_reason,
                   recommendation = excluded.recommendation, score = excluded.score, coverage = excluded.coverage,
                   result = excluded.result, usage = excluded.usage, created_at = excluded.created_at""",
            (work.task_id, work.application_id, work.payload["criteria_id"], work.payload["profile_revision"],
             int(binding), status, halt, result and result.recommendation, result and result.score,
             result and result.coverage, result and encode(result.model_dump()), encode(usage), timestamp()),
        )


def agent_run_handler(database, *, model_factory=None, clock=time.time, environ=os.environ):
    """The function to register as `handlers["agent_run"]`. The model is built when a run starts, never at import."""
    return lambda work: run_agent_task(database, work, model_factory=model_factory, clock=clock, environ=environ)


def answer_clarification(database, task_id, staff_id, action, note=""):
    """A recruiter's answer to a paused run. Only a recruiter on the opening may answer; the task is re-queued and resumes
    from its checkpoint. `action` is "proceed" (finish with the current findings) or "reinvestigate" (with a note)."""
    if action not in {"proceed", "reinvestigate"}:
        raise WorkflowError(422, "Choose proceed or reinvestigate.")
    with database.connect(write=True) as connection:
        task = one(connection, "SELECT * FROM tasks WHERE id = ? AND kind = 'agent_run'", (task_id,))
        opening_for(connection, task["opening_id"], staff_id, "recruiter")
        if task["status"] != "failed" or not (task["last_error"] or "").startswith(WAITING):
            raise WorkflowError(409, "This screening run is not waiting for an answer.")
        payload = json.loads(task["payload"])
        payload["clarification"] = {"action": action, "note": note.strip()[:1000]}
        connection.execute("UPDATE tasks SET payload = ? WHERE id = ?", (encode(payload), task_id))
        change_task_status(connection, task, "queued", "A recruiter answered the screening agent's question",
                           actor=staff_id, ready_at=time.time(), reset_attempts=True)
        audit(connection, task["opening_id"], staff_id, "agent.answered", "Answered a screening agent question",
              None, {"task_id": task_id, "action": action}, application_id=task["application_id"])


def agreement_report(database, opening_id=None) -> dict:
    """Shadow runs against the screening that was actually recommended, per criterion, plus run cost.

    Only completed shadow runs with a matching `screening_results` row (same application, criteria and resume revision)
    are compared. Halted and failed runs are counted separately: they are the agent's manual reviews, not disagreements."""
    where = "" if opening_id is None else "AND t.opening_id = ?"
    with database.connect() as connection:
        runs = connection.execute(
            f"""SELECT a.*, t.opening_id FROM agent_results a JOIN tasks t ON t.id = a.task_id
                WHERE a.binding = 0 {where} ORDER BY a.created_at, a.task_id""", () if opening_id is None else (opening_id,),
        ).fetchall()
        counted = {"runs": len(runs), "completed": 0, "halted": 0, "failed": 0, "compared": 0}
        criteria = defaultdict(lambda: {"agree": 0, "total": 0})
        recommendations = {"agree": 0, "total": 0}
        disagreements = []
        totals = {"steps": 0, "input_tokens": 0, "output_tokens": 0, "usd": 0.0, "seconds": 0.0, "usd_unknown_runs": 0}
        for run in runs:
            counted[run["status"]] += 1
            usage = json.loads(run["usage"])
            for name in ("steps", "input_tokens", "output_tokens", "usd", "seconds"):
                totals[name] += usage.get(name, 0)
            totals["usd_unknown_runs"] += bool(usage.get("usd_unknown"))
            if run["status"] != "completed":
                continue
            single = connection.execute(
                """SELECT * FROM screening_results WHERE application_id = ? AND criteria_id = ? AND profile_revision = ?
                   ORDER BY created_at DESC, id DESC LIMIT 1""",
                (run["application_id"], run["criteria_id"], run["profile_revision"]),
            ).fetchone()
            if single is None:
                continue
            counted["compared"] += 1
            baseline, shadow = json.loads(single["result"]), json.loads(run["result"])
            labels = {item["id"]: item["label"] for item in baseline["criteria"]}
            outcomes = {item["criterion_id"]: item["outcome"] for item in baseline["findings"]}
            recommendations["total"] += 1
            recommendations["agree"] += single["recommendation"] == run["recommendation"]
            for finding in shadow["findings"]:
                key = (run["opening_id"], labels[finding["criterion_id"]])
                criteria[key]["total"] += 1
                if outcomes[finding["criterion_id"]] == finding["outcome"]:
                    criteria[key]["agree"] += 1
                else:
                    disagreements.append({"application_id": run["application_id"], "criterion": labels[finding["criterion_id"]],
                                          "single": outcomes[finding["criterion_id"]], "agent": finding["outcome"]})
    per_run = max(len(runs), 1)
    return {
        **counted,
        "recommendation_agreement": recommendations,
        "per_criterion": [{"opening_id": key[0], "criterion": key[1], **value,
                           "agreement": round(value["agree"] / value["total"], 4)} for key, value in sorted(criteria.items())],
        "disagreements": disagreements,
        "cost": {**totals, "usd_per_run": round(totals["usd"] / per_run, 6), "seconds_per_run": round(totals["seconds"] / per_run, 2),
                 "note": "usd is zero unless INTERVIEW_MODEL_PRICING_JSON prices the model; seconds are per attempt"},
    }


__all__ = ["WAITING", "agent_run_handler", "agreement_report", "answer_clarification", "run_agent_task"]
