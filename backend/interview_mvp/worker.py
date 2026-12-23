from dataclasses import dataclass
import getpass
import json
import logging
import time
from typing import Callable

from .database import Database, WorkflowError, audit, identifier, one, timestamp
from .email_provider import EmailRateLimited, EmailRejected, provider_id
from .failures import describe
from .email_records import EMAIL_TASKS, email_payload, record_acceptance
from .model_telemetry import model_context
from .operations import agents_paused, dispatch_paused
from .resume_documents import ResumeParseError
from .resume_intake import persist_extraction
from .resume_profile import ResumeProfile
from .screening import persist_screening
from .screening_rules import ScreeningFailure, ScreeningResult
from .workflow import STAGE_TRANSITIONS, application_for, apply_stage, change_task_status, task_is_current


logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
LEASE_SECONDS = 120
AGENT_TASKS = {"agent_run", "agent_task"}


@dataclass(frozen=True)
class Work:
    task_id: str
    operation_id: str
    lease_token: str
    kind: str
    payload: dict
    opening_id: str
    application_id: str


@dataclass(frozen=True)
class WorkResult:
    next_stage: str | None = None
    provider_reference: str | None = None
    resume_profile: ResumeProfile | None = None
    screening_result: ScreeningResult | None = None


class RetryableTaskError(Exception):
    """The handler verified that retrying cannot duplicate an external action."""


