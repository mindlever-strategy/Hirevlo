"""Workflow event drafts use the same approval, delivery and reconciliation as other email."""

import json

from .database import audit, encode, identifier, timestamp
from .email_records import decision_for
from .email_provider import mailbox


REMINDER = ("Recruiting task reminder",
            "Your recruiting task is still pending. Use your current invitation or contact recruiting for help.")


def draft_notice(connection, opening, application, kind, reference, subject, body, *,
                 event_key=None, recipient=None, context=None, actor=None):
    recipient = mailbox(recipient or application["email"] or "")
    if not recipient:
        return None
    if actor is None:
        recruiter = connection.execute("SELECT staff_id FROM opening_staff WHERE opening_id=? AND role='recruiter' ORDER BY staff_id",
                                       (opening["id"],)).fetchone()
        if recruiter is None:
            return None
        actor = recruiter["staff_id"]
    key = event_key or f"{kind}:{reference}:{recipient}"
    existing = connection.execute("SELECT id FROM email_messages WHERE notice_key=?", (key,)).fetchone()
    if existing:
        return existing["id"]
    decision = decision_for(connection, application["id"])
    message_id = identifier()
    connection.execute("""INSERT INTO email_messages (id, application_id, decision_id, template, thread_token, created_by, created_at,
        notice_key, notice_kind, notice_ref, notice_recipient, notice_context) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (message_id, application["id"], decision["id"] if decision else None, kind, identifier(), actor, timestamp(),
         key, kind, reference, recipient, encode(context or {})))
    from .candidate_email import CandidateEmail
    CandidateEmail._write_version(connection, message_id, 1, recipient, subject[:200], body, actor)
    audit(connection, opening["id"], actor, "email.workflow_notice_drafted", "Prepared workflow notification for recruiter review",
          None, {"message_id": message_id, "kind": kind, "reference": reference}, application_id=application["id"])
    return message_id


def notice_current(connection, opening, application, message):
    kind, reference = message["notice_kind"], message["notice_ref"]
    context = json.loads(message["notice_context"] or "{}")
    recipient = message["notice_recipient"]
    staff_id = context.get("staff_id")
    if staff_id:
        assignment = connection.execute("SELECT email FROM interview_assignments WHERE round_id=? AND staff_id=?",
                                        (context.get("round_id"), staff_id)).fetchone()
        if not assignment or assignment["email"].casefold() != recipient.casefold():
            return False
    elif not application["email"] or application["email"].casefold() != recipient.casefold():
        return False
    if kind == "final_outcome":
        from .final_review import latest_decision, review_evidence
        decision = latest_decision(connection, application["id"])
        return bool(decision and decision["id"] == reference
                    and decision["snapshot"] == review_evidence(connection, opening, application)["snapshot"])
    if kind == "status_link":
        link = connection.execute("SELECT * FROM candidate_status_links WHERE id=? AND application_id=?",
                                  (reference, application["id"])).fetchone()
        import time
        return bool(link and link["expires_at"] > time.time() and link["token_digest"] == context.get("digest"))
    if kind.startswith("booking_"):
        booking = connection.execute("SELECT * FROM interview_bookings WHERE id=? AND application_id=?",
                                     (reference, application["id"])).fetchone()
        if not booking or booking["revision"] != context.get("revision"):
            return False
        if kind == "booking_pending":
            return bool(booking["slot_id"] and booking["hold_until"])
        if kind == "booking_confirmed":
            return bool(booking["slot_id"] and booking["hold_until"] is None)
        return booking["slot_id"] is None
    if kind in {"assessment_receipt", "round_receipt", "assessment_reminder", "round_reminder"}:
        table = "assessment_sessions" if kind.startswith("assessment") else "round_sessions"
        session = connection.execute(f"SELECT * FROM {table} WHERE id=? AND application_id=?", (reference, application["id"])).fetchone()
        if session is None:
            return False
        if kind.endswith("receipt"):
            return bool(session["submitted_at"] == context.get("submitted_at") and session["submitted_at"])
        from .plans import progress, is_current
        import time
        return bool(not session["submitted_at"] and session["expires_at"] > time.time()
                    and is_current(progress(connection, opening, application), context["round_id"]))
    return False


def receipt(connection, opening, application, kind, session_id, submitted_at, role_name):
    return draft_notice(connection, opening, application, f"{kind}_receipt", session_id,
                        "Assessment received", f"Thank you. Your {role_name} submission was received. The recruiting team will review it.",
                        context={"submitted_at": submitted_at})


def booking_notice(connection, opening, application, booking, kind, detail):
    reference = booking["id"]
    revision = booking["revision"]
    recipients = [(None, application["email"])]
    recipients += [(row["staff_id"], row["email"]) for row in connection.execute(
        "SELECT staff_id,email FROM interview_assignments WHERE round_id=?", (booking["round_id"],))]
    for staff_id, recipient in recipients:
        if recipient:
            draft_notice(connection, opening, application, "booking_" + kind, reference,
                         "Interview booking update", detail, recipient=recipient,
                         event_key=f"booking:{reference}:{revision}:{kind}:{staff_id or 'candidate'}",
                         context={"revision": revision, "staff_id": staff_id, "round_id": booking["round_id"]})


def reminder(database, actor, opening_id, application_id, kind, session_id, justification):
    from .database import WorkflowError, one
    from .plans import progress, is_current
    from .workflow import opening_for, application_for, check_opening_state
    import time
    with database.connect(write=True) as connection:
        opening = opening_for(connection, opening_id, actor, "recruiter")
        check_opening_state(opening, {"active"})
        application = application_for(connection, opening_id, application_id)
        if kind == "assessment":
            session = one(connection, "SELECT s.*,v.round_id FROM assessment_sessions s JOIN assessment_versions v ON v.id=s.assessment_id WHERE s.id=? AND s.application_id=?", (session_id, application_id))
        else:
            session = one(connection, "SELECT * FROM round_sessions WHERE id=? AND application_id=?", (session_id, application_id))
        if session["submitted_at"] or session["expires_at"] <= time.time() or not is_current(progress(connection, opening, application), session["round_id"]):
            raise WorkflowError(409, "This candidate task is no longer pending.")
        message_id = draft_notice(connection, opening, application, f"{kind}_reminder", session_id, *REMINDER,
                                  context={"round_id": session["round_id"]}, actor=actor,
                                  event_key=f"{kind}_reminder:{session_id}:{int(time.time() // 86400)}")
        if not message_id:
            raise WorkflowError(409, "Confirm the candidate's email before drafting a reminder.")
        audit(connection, opening_id, actor, "email.reminder_requested", justification, None, {"message_id": message_id}, application_id=application_id)
        return {"message_id": message_id}
