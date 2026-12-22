"""Read-only operator report for workflow exceptions created before the readiness fixes."""

import json
from pathlib import Path

from .assessment_analysis import _comparison
from .database import Database, WorkflowError
from .identity import require_interview_confirmation
from .plans import active_rounds, latest_voice_version, progress, reached
from .rounds import require_completed_round, scorecard_areas


def workflow_exceptions(database):
    """Report on a Database, or on the SQLite file at a path. Read-only: nothing here writes."""
    database = database if isinstance(database, Database) else Database(Path(database))
    if database.dialect == "sqlite" and not database.path.exists():
        raise WorkflowError(404, "Database file not found")
    schema = database.schema_version()
    with database.connect() as connection:
        connection.make_read_only()
        return _report(connection, schema)


def _report(connection, schema):
    if schema < 15:
        raise WorkflowError(409, "The workflow report requires schema 15 or later. Migrate a backup first.")
    findings = {"incomplete_advances": [], "retired_sessions": [], "stale_approvals": [], "booking_exceptions": []}
    for opening in connection.execute("SELECT * FROM openings"):
        rounds = active_rounds(connection, opening)
        members = {}
        for round_ in rounds:
            if round_["kind"] != "async_voice":
                continue
            comparison = _comparison(connection, opening, round_["id"], members=members)
            if comparison["approved"] and not comparison["approved"]["snapshot_current"]:
                findings["stale_approvals"].append({"opening_id": opening["id"], "round_id": round_["id"],
                                                   "approval_id": comparison["approved"]["id"]})
        for application in connection.execute("SELECT * FROM applications WHERE opening_id = ?", (opening["id"],)):
            where = progress(connection, opening, application, rounds=rounds, members=members)
            for decision in connection.execute("""SELECT d.*, r.kind, r.plan_id FROM round_decisions d
                JOIN hiring_rounds r ON r.id = d.round_id WHERE d.application_id = ? AND d.outcome = 'advance'""", (application["id"],)):
                round_ = next((row for row in rounds if row["id"] == decision["round_id"]), None)
                if round_ is None:
                    continue
                try:
                    require_completed_round(connection, application, round_)
                    if round_["kind"] == "live_interview":
                        areas = scorecard_areas(connection, round_["id"])
                        scores = json.loads(decision["scorecard"]) if decision["scorecard"] else {}
                        if areas is not None and (set(scores) != set(areas) or
                                any(isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5 for value in scores.values())):
                            raise WorkflowError(409, "Required interview scorecard is incomplete.")
                        require_interview_confirmation(connection, opening, application["id"], round_)
                except WorkflowError as error:
                    findings["incomplete_advances"].append({"application_id": application["id"], "decision_id": decision["id"],
                                                            "round_id": decision["round_id"], "reason": str(error)})
            for kind, query in (
                ("voice", """SELECT s.id, s.assessment_id, v.round_id, r.plan_id, v.criteria_id FROM assessment_sessions s
                            JOIN assessment_versions v ON v.id = s.assessment_id JOIN hiring_rounds r ON r.id = v.round_id
                            WHERE s.application_id = ?"""),
                ("assessment", """SELECT s.id, s.round_id, r.plan_id, NULL AS criteria_id FROM round_sessions s
                                 JOIN hiring_rounds r ON r.id = s.round_id WHERE s.application_id = ?"""),
                ("booking", """SELECT s.id, s.round_id, r.plan_id, NULL AS criteria_id FROM interview_bookings s
                              JOIN hiring_rounds r ON r.id = s.round_id WHERE s.application_id = ?"""),
            ):
                for session in connection.execute(query, (application["id"],)):
                    retired = session["plan_id"] != opening["active_plan_id"] or (
                        session["criteria_id"] is not None and session["criteria_id"] != opening["active_criteria_id"])
                    if kind == "voice" and not retired:
                        version = latest_voice_version(connection, opening, session["round_id"], published=True)
                        retired = version is None or version["id"] != session["assessment_id"]
                    if retired:
                        findings["retired_sessions"].append({"application_id": application["id"], "session_id": session["id"],
                                                            "round_id": session["round_id"], "kind": kind})
            for booking in connection.execute("SELECT * FROM interview_bookings WHERE application_id = ? AND slot_id IS NOT NULL",
                                              (application["id"],)):
                if not reached(where, booking["round_id"]) or where["blocked_by_round_id"]:
                    findings["booking_exceptions"].append({"application_id": application["id"], "booking_id": booking["id"],
                                                           "round_id": booking["round_id"], "slot_id": booking["slot_id"],
                                                           "reason": "Reapproval required" if where["blocked_by_round_id"] else "Round no longer reached"})
    return {"schema": schema, "counts": {key: len(value) for key, value in findings.items()}, "findings": findings}
