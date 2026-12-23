import getpass
import hashlib
import json
import time

from .agents.mode import screening_plan
from . import blobs, usage
from .database import Database, WorkflowError, audit, encode, identifier, one, timestamp
from .email_records import versioned_email_is_current
from .profile_schema import approval_issues, profile_from_record
from .resume_duplicates import duplicate_blocks_progress, flag_exact


OPENING_ACTIONS = {
    "pause": ({"active"}, "paused"),
    "resume": ({"paused"}, "active"),
    "terminate": ({"draft", "active", "paused"}, "terminated"),
}
STAGE_TRANSITIONS = {
    "intake": {"parse_pending"},
    "parse_pending": {"parse_review", "ready_to_screen"},
    "parse_review": {"ready_to_screen"},
    "ready_to_screen": {"screening_review", "parse_review"},
    "screening_review": {"decision_recorded", "parse_review"},
    "decision_recorded": {"communication_complete", "parse_review"},
}


def opening_for(connection, opening_id, actor, role=None):
    # In a write block the opening row is locked until commit (PostgreSQL), so the version check that follows cannot
    # race another writer. SQLite's single-writer lock already guarantees that, so row_lock is empty there.
    result = one(
        connection,
        f"""SELECT o.* FROM openings o WHERE o.id = ? AND EXISTS (
               SELECT 1 FROM opening_staff s JOIN staff ON staff.id = s.staff_id AND staff.customer_id = o.customer_id
               WHERE s.opening_id = o.id AND s.staff_id = ? AND (? IS NULL OR s.role = ?)
           ){connection.row_lock}""",
        (opening_id, actor, role, role),
    )
    if role is not None:
        roles = connection.execute("SELECT COUNT(DISTINCT role) FROM opening_staff WHERE opening_id = ? AND staff_id = ?",
                                   (opening_id, actor)).fetchone()[0]
        if roles > 1:
            # Recruiter and hiring-manager approvals must come from different people. Refuse role-gated actions
            # for an account that holds both, including assignments made before this rule existed.
            raise WorkflowError(409, "This account holds both the recruiter and hiring manager roles on this opening. "
                                     "An operator must remove one before it can take role-specific actions.")
    return result


def lock_company(connection, opening_id, actor):
    """Lock the company of an opening the actor works on. Always before opening_for: company first, then opening, is the
    order the owner's admin actions use, so the two cannot deadlock on PostgreSQL. The internal company needs no lock."""
    company = one(connection, """SELECT c.id, c.internal FROM customers c JOIN openings o ON o.customer_id = c.id
                                 JOIN opening_staff s ON s.opening_id = o.id WHERE o.id = ? AND s.staff_id = ?""", (opening_id, actor))
    if not company["internal"]:
        connection.execute(f"SELECT id FROM customers WHERE id = ?{connection.row_lock}", (company["id"],)).fetchone()


def application_for(connection, opening_id, application_id):
    return one(connection, f"SELECT * FROM applications WHERE id = ? AND opening_id = ?{connection.row_lock}",
               (application_id, opening_id))


def latest_resume_revision(connection, application_id):
    return connection.execute(
        """SELECT revision, verified_at FROM resume_profile_versions WHERE application_id = ?
           ORDER BY revision DESC LIMIT 1""", (application_id,),
    ).fetchone()


def check_version(row, expected):
    if row["version"] != expected:
        raise WorkflowError(409, "This record changed. Refresh and try again.")


def check_opening_state(opening, allowed):
    if opening["state"] not in allowed:
        raise WorkflowError(409, f"Cannot perform this action while opening is {opening['state']}")


def apply_stage(connection, application, stage, actor, justification, *, completed_screening=False):
    re_screen = completed_screening and application["rescreen_required"] and stage == "screening_review"
    if stage not in STAGE_TRANSITIONS.get(application["stage"], set()) and not re_screen:
        raise WorkflowError(409, "Invalid candidate stage transition")
    rescreen_required = 0 if completed_screening else application["rescreen_required"]
    connection.execute("UPDATE applications SET stage = ?, version = version + 1, rescreen_required = ? WHERE id = ?",
                       (stage, rescreen_required, application["id"]))
    audit(connection, application["opening_id"], actor, "application.stage", justification,
          {"stage": application["stage"], "version": application["version"]},
          {"stage": stage, "version": application["version"] + 1, "rescreen_required": rescreen_required},
          application_id=application["id"])


