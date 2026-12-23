import json
import logging
import time

from .database import Database, WorkflowError, audit, encode, identifier, one, timestamp
from .failures import describe
from .model_telemetry import model_context
from .profile_generator import DraftSuggestion
from .profile_schema import JobProfile, ambiguity_questions, approval_issues, clarification_key, merged_questions, profile_from_record
from .workflow import change_task_status, check_opening_state, check_version, opening_for


logger = logging.getLogger(__name__)
DRAFT_STATES = {"draft", "active"}
GENERATION_TIMEOUT = 120


def public_criteria(row):
    profile, legacy = profile_from_record(row["content"])
    result = {key: row[key] for key in (
        "id", "opening_id", "revision", "intake", "edit_version", "approved_by", "approved_at",
        "generation_state", "generation_source", "generation_error",
    )}
    return result | {
        "profile": profile.model_dump(),
        "approval_issues": (["This version needs a structured job profile."] if legacy else []) + approval_issues(profile),
        "screening_policy_approved": bool(row["approved_at"] and "screening_policy" in json.loads(row["content"])),
        "legacy": legacy,
    }


def criteria_for(connection, opening_id, criteria_id):
    return one(connection, "SELECT * FROM criteria_versions WHERE opening_id = ? AND id = ?",
               (opening_id, criteria_id))


def editable(row, expected_edit_version):
    if row["approved_at"] is not None:
        raise WorkflowError(409, "Approved criteria are immutable. Create a new draft to revise them.")
    if row["edit_version"] != expected_edit_version:
        raise WorkflowError(409, "This draft changed. Refresh and review the latest version.")


def flag_stale_work(connection, opening_id, criteria_id, actor):
    tasks = connection.execute(
        """SELECT t.*, a.stage FROM tasks t JOIN applications a ON a.id = t.application_id
           WHERE t.opening_id = ? AND t.criteria_id IS NOT NULL AND t.criteria_id <> ?
           AND (
                (t.kind IN ('screen_candidate', 'agent_run') AND (t.status IN ('queued', 'running', 'failed')
                   OR (t.status = 'succeeded' AND a.stage = 'screening_review')))
                OR (t.kind IN ('email', 'candidate_email') AND (t.status IN ('queued', 'failed')
                   OR (t.status = 'running' AND t.dispatch_started_at IS NULL)))
           )""",
        (opening_id, criteria_id),
    ).fetchall()
    affected = {task["application_id"] for task in tasks}
    affected.update(row["id"] for row in connection.execute(
        "SELECT id FROM applications WHERE opening_id = ? AND stage = 'screening_review'", (opening_id,),
    ))
    for task in tasks:
        if task["status"] in {"queued", "running", "failed"}:
            reason = ("Notice held after the job criteria changed; a new authorized decision is required"
                      if task["kind"] in {"email", "candidate_email"} else "Screening task superseded by approved job criteria")
            change_task_status(connection, task, "cancelled", reason, actor=actor)
    for application_id in sorted(affected):
        application = one(connection, "SELECT version, rescreen_required FROM applications WHERE id = ?",
                          (application_id,))
        connection.execute("UPDATE applications SET rescreen_required = 1, version = version + 1 WHERE id = ?",
                           (application_id,))
        audit(connection, opening_id, actor, "application.rescreen_required", "A replacement job profile was approved",
              dict(application), {"rescreen_required": 1, "version": application["version"] + 1,
                                  "criteria_id": criteria_id}, application_id=application_id)


