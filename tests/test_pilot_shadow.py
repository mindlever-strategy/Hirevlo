"""Pilot shadow mode: the agreement summary in the Operations panel and checkpoint purging on candidate erasure."""

from langgraph.checkpoint.base import empty_checkpoint

from interview_mvp.agents.runtime import checkpointer_scope
from interview_mvp.privacy import erase_candidate
from test_agent_runs import (AGREEING, active_opening, agent_environment, drain, mode, queued,  # noqa: F401
                             tasks, tool_call, worker)
from test_m1 import environment  # noqa: F401


def test_operations_show_the_shadow_summary_to_opening_staff(environment, monkeypatch):
    mode(monkeypatch, "shadow")
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as outsider:
        opening, base = active_opening(environment, recruiter, manager, "Shadow operations")
        queued(environment, recruiter, base, opening)
        drain(worker(environment, [[tool_call("get_section", field="skills"), AGREEING]]))
        shadow = recruiter.get(base + "/operations").json()["agent_shadow"]
        assert shadow["mode"] == "shadow" and shadow["runs"] == 1
        assert {"recommendation_agreement", "per_criterion", "usd_per_run", "seconds_per_run"} <= set(shadow)
        assert outsider.get(base + "/operations").status_code == 404


def test_single_mode_without_runs_hides_the_summary(environment, monkeypatch):
    mode(monkeypatch, "single")
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base = active_opening(environment, recruiter, manager, "No agent")
        assert recruiter.get(base + "/operations").json()["agent_shadow"] is None


def test_erasure_purges_checkpoints_left_by_unfinished_agent_runs(environment, monkeypatch):
    """Finished runs delete their own checkpoint; a cancelled or crashed one leaves candidate text behind."""
    mode(monkeypatch, "shadow")
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Erasure purge")
        candidate, _ = queued(environment, recruiter, base, opening)
    run_id = next(item["id"] for item in tasks(environment, "agent_run"))
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE tasks SET status = 'cancelled' WHERE id = ?", (run_id,))
    with checkpointer_scope(environment.db) as saver:
        saver.put({"configurable": {"thread_id": run_id, "checkpoint_ns": ""}}, empty_checkpoint(),
                  {"source": "input", "step": 0, "parents": {}}, {})
        assert saver.get_tuple({"configurable": {"thread_id": run_id}}) is not None
    erase_candidate(environment.db, candidate["id"], "operator:fixture", provider=None)
    with checkpointer_scope(environment.db) as saver:
        assert saver.get_tuple({"configurable": {"thread_id": run_id}}) is None


def test_a_failed_purge_rolls_the_erasure_back(environment, monkeypatch):
    mode(monkeypatch, "shadow")
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Purge failure")
        candidate, _ = queued(environment, recruiter, base, opening)
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE tasks SET status = 'cancelled' WHERE kind = 'agent_run'")

    def broken(database, task_ids, environ=None):
        raise OSError("checkpoint store unavailable")

    monkeypatch.setattr("interview_mvp.agents.runtime.purge_threads", broken)
    try:
        erase_candidate(environment.db, candidate["id"], "operator:fixture", provider=None)
    except OSError:
        pass
    else:
        raise AssertionError("the erasure must fail when the checkpoints cannot be purged")
    with environment.db.connect() as connection:
        assert connection.execute("SELECT COUNT(*) AS n FROM applications WHERE id = ?", (candidate["id"],)).fetchone()["n"] == 1