def enqueue_task(connection, application, kind, payload, *, operation_id, criteria_id=None, communication_id=None):
    task_id = identifier()
    connection.execute(
        """INSERT INTO tasks (id, operation_id, opening_id, application_id, kind, payload, ready_at,
                              expected_stage, application_version, criteria_id, communication_id, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(operation_id) DO NOTHING""",
        (task_id, operation_id, application["opening_id"], application["id"], kind, encode(payload),
         time.time(), application["stage"], application["version"], criteria_id, communication_id, timestamp()),
    )
    existing = one(connection, "SELECT * FROM tasks WHERE operation_id = ?", (operation_id,))
    if any((
        existing["application_id"] != application["id"], existing["kind"] != kind,
        existing["application_version"] != application["version"], existing["criteria_id"] != criteria_id,
        existing["communication_id"] != communication_id, json.loads(existing["payload"]) != json.loads(encode(payload)),
    )):
        raise WorkflowError(409, "Operation identifier belongs to different work")
    return existing["id"]


def attach_document(connection, application, filename, contents, actor, justification, *, digest=None):
    document_id = identifier()
    application_id = application["id"]
    opening_id = application["opening_id"]
    checksum = digest or hashlib.sha256(contents).hexdigest()
    apply_stage(connection, application, "parse_pending", actor, justification)
    connection.execute(
        """INSERT INTO documents (id, application_id, filename, contents, created_at, digest)
           VALUES (?, ?, ?, ?, ?, ?)""",
        (document_id, application_id, filename, blobs.inline(connection, contents), timestamp(), checksum),
    )
    blobs.attach(connection, blobs.RESUMES, (document_id,), contents)
    audit(connection, opening_id, actor, "document.attached", justification, None,
          {"id": document_id, "filename": filename}, application_id=application_id)
    flag_exact(connection, application, checksum, actor)
    updated = application_for(connection, opening_id, application_id)
    task_id = enqueue_task(connection, updated, "parse_resume", {"document_id": document_id},
                           operation_id=f"parse:{document_id}")
    return document_id, task_id


def public_task(row):
    result = {key: row[key] for key in (
        "id", "application_id", "kind", "status", "attempts", "last_error", "updated_at",
        "dispatch_started_at", "criteria_id",
    )}
    if row["kind"] == "candidate_email":
        result["retryable"] = json.loads(row["result"] or "{}").get("retryable") is True
    return result


def change_task_status(connection, task, status, reason, *, actor="system:worker", ready_at=None,
                       result=None, reset_attempts=False):
    attempts = 0 if reset_attempts else task["attempts"]
    connection.execute(
        """UPDATE tasks SET status = ?, attempts = ?, ready_at = COALESCE(?, ready_at),
           lease_token = NULL, lease_until = NULL, updated_at = ?, last_error = ?, result = ?,
           dispatch_started_at = CASE WHEN ? = 'queued' THEN NULL ELSE dispatch_started_at END
           WHERE id = ?""",
        (status, attempts, ready_at, timestamp(), None if status == "succeeded" or reset_attempts else reason,
         encode(result) if result is not None else None, status, task["id"]),
    )
    audit(connection, task["opening_id"], actor, "task." + status, reason,
          {"status": task["status"], "attempts": task["attempts"]},
          {"status": status, "attempts": attempts}, application_id=task["application_id"])


