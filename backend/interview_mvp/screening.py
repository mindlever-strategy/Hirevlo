import json

from .database import WorkflowError, audit, encode, identifier, one, timestamp
from .profile_schema import JobProfile
from .resume_duplicates import duplicate_blocks_progress
from .resume_profile import ResumeProfile
from .screening_rules import hidden_details, local_evaluate, screening_criteria, screening_evidence, scored_result
from .workflow import application_for, apply_stage, check_opening_state, check_version, latest_resume_revision, opening_for


def screening_inputs(database, work):
    """What a screening of this task is made from: criteria, evidence, policy and whether the policy was approved."""
    with database.connect() as connection:
        evidence_row = one(connection, """
            SELECT r.* FROM resume_profile_versions r JOIN applications a ON a.id = r.application_id
            WHERE r.application_id = ? AND a.opening_id = ? AND r.revision = ? AND r.verified_at IS NOT NULL
        """, (work.application_id, work.opening_id, work.payload["profile_revision"]))
        approved = one(connection, """
            SELECT content FROM criteria_versions WHERE id = ? AND opening_id = ? AND approved_at IS NOT NULL
        """, (work.payload["criteria_id"], work.opening_id))
    snapshot = JobProfile.model_validate(work.payload["profile"])
    draft = ResumeProfile.model_validate_json(evidence_row["content"])
    criteria = screening_criteria(snapshot)
    sources = screening_evidence(draft, evidence_row["document_id"], evidence_row["revision"])
    return criteria, sources, snapshot.screening_policy, "screening_policy" in json.loads(approved["content"])


def run_screening(database, work, evaluate):
    criteria, sources, policy, approved_policy = screening_inputs(database, work)
    # An empty source set is a valid case with zero coverage, not a model job.
    evaluation = evaluate(criteria, sources) if sources else local_evaluate(criteria, sources)
    return scored_result(criteria, sources, evaluation, policy, approved_policy=approved_policy)


