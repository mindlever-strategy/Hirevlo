"""What every agent run needs besides its graph: budgets, the Bedrock chat model, the lease heartbeat, step
recording and the checkpoint store.

Budgets are checked before each model call and each tool call, so a run overshoots a limit by at most the one call
already in flight. A breach ends the run as a manual review; it never produces a guess.
"""

from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
import time

from ..database import timestamp
from ..model_telemetry import record_model_call
from ..models import known, output_limit, read_timeout as timeout_for
from ..screening_rules import ScreeningFailure
from ..worker import LEASE_SECONDS


class LeaseLost(Exception):
    """Another worker owns the task now. Stop without writing anything."""


class ModelCallFailed(Exception):
    """The model call failed (throttling, timeout, access). The run can resume from its checkpoint."""


class AgentPaused(ScreeningFailure):
    """The run is waiting for a recruiter's answer. Its checkpoint is kept. The worker records it as a failed task
    whose message names the questions; answering re-queues the task."""

    def __init__(self, questions):
        super().__init__("Waiting for a recruiter's answer: " + " ".join(questions))
        self.questions = questions


@dataclass(frozen=True)
class Budget:
    max_steps: int = 12             # model calls
    max_tool_calls: int = 40
    max_tokens: int = 150_000       # input plus output, summed over every call
    max_usd: float = 0.50           # only measurable when INTERVIEW_MODEL_PRICING_JSON prices the model
    max_seconds: float = 180.0      # per attempt; a resumed attempt starts its own clock

    @classmethod
    def from_env(cls, environ=os.environ):
        defaults = cls()
        names = {"max_steps": int, "max_tool_calls": int, "max_tokens": int, "max_usd": float, "max_seconds": float}
        values = {}
        for name, kind in names.items():
            raw = environ.get("INTERVIEW_AGENT_" + name.upper(), "").strip()
            try:
                values[name] = kind(raw) if raw else getattr(defaults, name)
            except ValueError:
                values[name] = getattr(defaults, name)
        return cls(**values)

    def breach(self, state, elapsed: float) -> str | None:
        """The name of the first exhausted limit, or None. `state` is the graph state's counters."""
        limits = (
            ("steps", state.get("steps", 0) >= self.max_steps),
            ("tool_calls", state.get("tool_calls", 0) >= self.max_tool_calls),
            ("tokens", state.get("input_tokens", 0) + state.get("output_tokens", 0) >= self.max_tokens),
            ("dollars", state.get("usd", 0.0) >= self.max_usd),
            ("seconds", elapsed >= self.max_seconds),
        )
        return next((name for name, exhausted in limits if exhausted), None)


