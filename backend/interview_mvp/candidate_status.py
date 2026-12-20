"""Candidate-facing status, limited to their own verified application."""

from datetime import datetime, timezone

from .plans import active_rounds, progress


def _iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat() if epoch else None


def _task(connection, round_id, application_id):
    """The open voice or written task for a round, if any: when it closes and whether it was submitted."""
    row = connection.execute("""SELECT s.expires_at, s.submitted_at FROM assessment_sessions s
        JOIN assessment_versions v ON v.id = s.assessment_id WHERE s.application_id = ? AND v.round_id = ?
        ORDER BY s.rowid DESC LIMIT 1""", (application_id, round_id)).fetchone()
    return row or connection.execute("""SELECT expires_at, submitted_at FROM round_sessions WHERE application_id = ? AND round_id = ?
        ORDER BY rowid DESC LIMIT 1""", (application_id, round_id)).fetchone()


def status_for(connection, opening, application):
    """What the candidate may see: their next step, its deadline, what was received and any interview time.

    Scores, rubrics, reviewer notes and other candidates are never included. Times are UTC with an explicit offset
    so the page can show them in the candidate's own time zone.
    """
    where = progress(connection, opening, application)
    rounds = active_rounds(connection, opening)
    names = {row["id"]: row["name"] for row in rounds}
    action = names.get(where["current_round_id"])
    final = connection.execute("SELECT outcome FROM final_hiring_decisions WHERE application_id = ? ORDER BY rowid DESC LIMIT 1",
                               (application["id"],)).fetchone()
    if final and final["outcome"] == "withdraw":
        action = "Application withdrawn"
    elif final and final["outcome"] in {"hire", "reject", "hold"}:
        action = "Recruiting team will contact you"
    elif final and final["outcome"] in {"additional_interview", "reassessment"}:
        action = "Additional step arranged by the recruiting team"
    elif opening["state"] != "active" or where["blocked_by_round_id"]:
        action = "Recruiting team review"
    elif not action or where["outcome"] == "rejected":
        action = "Recruiting team will contact you"

    deadline = None
    receipts = []
    appointment = None
    for row in rounds:
        task = _task(connection, row["id"], application["id"]) if row["kind"] != "live_interview" else None
        if task and task["submitted_at"]:
            receipts.append({"round": row["name"], "submitted_at": task["submitted_at"]})
        elif task and row["id"] == where["current_round_id"] and task["expires_at"]:
            deadline = {"round": row["name"], "due_at": _iso(task["expires_at"])}
        if row["kind"] == "live_interview":
            booking = connection.execute("""SELECT b.hold_until, s.starts_at, s.minutes FROM interview_bookings b
                JOIN interview_slots s ON s.id = b.slot_id WHERE b.application_id = ? AND b.round_id = ?
                AND b.slot_id IS NOT NULL AND s.cancelled_at IS NULL""", (application["id"], row["id"])).fetchone()
            if booking:
                appointment = {"round": row["name"], "starts_at": booking["starts_at"], "minutes": booking["minutes"],
                               "confirmed": booking["hold_until"] is None}
    return {"current_action": action, "support_email": opening["support_email"], "time_zone": "UTC",
            "next_deadline": deadline, "receipts": receipts, "appointment": appointment}