class Worker:
    def __init__(self, database: Database, handlers: dict[str, Callable[[Work], WorkResult]],
                 *, clock: Callable[[], float] = time.time):
        self.database = database
        self.handlers = handlers
        self.clock = clock

    def _recover_expired(self, connection, now):
        # Another worker may be recovering the same task: skip rows it holds (PostgreSQL) rather than wait or repeat it.
        expired = connection.execute(
            f"""SELECT tasks.*, openings.state AS opening_state FROM tasks
               JOIN openings ON openings.id = tasks.opening_id
               WHERE status = 'running' AND lease_until <= ?{connection.claim_lock}""", (now,),
        ).fetchall()
        for task in expired:
            if task["kind"] in EMAIL_TASKS and task["dispatch_started_at"] is not None:
                state = "reconcile"
                note = "Email worker stopped before the provider outcome was recorded"
            elif task["opening_state"] == "terminated":
                state = "cancelled"
                note = "Opening terminated while task was running"
            elif task["attempts"] >= MAX_ATTEMPTS:
                state = "failed"
                note = "Worker lease expired after the last automatic attempt"
            else:
                state = "queued"
                note = "Worker lease expired; task is available to resume"
            details = {"retryable": True} if task["kind"] == "candidate_email" and state == "failed" else None
            change_task_status(connection, task, state, note, ready_at=now, result=details)

    def claim(self):
        now = self.clock()
        with self.database.connect(write=True) as connection:
            self._recover_expired(connection, now)
            if not self.handlers:
                return None
            kinds = ", ".join("?" for _ in self.handlers)
            email_paused, no_agents = dispatch_paused(connection), agents_paused(connection)
            left_alone = []
            # One candidate at a time. On PostgreSQL the row is locked and rows other workers hold are skipped, so two
            # workers never claim the same task; SQLite's single writer gives the same guarantee.
            while True:
                excluded = f" AND tasks.id NOT IN ({', '.join('?' for _ in left_alone)})" if left_alone else ""
                task = connection.execute(
                    f"""SELECT tasks.* FROM tasks JOIN openings ON openings.id = tasks.opening_id
                        WHERE (openings.state = 'active' OR (openings.state = 'draft' AND tasks.kind = 'parse_resume'))
                          AND tasks.status = 'queued' AND tasks.ready_at <= ?
                          AND tasks.kind IN ({kinds}){excluded} ORDER BY tasks.ready_at, tasks.id LIMIT 1{connection.claim_lock}""",
                    (now, *self.handlers, *left_alone),
                ).fetchone()
                if task is None:
                    return None
                if (task["kind"] in EMAIL_TASKS and email_paused) or (task["kind"] in AGENT_TASKS and no_agents):
                    left_alone.append(task["id"])
                    continue
                if not task_is_current(connection, task):
                    change_task_status(connection, task, "cancelled", "Task prerequisites are no longer current")
                    continue
                token = identifier()
                connection.execute(
                    """UPDATE tasks SET status = 'running', lease_token = ?, lease_until = ?,
                       attempts = attempts + 1, updated_at = ? WHERE id = ?""",
                    (token, now + LEASE_SECONDS, timestamp(), task["id"]),
                )
                audit(connection, task["opening_id"], "system:worker", "task.running", "Worker claimed task",
                      {"status": task["status"], "attempts": task["attempts"]},
                      {"status": "running", "attempts": task["attempts"] + 1},
                      application_id=task["application_id"])
                payload = json.loads(task["payload"])
                if task["kind"] in EMAIL_TASKS:
                    payload = email_payload(connection, task)
                return Work(task["id"], task["operation_id"], token, task["kind"], payload,
                            task["opening_id"], task["application_id"])

    def run_once(self) -> bool:
        work = self.claim()
        if work is None:
            return False
        if work.kind in EMAIL_TASKS and not self.start_dispatch(work):
            return True
        try:
            with model_context(self.database, work.opening_id, work.operation_id, work.kind):
                result = self.handlers[work.kind](work)
            if not isinstance(result, WorkResult) or (work.kind in EMAIL_TASKS and not result.provider_reference):
                raise ValueError("Handler returned an invalid outcome")
        except RetryableTaskError:
            self.finish(work, known_retryable_failure=True)
        except EmailRateLimited as error:
            self.finish(work, known_retryable_failure=True, failure_message=str(error))
        except EmailRejected as error:
            self.finish(work, known_unsent_failure=True, failure_message=str(error))
        except (ResumeParseError, ScreeningFailure) as error:
            self.finish(work, failure_message=str(error))
        except Exception as error:
            logger.error("Task %s (%s) failed unexpectedly: %s", work.task_id, work.kind, describe(error))
            self.finish(work)
        else:
            self.finish(work, result)
        return True

    def start_dispatch(self, work) -> bool:
        """Recheck an email claim immediately before handing it to a provider."""
        now = self.clock()
        with self.database.connect(write=True) as connection:
            task = connection.execute(
                f"""SELECT * FROM tasks WHERE id = ? AND kind IN ('email', 'candidate_email') AND status = 'running'
                   AND lease_token = ? AND lease_until > ? AND dispatch_started_at IS NULL{connection.row_lock}""",
                (work.task_id, work.lease_token, now),
            ).fetchone()
            if task is None:
                return False
            opening = one(connection, "SELECT state FROM openings WHERE id = ?", (task["opening_id"],))
            if opening["state"] == "terminated" or not task_is_current(connection, task):
                change_task_status(connection, task, "cancelled", "Email authorization is no longer current")
                return False
            if opening["state"] == "paused" or dispatch_paused(connection):
                change_task_status(connection, task, "queued", "Dispatch paused before email handoff", ready_at=now)
                return False
            started_at = timestamp()
            connection.execute(
                "UPDATE tasks SET dispatch_started_at = ?, updated_at = ?, lease_until = ? WHERE id = ?",
                (started_at, started_at, now + LEASE_SECONDS, task["id"]),
            )
            audit(connection, task["opening_id"], "system:worker", "email.dispatch_started",
                  "Passed final dispatch checks", {"dispatch_started_at": None},
                  {"dispatch_started_at": started_at}, application_id=task["application_id"])
            return True

    def finish(self, work, result=None, *, known_retryable_failure=False, known_unsent_failure=False,
               failure_message=None) -> bool:
        now = self.clock()
        with self.database.connect(write=True) as connection:
            task = connection.execute(
                f"SELECT * FROM tasks WHERE id = ? AND status = 'running' AND lease_token = ?{connection.row_lock}",
                (work.task_id, work.lease_token),
            ).fetchone()
            if task is None:
                return False
            opening = one(connection, "SELECT state FROM openings WHERE id = ?", (task["opening_id"],))
            if task["kind"] in EMAIL_TASKS:
                if task["dispatch_started_at"] is None:
                    return False
                if result is not None and not result.provider_reference:
                    result = None
                if result is not None:
                    try:
                        record_acceptance(connection, task, provider_id(result.provider_reference))
                    except WorkflowError:
                        change_task_status(connection, task, "reconcile", "The provider reference needs reconciliation")
                        return True
                    change_task_status(connection, task, "succeeded", "Provider accepted the message",
                                       result={"provider_reference": result.provider_reference})
                    return True
                if not known_retryable_failure and not known_unsent_failure:
                    change_task_status(connection, task, "reconcile", "Provider outcome unknown; do not resend")
                    return True
            if opening["state"] == "terminated" or not task_is_current(connection, task):
                change_task_status(connection, task, "cancelled", "Opening terminated or task prerequisites changed")
            elif known_unsent_failure:
                change_task_status(connection, task, "failed", failure_message or "Provider rejected the message",
                                   result={"retryable": False})
            elif opening["state"] == "paused" or (known_retryable_failure and task["attempts"] < MAX_ATTEMPTS):
                delay = 2 ** task["attempts"] if known_retryable_failure else 0
                change_task_status(connection, task, "queued", failure_message or "Work held or safe to retry",
                                   ready_at=now + delay)
            elif result is None:
                change_task_status(connection, task, "failed", failure_message or "Task failed before completion",
                                   result={"retryable": known_retryable_failure} if task["kind"] == "candidate_email" else None)
            else:
                return self._complete_internal(connection, task, result)
            return True

    @staticmethod
    def _complete_internal(connection, task, result):
        if result.resume_profile is not None:
            if task["kind"] != "parse_resume" or result.next_stage != "parse_review":
                change_task_status(connection, task, "failed", "Resume result is incompatible with this task")
                return True
        if result.screening_result is not None:
            if task["kind"] not in {"screen_candidate", "agent_run"} or result.next_stage != "screening_review":
                change_task_status(connection, task, "failed", "Screening result is incompatible with this task")
                return True
        if result.next_stage is not None:
            application = application_for(connection, task["opening_id"], task["application_id"])
            screened = task["kind"] in {"screen_candidate", "agent_run"} and result.next_stage == "screening_review"
            rescreened = screened and application["rescreen_required"]
            if result.next_stage not in STAGE_TRANSITIONS.get(task["expected_stage"], set()) and not rescreened:
                change_task_status(connection, task, "failed", "Handler proposed an invalid stage transition")
                return True
            if result.resume_profile is not None:
                persist_extraction(connection, application, json.loads(task["payload"])["document_id"],
                                   result.resume_profile)
            if result.screening_result is not None:
                persist_screening(connection, task, application, result.screening_result)
            apply_stage(connection, application, result.next_stage, "system:worker", "Worker completed task",
                        completed_screening=screened)
        change_task_status(connection, task, "succeeded", "Task completed")
        return True

    def reconcile_email(self, task_id, provider_reference, justification):
        """Record a provider-confirmed acceptance after an ambiguous dispatch."""
        if not provider_reference.strip() or not justification.strip():
            raise WorkflowError(400, "Provider reference and justification are required")
        with self.database.connect(write=True) as connection:
            task = one(connection, f"SELECT * FROM tasks WHERE id = ? AND kind IN ('email', 'candidate_email'){connection.row_lock}", (task_id,))
            if task["status"] != "reconcile":
                raise WorkflowError(409, "Email is not waiting for reconciliation")
            record_acceptance(connection, task, provider_id(provider_reference))
            change_task_status(connection, task, "succeeded", justification, actor=f"operator:{getpass.getuser()}",
                               result={"provider_reference": provider_reference})