def task_is_current(connection, task):
    application = application_for(connection, task["opening_id"], task["application_id"])
    opening = one(connection, "SELECT * FROM openings WHERE id = ?", (task["opening_id"],))
    if task["kind"] == "agent_run" and json.loads(task["payload"]).get("shadow"):
        # A shadow run only reads and stores a comparison, so it may outlive the screening it shadows. It stays
        # current while the approved criteria and the verified resume revision it was queued for do.
        resume = latest_resume_revision(connection, application["id"])
        return (task["criteria_id"] == opening["active_criteria_id"] and resume is not None
                and resume["verified_at"] is not None and resume["revision"] == json.loads(task["payload"]).get("profile_revision"))
    if application["stage"] != task["expected_stage"] or application["version"] != task["application_version"]:
        return False
    if task["criteria_id"] is not None and task["criteria_id"] != opening["active_criteria_id"]:
        return False
    if task["kind"] in {"screen_candidate", "agent_run"}:
        resume = latest_resume_revision(connection, application["id"])
        revision = json.loads(task["payload"]).get("profile_revision")
        return not duplicate_blocks_progress(connection, application) and (
            resume is not None and resume["verified_at"] is not None and resume["revision"] == revision
            and approved_screening_profile(connection, opening, task["criteria_id"]) is not None
        )
    if task["kind"] == "candidate_email":
        return (not duplicate_blocks_progress(connection, application)
                and versioned_email_is_current(connection, opening, application, task))
    if task["kind"] == "email":
        if application["stage"] != "decision_recorded" or duplicate_blocks_progress(connection, application):
            return False
        authorization = connection.execute(
            """SELECT 1 FROM communications c JOIN decisions d ON d.id = c.decision_id
               JOIN opening_staff approver ON approver.opening_id = ?
                   AND approver.staff_id = c.approved_by AND approver.role = 'recruiter'
               JOIN opening_staff reviewer ON reviewer.opening_id = ?
                   AND reviewer.staff_id = d.approved_by AND reviewer.role = 'recruiter'
               WHERE c.id = ? AND d.application_id = ? AND d.application_version = ?
                 AND d.criteria_id = ? AND c.recipient = ? COLLATE NOCASE
                 AND c.provider_reference IS NULL
                 AND d.id = (SELECT id FROM decisions WHERE application_id = ?
                             ORDER BY approved_at DESC, rowid DESC LIMIT 1)""",
            (opening["id"], opening["id"], task["communication_id"], application["id"],
             application["version"], opening["active_criteria_id"], application["email"], application["id"]),
        ).fetchone()
        return task["criteria_id"] is not None and authorization is not None
    return True


def approved_screening_profile(connection, opening, criteria_id):
    if criteria_id is None or criteria_id != opening["active_criteria_id"]:
        return None
    row = connection.execute(
        "SELECT content FROM criteria_versions WHERE id = ? AND opening_id = ? AND approved_at IS NOT NULL",
        (criteria_id, opening["id"]),
    ).fetchone()
    if row is None:
        return None
    profile, legacy = profile_from_record(row["content"])
    return None if legacy or approval_issues(profile) else profile


def screening_operation(application, revision, criteria_id):
    return f"screen:{application['id']}:{application['version']}:{revision}:{criteria_id}"


def start_screening(connection, opening, application, criteria_id, expected_version, actor, justification):
    """Queue the screening of a verified resume. A recruiter's request and the orchestrator share these checks; the
    caller has already established that ``actor`` may do this."""
    opening_id, application_id = opening["id"], application["id"]
    profile = approved_screening_profile(connection, opening, criteria_id)
    if profile is None:
        raise WorkflowError(409, "Screening requires the current approved profile with valid criteria and weights.")
    check_opening_state(opening, {"active"})
    check_version(application, expected_version)
    if duplicate_blocks_progress(connection, application):
        raise WorkflowError(409, "Resolve the duplicate review before queueing screening for this application.")
    if application["stage"] != "ready_to_screen" and not (
        application["rescreen_required"] and application["stage"] in {"screening_review", "decision_recorded"}
    ):
        raise WorkflowError(409, "This application is not ready for screening.")
    resume = latest_resume_revision(connection, application_id)
    if resume is None or resume["verified_at"] is None:
        raise WorkflowError(409, "Verify the current resume profile before queueing screening.")
    revision = resume["revision"]
    operation = screening_operation(application, revision, criteria_id)
    existing = connection.execute("SELECT * FROM tasks WHERE operation_id = ?", (operation,)).fetchone()
    if existing is not None and existing["status"] == "failed" and task_is_current(connection, existing):
        # Asking again for a screening that failed runs it again, instead of accepting the request and doing nothing.
        change_task_status(connection, existing, "queued", justification, actor=actor, ready_at=time.time(), reset_attempts=True)
        return existing["id"]
    if existing is None:
        usage.check_can_screen(connection, opening, application_id)
    plan = screening_plan()
    payload = {"criteria_id": criteria_id, "profile": profile.model_dump(), "profile_revision": revision}
    task_id = enqueue_task(connection, application, plan.kind, payload,
                           criteria_id=criteria_id, operation_id=operation)
    if plan.shadow and existing is None:
        # Shadow mode: the screening agent also reads this candidate. Its result is stored, never recommended.
        enqueue_task(connection, application, "agent_run", payload | {"shadow": True},
                     criteria_id=criteria_id, operation_id="shadow:" + operation)
    if existing is None:
        audit(connection, opening_id, actor, "screening.queued", justification, None,
              {"task_id": task_id, "criteria_id": criteria_id, "application_version": expected_version,
               "profile_revision": revision},
              application_id=application_id)
    return task_id