class JobIntake:
    def __init__(self, database: Database):
        self.database = database

    def list(self, actor, opening_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            return [public_criteria(row) for row in connection.execute(
                "SELECT * FROM criteria_versions WHERE opening_id = ? ORDER BY revision DESC", (opening_id,),
            )]

    def create(self, actor, opening_id, intake, profile, generate, justification):
        if generate and (not intake or profile is not None):
            raise WorkflowError(422, "Provide hiring notes to generate a draft, or start with a manual profile.")
        criteria_id = identifier()
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            check_opening_state(opening, DRAFT_STATES)
            revision = connection.execute(
                "SELECT COALESCE(MAX(revision), 0) + 1 FROM criteria_versions WHERE opening_id = ?", (opening_id,),
            ).fetchone()[0]
            content = profile or JobProfile(role_summary=intake[:4000])
            state = "queued" if generate else "manual"
            connection.execute(
                """INSERT INTO criteria_versions (id, opening_id, revision, content, intake, generation_state)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (criteria_id, opening_id, revision, encode(content.model_dump()), intake, state),
            )
            audit(connection, opening_id, actor, "criteria.created", justification, None,
                  {"id": criteria_id, "revision": revision, "generation_state": state})
            return public_criteria(criteria_for(connection, opening_id, criteria_id))

    def edit(self, actor, opening_id, criteria_id, profile, expected_edit_version, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            check_opening_state(opening, DRAFT_STATES)
            row = criteria_for(connection, opening_id, criteria_id)
            editable(row, expected_edit_version)
            previous, _ = profile_from_record(row["content"])
            answers = {clarification_key(item): item.answer for item in profile.clarifications}
            # Keep generated questions attached to the draft; an editor can supply or amend their answers.
            preserved = [item.model_copy(update={"answer": answers.get(clarification_key(item), item.answer)})
                         for item in previous.clarifications]
            profile.clarifications = merged_questions(profile.clarifications, preserved)
            state = "cancelled" if row["generation_state"] in {"queued", "running"} else row["generation_state"]
            connection.execute(
                """UPDATE criteria_versions SET content = ?, edit_version = edit_version + 1,
                   generation_state = ?, generation_token = NULL, generation_lease_until = NULL WHERE id = ?""",
                (encode(profile.model_dump()), state, criteria_id),
            )
            audit(connection, opening_id, actor, "criteria.edited", justification,
                  {"id": criteria_id, "edit_version": expected_edit_version, "profile": previous.model_dump()},
                  {"id": criteria_id, "edit_version": expected_edit_version + 1, "profile": profile.model_dump()})
            return public_criteria(criteria_for(connection, opening_id, criteria_id))

    def approve(self, actor, opening_id, criteria_id, expected_version, expected_edit_version, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_version(opening, expected_version)
            check_opening_state(opening, DRAFT_STATES)
            row = criteria_for(connection, opening_id, criteria_id)
            editable(row, expected_edit_version)
            if row["generation_state"] in {"queued", "running"}:
                raise WorkflowError(409, "Wait for generation or save a manual edit before approving.")
            issues = public_criteria(row)["approval_issues"]
            if issues:
                raise WorkflowError(422, " ".join(issues))
            connection.execute("UPDATE criteria_versions SET approved_by = ?, approved_at = ? WHERE id = ?",
                               (actor, timestamp(), criteria_id))
            connection.execute(
                "UPDATE openings SET state = 'active', active_criteria_id = ?, version = version + 1 WHERE id = ?",
                (criteria_id, opening_id),
            )
            audit(connection, opening_id, actor, "criteria.approved", justification,
                  {"criteria_id": opening["active_criteria_id"], "state": opening["state"], "version": expected_version},
                  {"criteria_id": criteria_id, "state": "active", "version": expected_version + 1,
                   "edit_version": expected_edit_version})
            if opening["active_criteria_id"] is not None:
                flag_stale_work(connection, opening_id, criteria_id, actor)


class DraftWorker:
    def __init__(self, database, generator, *, clock=time.time):
        self.database = database
        self.generator = generator
        self.clock = clock

    def _claim(self):
        now = self.clock()
        with self.database.connect(write=True) as connection:
            expired = connection.execute(
                "SELECT * FROM criteria_versions WHERE generation_state = 'running' AND generation_lease_until <= ?",
                (now,),
            ).fetchall()
            for row in expired:
                self._finish_state(connection, row, "failed", error="Generation was interrupted. Edit the draft manually or request a new draft.")
            row = connection.execute(
                """SELECT c.* FROM criteria_versions c JOIN openings o ON o.id = c.opening_id
                   WHERE c.generation_state = 'queued' AND c.approved_at IS NULL AND o.state IN ('draft', 'active')
                   ORDER BY c.rowid LIMIT 1""",
            ).fetchone()
            if row is None:
                return None
            token = identifier()
            connection.execute(
                """UPDATE criteria_versions SET generation_state = 'running', generation_token = ?,
                   generation_lease_until = ? WHERE id = ?""", (token, now + GENERATION_TIMEOUT, row["id"]),
            )
            return dict(row) | {"generation_token": token}

    def run_once(self):
        work = self._claim()
        if work is None:
            return False
        try:
            with model_context(self.database, work["opening_id"], work["id"], "job_draft"):
                suggestion = self.generator(work["intake"])
            if not isinstance(suggestion, DraftSuggestion):
                raise ValueError("Invalid generator response")
            profile = JobProfile.model_validate(suggestion.profile.model_dump())
            profile.clarifications = merged_questions(
                [item.model_copy(update={"answer": ""}) for item in profile.clarifications],
                ambiguity_questions(profile),
            )
        except Exception as error:
            logger.error("Job draft %s failed: %s", work["id"], describe(error))
            self._finish(work, error="Draft generation failed. Edit the draft manually or request a new draft.")
        else:
            self._finish(work, profile=profile, source=suggestion.source)
        return True

    def _finish(self, work, *, profile=None, source=None, error=None):
        with self.database.connect(write=True) as connection:
            row = criteria_for(connection, work["opening_id"], work["id"])
            if row["generation_token"] != work["generation_token"]:
                return
            opening = one(connection, "SELECT state FROM openings WHERE id = ?", (row["opening_id"],))
            if opening["state"] == "terminated":
                self._finish_state(connection, row, "cancelled")
            elif opening["state"] == "paused":
                self._finish_state(connection, row, "queued")
            elif error:
                self._finish_state(connection, row, "failed", error=error)
            else:
                self._finish_state(connection, row, "generated", profile=profile, source=source)

    @staticmethod
    def _finish_state(connection, row, state, *, profile=None, source=None, error=None):
        edit_version = row["edit_version"] + int(profile is not None)
        connection.execute(
            """UPDATE criteria_versions SET generation_state = ?, generation_source = ?, generation_error = ?,
               generation_token = NULL, generation_lease_until = NULL, content = ?, edit_version = ?
               WHERE id = ?""",
            (state, source, error, encode(profile.model_dump()) if profile is not None else row["content"],
             edit_version, row["id"]),
        )
        audit(connection, row["opening_id"], "system:draft-worker", "criteria.generation_" + state,
              error or "Job profile generation updated",
              {"id": row["id"], "state": row["generation_state"], "edit_version": row["edit_version"]},
              {"id": row["id"], "state": state, "source": source, "edit_version": edit_version})