def persist_screening(connection, task, application, result):
    result_id = identifier()
    revision = json.loads(task["payload"])["profile_revision"]
    connection.execute(
        """INSERT INTO screening_results
              (id, task_id, application_id, criteria_id, profile_revision, review_version,
               recommendation, score, coverage, result, created_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (result_id, task["id"], application["id"], task["criteria_id"], revision, application["version"] + 1,
         result.recommendation, result.score, result.coverage, encode(result.model_dump()), timestamp()),
    )
    audit(connection, task["opening_id"], "system:screening-worker", "screening.recommended",
          "Calculated screening from the approved job version and verified resume", None,
          {"result_id": result_id, "criteria_id": task["criteria_id"], "profile_revision": revision,
           "recommendation": result.recommendation, "score": result.score, "coverage": result.coverage},
          application_id=application["id"])


def latest_result(connection, application_id):
    return connection.execute(
        "SELECT * FROM screening_results WHERE application_id = ? ORDER BY rowid DESC LIMIT 1", (application_id,),
    ).fetchone()


def latest_decision(connection, application_id):
    return connection.execute(
        "SELECT * FROM decisions WHERE application_id = ? ORDER BY rowid DESC LIMIT 1", (application_id,),
    ).fetchone()


def is_reviewable(connection, opening, application, result):
    profile = latest_resume_revision(connection, application["id"])
    return (
        result is not None and profile is not None and profile["verified_at"] is not None
        and result["profile_revision"] == profile["revision"]
        and result["criteria_id"] == opening["active_criteria_id"]
        and result["review_version"] == application["version"] and application["stage"] == "screening_review"
        and not application["rescreen_required"] and not duplicate_blocks_progress(connection, application)
    )


class ScreeningReview:
    def __init__(self, database):
        self.database = database

    def queue(self, actor, opening_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            rows = connection.execute("""
                SELECT a.id AS application_id, a.name, a.stage, a.rescreen_required,
                       t.status AS task_status, t.last_error, r.recommendation, r.score, r.coverage, r.result,
                       r.id AS result_id, d.disposition, d.screening_result_id
                FROM applications a
                LEFT JOIN tasks t ON t.id = (
                    SELECT id FROM tasks WHERE application_id = a.id
                      AND (kind = 'screen_candidate' OR (kind = 'agent_run' AND operation_id LIKE 'screen:%'))
                    ORDER BY rowid DESC LIMIT 1
                )
                LEFT JOIN screening_results r ON r.id = (
                    SELECT id FROM screening_results WHERE application_id = a.id ORDER BY rowid DESC LIMIT 1
                )
                LEFT JOIN decisions d ON d.id = (
                    SELECT id FROM decisions WHERE application_id = a.id ORDER BY rowid DESC LIMIT 1
                )
                WHERE a.opening_id = ? AND (t.id IS NOT NULL OR a.rescreen_required = 1)
                ORDER BY CASE WHEN t.status = 'failed' THEN 0 WHEN a.rescreen_required = 1 THEN 1
                              WHEN a.stage = 'screening_review' THEN 2 ELSE 3 END, a.name, a.id
            """, (opening_id,))
            return [self._queue_row(dict(row)) for row in rows]

    @staticmethod
    def _queue_row(row):
        content = json.loads(row.pop("result") or "{}")
        return row | {"review": content.get("review"), "open_points": content.get("open_points", []),
                      "rules": content.get("rules", 1) if content else None}

    def detail(self, actor, opening_id, application_id):
        with self.database.connect() as connection:
            opening = opening_for(connection, opening_id, actor)
            application = application_for(connection, opening_id, application_id)
            result = latest_result(connection, application_id)
            decision = latest_decision(connection, application_id)
            reviewer = None
            if decision is not None:
                reviewer = one(connection, "SELECT username FROM staff WHERE id = ?", (decision["approved_by"],))["username"]
            resume = result and connection.execute(
                "SELECT content FROM resume_profile_versions WHERE application_id = ? AND revision = ?",
                (application_id, result["profile_revision"])).fetchone()
            return {
                "result": dict(result) | {"result": json.loads(result["result"])} if result else None,
                "hidden_details": hidden_details(ResumeProfile.model_validate_json(resume["content"])) if resume else [],
                "decision": dict(decision) | {"reviewer": reviewer} if decision else None,
                "reviewable": opening["state"] == "active" and is_reviewable(connection, opening, application, result),
            }

    def decide(self, actor, opening_id, application_id, result_id, expected_version, action, disposition, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            application = application_for(connection, opening_id, application_id)
            check_version(application, expected_version)
            result = latest_result(connection, application_id)
            if result is None or result["id"] != result_id or not is_reviewable(connection, opening, application, result):
                raise WorkflowError(409, "This recommendation is stale or awaiting review prerequisites. Refresh or re-screen the candidate.")
            recommended = result["recommendation"]
            if action == "approve" and recommended in {"shortlist", "reject"} and disposition is None:
                final = recommended
            elif action == "clarify" and disposition is None:
                final = "clarification"
            elif action == "override" and disposition in {"shortlist", "reject"} and disposition != recommended:
                final = disposition
            else:
                raise WorkflowError(422, "Choose a valid disposition for this review action.")
            decision_id = identifier()
            connection.execute(
                """INSERT INTO decisions (id, application_id, criteria_id, application_version, disposition,
                   approved_by, approved_at, justification, screening_result_id, review_action)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (decision_id, application_id, result["criteria_id"], expected_version + 1, final, actor,
                 timestamp(), justification, result_id, action),
            )
            audit(connection, opening_id, actor, "screening." + action, justification,
                  {"recommendation": recommended, "result_id": result_id},
                  {"decision_id": decision_id, "disposition": final, "criteria_id": result["criteria_id"]},
                  application_id=application_id)
            apply_stage(connection, application, "decision_recorded", actor, justification)
        return self.detail(actor, opening_id, application_id)

    def reopen(self, actor, opening_id, application_id, expected_version, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            application = application_for(connection, opening_id, application_id)
            check_version(application, expected_version)
            decision = latest_decision(connection, application_id)
            if application["stage"] != "screening_review" and not (
                application["stage"] == "decision_recorded" and decision and decision["disposition"] == "clarification"
            ):
                raise WorkflowError(409, "Only pending screening reviews and clarification cases can reopen the resume.")
            apply_stage(connection, application, "parse_review", actor, justification)