def team(connection, opening_id):
    """Who works on the opening, and who hasn't used their invitation yet."""
    return [{"id": row["id"], "name": row["name"] or row["username"], "username": row["username"], "role": row["role"],
             "invite": None if row["last_sign_in_at"] or row["expires_at"] is None else "waiting" if row["expires_at"] > time.time() else "expired"}
            for row in connection.execute("""SELECT s.id, s.name, s.username, s.last_sign_in_at, t.role, l.expires_at FROM opening_staff t
                                             JOIN staff s ON s.id = t.staff_id LEFT JOIN staff_setup_links l ON l.staff_id = s.id
                                             WHERE t.opening_id = ? AND s.disabled_at IS NULL ORDER BY t.role DESC, s.username""", (opening_id,))]


class Workflow:
    def __init__(self, database: Database):
        self.database = database

    def create_opening(self, actor, title, justification):
        opening_id = identifier()
        with self.database.connect(write=True) as connection:
            # The company row is locked, so two openings created at once cannot both start as its trial.
            customer = connection.execute(f"""SELECT * FROM customers WHERE id = (SELECT customer_id FROM staff WHERE id = ?)
                                              {connection.row_lock}""", (actor,)).fetchone()
            if customer is None:
                raise WorkflowError(403, "The owner account can't create openings. Use a staff account.")
            connection.execute("""INSERT INTO openings (id, title, candidate_access_mode, created_at, customer_id)
                                  VALUES (?, ?, 'email_code', ?, ?)""", (opening_id, title, timestamp(), customer["id"]))
            usage.start_offer(connection, opening_id, customer)
            connection.execute("INSERT INTO opening_staff VALUES (?, ?, 'recruiter')", (opening_id, actor))
            from .plans import TEMPLATES, insert_plan  # plans imports this module
            insert_plan(connection, opening_id, "current", TEMPLATES["current"][1], actor,
                        "Default hiring plan for a new opening", approved=True)
            audit(connection, opening_id, actor, "opening.created", justification, None,
                  {"title": title, "state": "draft", "version": 1})
        return self.opening(actor, opening_id)

    def grant_role(self, opening_id, username, role, justification, *, actor=None, record=None):
        """``record(connection, opening, staff)`` lets the admin screens log the change in the same transaction."""
        if role not in {"recruiter", "hiring_manager"}:
            raise WorkflowError(400, "Invalid opening role")
        if not justification.strip():
            raise WorkflowError(400, "A reason for the role assignment is required")
        with self.database.connect(write=True) as connection:
            opening = one(connection, "SELECT * FROM openings WHERE id = ?", (opening_id,))
            staff = one(connection, "SELECT * FROM staff WHERE username = ? AND customer_id = ?", (username, opening["customer_id"]))
            if self.give_role(connection, opening, staff, role, justification, actor) and record:
                record(connection, opening, staff)

    @staticmethod
    def give_role(connection, opening, staff, role, justification, actor=None):
        """Give someone of the opening's company a role on it. False when they already have it."""
        conflicting = connection.execute(
            "SELECT role FROM opening_staff WHERE opening_id = ? AND staff_id = ? AND role <> ?",
            (opening["id"], staff["id"], role),
        ).fetchone()
        if conflicting:
            raise WorkflowError(409, f"{staff['username']} is already the {conflicting['role'].replace('_', ' ')} on this "
                                     "opening. Recruiter and hiring manager must be different people.")
        changed = connection.execute("INSERT INTO opening_staff VALUES (?, ?, ?) ON CONFLICT DO NOTHING", (opening["id"], staff["id"], role))
        if changed.rowcount:
            audit(connection, opening["id"], actor or f"operator:{getpass.getuser()}", "opening.role_granted", justification,
                  None, {"staff_id": staff["id"], "role": role})
        return bool(changed.rowcount)

    def revoke_role(self, opening_id, username, role, justification, *, actor=None, record=None):
        if not justification.strip():
            raise WorkflowError(400, "A reason for the role removal is required")
        with self.database.connect(write=True) as connection:
            opening = one(connection, "SELECT * FROM openings WHERE id = ?", (opening_id,))
            staff = one(connection, "SELECT * FROM staff WHERE username = ?", (username,))
            removed = connection.execute("DELETE FROM opening_staff WHERE opening_id = ? AND staff_id = ? AND role = ?",
                                         (opening_id, staff["id"], role))
            if not removed.rowcount:
                raise WorkflowError(404, "That role assignment does not exist")
            audit(connection, opening_id, actor or f"operator:{getpass.getuser()}", "opening.role_revoked", justification,
                  {"staff_id": staff["id"], "role": role}, None)
            if record:
                record(connection, opening, staff)

    def list_openings(self, actor):
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                """SELECT * FROM openings o WHERE EXISTS (
                       SELECT 1 FROM opening_staff WHERE opening_id = o.id AND staff_id = ?
                   ) ORDER BY o.title, o.id""", (actor,),
            )]

    def opening(self, actor, opening_id):
        with self.database.connect() as connection:
            opening = dict(opening_for(connection, opening_id, actor))
            opening["roles"] = [row["role"] for row in connection.execute(
                "SELECT role FROM opening_staff WHERE opening_id = ? AND staff_id = ? ORDER BY role",
                (opening_id, actor),
            )]
            opening["stage_counts"] = {row["stage"]: row["count"] for row in connection.execute(
                "SELECT stage, COUNT(*) AS count FROM applications WHERE opening_id = ? GROUP BY stage",
                (opening_id,),
            )}
            from .plans import plan_rounds, public_round
            opening["rounds"] = [public_round(row) for row in plan_rounds(connection, opening["active_plan_id"])]
            opening.update(self._lifetime(connection, opening))
            opening["usage"] = usage.for_customer(connection, opening)
            opening["team"] = team(connection, opening_id)
            opening["tasks"] = [public_task(row) for row in connection.execute(
                """SELECT * FROM tasks WHERE opening_id = ? AND status IN ('queued', 'running', 'failed', 'reconcile')
                   ORDER BY updated_at DESC, id""", (opening_id,),
            )]
            return opening

    @staticmethod
    def _lifetime(connection, opening):
        """How long the opening has been open and, once it has ended, when its identity images will be deleted."""
        from datetime import datetime, timedelta, timezone
        from .identity import RETENTION_DAYS
        now = datetime.now(timezone.utc)
        started = datetime.fromisoformat(opening["created_at"]) if opening.get("created_at") else None
        ended = None
        if opening["state"] in {"terminated", "closed"}:
            ended = opening.get("closed_at") or (connection.execute(
                "SELECT MAX(occurred_at) FROM audit_events WHERE opening_id = ? AND action = 'opening.terminate'",
                (opening["id"],)).fetchone()[0])
        images = connection.execute("""SELECT COUNT(*) FROM identity_captures c JOIN assessment_sessions s ON s.id = c.session_id
            WHERE s.opening_id = ?""", (opening["id"],)).fetchone()[0]
        end = datetime.fromisoformat(ended) if ended else None
        return {"open_days": ((end or now) - started).days if started else None, "ended_at": ended, "identity_images": images,
                "identity_images_expire_at": (end + timedelta(days=RETENTION_DAYS)).isoformat() if end and images else None}

    def change_opening(self, actor, opening_id, action, expected_version, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_version(opening, expected_version)
            allowed, state = OPENING_ACTIONS[action]
            check_opening_state(opening, allowed)
            if action == "resume" and usage.on_hold(connection, opening_id):
                raise WorkflowError(409, "Your account manager paused this opening. Contact them to resume it.")
            connection.execute("UPDATE openings SET state = ?, version = version + 1 WHERE id = ?",
                               (state, opening_id))
            audit(connection, opening_id, actor, "opening." + action, justification,
                  {"state": opening["state"], "version": opening["version"]},
                  {"state": state, "version": opening["version"] + 1})
            if action == "terminate":
                for task in connection.execute(
                    """SELECT * FROM tasks WHERE opening_id = ? AND (
                           status = 'queued' OR (status = 'running' AND kind IN ('email', 'candidate_email')
                           AND dispatch_started_at IS NULL)
                       )""", (opening_id,),
                ).fetchall():
                    change_task_status(connection, task, "cancelled", "Opening terminated", actor=actor)
                pending_drafts = connection.execute(
                    """SELECT id, generation_state FROM criteria_versions WHERE opening_id = ?
                       AND generation_state IN ('queued', 'running')""", (opening_id,),
                ).fetchall()
                for draft in pending_drafts:
                    connection.execute(
                        """UPDATE criteria_versions SET generation_state = 'cancelled', generation_token = NULL,
                           generation_lease_until = NULL WHERE id = ?""", (draft["id"],),
                    )
                    audit(connection, opening_id, actor, "criteria.generation_cancelled", "Opening terminated",
                          dict(draft), {"id": draft["id"], "generation_state": "cancelled"})
        return self.opening(actor, opening_id)

    def queue_screening(self, actor, opening_id, application_id, criteria_id, expected_version, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            application = application_for(connection, opening_id, application_id)
            task_id = start_screening(connection, opening, application, criteria_id, expected_version, actor, justification)
            return public_task(one(connection, "SELECT * FROM tasks WHERE id = ?", (task_id,)))

    def add_application(self, actor, opening_id, name, email, justification):
        application_id = identifier()
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"draft", "active"})
            connection.execute("INSERT INTO applications (id, opening_id, name, email) VALUES (?, ?, ?, ?)",
                               (application_id, opening_id, name, email))
            audit(connection, opening_id, actor, "application.created", justification, None,
                  {"id": application_id, "stage": "intake", "version": 1}, application_id=application_id)
        return self.application(actor, opening_id, application_id)

    def list_applications(self, actor, opening_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            return [dict(row) for row in connection.execute(
                "SELECT * FROM applications WHERE opening_id = ? ORDER BY name, id", (opening_id,),
            )]

    def application(self, actor, opening_id, application_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            result = dict(application_for(connection, opening_id, application_id))
            details = {
                "documents": "SELECT id, filename, created_at FROM documents WHERE application_id = ?",
                "decisions": """SELECT id, disposition, approved_by, approved_at, justification FROM decisions
                                WHERE application_id = ? ORDER BY approved_at DESC, rowid DESC LIMIT 20""",
                "tasks": "SELECT * FROM tasks WHERE application_id = ? ORDER BY updated_at DESC, id",
            }
            for key, sql in details.items():
                transform = public_task if key == "tasks" else dict
                result[key] = [transform(row) for row in connection.execute(sql, (application_id,))]
            return result

    def attach_resume(self, actor, opening_id, application_id, filename, contents, expected_version, justification):
        with self.database.connect(write=True) as connection:
            lock_company(connection, opening_id, actor)
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"draft", "active"})
            application = application_for(connection, opening_id, application_id)
            check_version(application, expected_version)
            usage.resumes_left(connection, opening)
            attach_document(connection, application, filename, contents, actor, justification)
        return self.application(actor, opening_id, application_id)

    def resume(self, actor, opening_id, application_id, document_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            application_for(connection, opening_id, application_id)
            document = one(connection, "SELECT * FROM documents WHERE id = ? AND application_id = ?",
                           (document_id, application_id))
            return dict(document) | {"contents": blobs.read(connection, blobs.RESUMES, document)}

    def history(self, actor, opening_id, before=None):
        """The newest 100 events, or the 100 just before event `before`."""
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            rows = connection.execute(
                """SELECT audit_events.*, COALESCE(staff.username, audit_events.actor) AS reviewer
                   FROM audit_events LEFT JOIN staff ON staff.id = audit_events.actor
                   WHERE opening_id = ?""" + (" AND audit_events.id < ?" if before else "") + """
                   ORDER BY audit_events.id DESC LIMIT 100""", (opening_id, before) if before else (opening_id,),
            )
            return [dict(row) | {
                "previous_value": json.loads(row["previous_value"]), "updated_value": json.loads(row["updated_value"]),
            } for row in rows]

    def retry(self, actor, opening_id, task_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            task = one(connection, "SELECT * FROM tasks WHERE id = ? AND opening_id = ?", (task_id, opening_id))
            check_opening_state(opening, {"active", "draft"} if task["kind"] == "parse_resume" else {"active"})
            if task["status"] != "failed" or not task_is_current(connection, task):
                raise WorkflowError(409, "Only a current task with a known failure can be retried")
            if task["kind"] == "candidate_email" and not json.loads(task["result"] or "{}").get("retryable"):
                raise WorkflowError(409, "Edit and reapprove this email before another send.")
            change_task_status(connection, task, "queued", justification, actor=actor,
                               ready_at=time.time(), reset_attempts=True)
            return public_task(one(connection, "SELECT * FROM tasks WHERE id = ?", (task_id,)))