def args_hash(args) -> str:
    return hashlib.sha256(json.dumps(args, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:32]


class NullHooks:
    """Hooks for runs outside a task (the eval): nothing is persisted."""

    def heartbeat(self):
        pass

    def step(self, step_no, tool, args, summary, milliseconds, *, cost=None, input_tokens=None, output_tokens=None):
        pass

    def model_call(self, outcome, milliseconds, input_tokens, output_tokens):
        pass


class TaskHooks:
    """Hooks for a run inside a claimed `agent_run` task: keeps the lease alive and writes `agent_steps` and `model_calls`."""

    def __init__(self, database, work, model_id, *, clock=time.time, lease_seconds=LEASE_SECONDS, stage="agent_run"):
        self.database = database
        self.work = work
        self.model_id = model_id
        self.clock = clock
        self.lease_seconds = lease_seconds
        self.stage = stage

    def heartbeat(self):
        with self.database.connect(write=True) as connection:
            updated = connection.execute(
                "UPDATE tasks SET lease_until = ? WHERE id = ? AND status = 'running' AND lease_token = ?",
                (self.clock() + self.lease_seconds, self.work.task_id, self.work.lease_token),
            ).rowcount
        if updated != 1:
            raise LeaseLost(self.work.task_id)

    def step(self, step_no, tool, args, summary, milliseconds, *, cost=None, input_tokens=None, output_tokens=None):
        with self.database.connect(write=True) as connection:
            connection.execute(
                """INSERT INTO agent_steps (task_id, step_no, tool, args_hash, result_summary, duration_ms, cost_usd,
                       input_tokens, output_tokens, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT(task_id, step_no) DO UPDATE SET tool = excluded.tool, args_hash = excluded.args_hash,
                       result_summary = excluded.result_summary, duration_ms = excluded.duration_ms,
                       cost_usd = excluded.cost_usd, input_tokens = excluded.input_tokens,
                       output_tokens = excluded.output_tokens, recorded_at = excluded.recorded_at""",
                (self.work.task_id, step_no, tool, args_hash(args), summary[:500], int(milliseconds), cost,
                 input_tokens, output_tokens, timestamp()),
            )

    def model_call(self, outcome, milliseconds, input_tokens, output_tokens):
        record_model_call(self.database, self.work.opening_id, self.work.operation_id, self.stage, self.model_id,
                          outcome, int(milliseconds), input_tokens, output_tokens)


def bedrock_chat_model(model_id: str, *, max_tokens: int = 4096, read_timeout: int = 65):
    """The Bedrock chat model (Converse API through langchain-aws). Temperature 0 where the model accepts it; one attempt per call, because the
    graph resumes from its checkpoint and the worker owns retries."""
    from botocore.config import Config
    from langchain_aws import ChatBedrockConverse

    model = known(model_id)
    return ChatBedrockConverse(
        model=model_id, temperature=0 if model is None or model.temperature else None, max_tokens=output_limit(model_id, max_tokens),
        region_name=os.environ.get("AWS_REGION") or None,
        config=Config(connect_timeout=5, read_timeout=timeout_for(model_id, read_timeout), retries={"total_max_attempts": 1}),
    )


def configured_chat_model(model_id: str):
    """The model factory the task handler uses. Tests replace it with a scripted model."""
    return bedrock_chat_model(model_id)


# Checkpoint stores. The graph only needs a LangGraph checkpointer, so the store is a setting:
#   INTERVIEW_AGENT_CHECKPOINTER=sqlite (default; a file beside the database) | postgres | memory
@contextmanager
def _sqlite_checkpointer(database, environ):
    from langgraph.checkpoint.sqlite import SqliteSaver

    configured = environ.get("INTERVIEW_AGENT_CHECKPOINT_PATH", "").strip()
    path = configured or str(database.path.with_name("agent-checkpoints.sqlite"))
    os.makedirs(os.path.dirname(os.path.abspath(path)), mode=0o700, exist_ok=True)
    with SqliteSaver.from_conn_string(path) as saver:
        yield saver


@contextmanager
def _postgres_checkpointer(database, environ):
    from langgraph.checkpoint.postgres import PostgresSaver

    url = environ.get("INTERVIEW_AGENT_CHECKPOINT_URL", "").strip()
    if not url:
        raise RuntimeError("INTERVIEW_AGENT_CHECKPOINT_URL is required for the postgres checkpointer")
    with PostgresSaver.from_conn_string(url) as saver:
        saver.setup()
        yield saver


@contextmanager
def _memory_checkpointer(database, environ):
    from langgraph.checkpoint.memory import InMemorySaver

    yield InMemorySaver()


CHECKPOINTERS = {"sqlite": _sqlite_checkpointer, "postgres": _postgres_checkpointer, "memory": _memory_checkpointer}


@contextmanager
def checkpointer_scope(database=None, environ=os.environ):
    """A checkpoint store for one run. The thread id is the task id, so a retry finds its own history."""
    name = (environ.get("INTERVIEW_AGENT_CHECKPOINTER") or "sqlite").strip().lower()
    if name not in CHECKPOINTERS:
        raise RuntimeError(f"Unknown INTERVIEW_AGENT_CHECKPOINTER {name!r}; use one of {', '.join(CHECKPOINTERS)}")
    with CHECKPOINTERS[name](database, environ) as saver:
        yield saver


def purge_threads(database, task_ids, environ=os.environ):
    """Delete the checkpoints of finished or erased runs. They hold candidate text from tool results, so
    erasure must call this for the application's `agent_run` and `agent_task` ids."""
    with checkpointer_scope(database, environ) as saver:
        for task_id in task_ids:
            saver.delete_thread(task_id)
