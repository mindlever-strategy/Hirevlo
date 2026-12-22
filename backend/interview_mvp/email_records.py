import json

from .database import WorkflowError, audit, one, timestamp
from .privacy import erased_identifier


EMAIL_TASKS = ("email", "candidate_email")
OUTBOUND_STATUS = {
    "email.sent": "accepted",
    "email.delivered": "delivered",
    "email.bounced": "bounced",
    "email.failed": "failed",
    "email.suppressed": "failed",
    "email.delivery_delayed": "delayed",
    "email.complained": "complained",
}
TERMINAL_STATUS = {"delivered", "bounced", "failed", "complained"}


def decision_for(connection, application_id):
    return connection.execute(
        """SELECT * FROM decisions WHERE application_id = ? ORDER BY approved_at DESC, rowid DESC LIMIT 1""",
        (application_id,),
    ).fetchone()


def decision_is_current(decision, opening, application):
    return (
        decision is not None and decision["screening_result_id"] is not None
        and application["stage"] == "decision_recorded" and decision["application_version"] == application["version"]
        and decision["criteria_id"] == opening["active_criteria_id"] and application["email"] is not None
    )


def send_details(connection, task):
    return one(connection, """
        SELECT s.id, s.approved_by, s.provider_reference, v.id AS version_id, v.recipient, v.subject, v.body,
               m.id AS message_id, m.decision_id, m.application_id, m.thread_token, m.template, m.invite_kind, m.invite_round_id,
               m.invite_session_id, m.invite_link_digest, m.notice_kind, m.notice_ref, m.notice_recipient, m.notice_context
        FROM email_sends s JOIN email_versions v ON v.id = s.version_id
        JOIN email_messages m ON m.id = v.message_id
        WHERE s.task_id = ?
    """, (task["id"],))


def versioned_email_is_current(connection, opening, application, task):
    send = send_details(connection, task)
    if send["notice_kind"]:
        from .notices import notice_current
        if not notice_current(connection, opening, application, send):
            return False
    elif send["invite_kind"]:
        # An invitation goes out only while its link still works and the candidate is still in that round.
        from .invitations import invitation_is_current
        if not invitation_is_current(connection, opening, application, send):
            return False
    else:
        latest = decision_for(connection, application["id"])
        final = connection.execute("SELECT outcome FROM final_hiring_decisions WHERE application_id=? ORDER BY rowid DESC LIMIT 1",
                                   (application["id"],)).fetchone()
        if final and final["outcome"] in {"hire", "reject", "withdraw"} and send["template"] != "acknowledgment":
            return False
        if not decision_is_current(latest, opening, application):
            return False
        if task["criteria_id"] != latest["criteria_id"] or send["decision_id"] != latest["id"]:
            return False
    recipient = send["notice_recipient"] if send["notice_kind"] else application["email"]
    if send["application_id"] != application["id"] or not recipient or send["recipient"].casefold() != recipient.casefold():
        return False
    revision = one(connection, "SELECT id FROM email_versions WHERE message_id = ? ORDER BY revision DESC LIMIT 1",
                   (send["message_id"],))
    if revision["id"] != send["version_id"] or send["provider_reference"] is not None:
        return False
    return connection.execute(
        """SELECT 1 FROM opening_staff WHERE opening_id = ? AND staff_id = ? AND role = 'recruiter'""",
        (opening["id"], send["approved_by"]),
    ).fetchone() is not None


def email_payload(connection, task):
    if task["kind"] == "email":
        message = one(connection, "SELECT * FROM communications WHERE id = ?", (task["communication_id"],))
        return {key: message[key] for key in ("recipient", "subject", "body")}
    send = send_details(connection, task)
    return {key: send[key] for key in ("recipient", "subject", "body", "thread_token")}


def record_acceptance(connection, task, provider_reference):
    if task["kind"] == "email":
        connection.execute("UPDATE communications SET provider_reference = ? WHERE id = ?",
                           (provider_reference, task["communication_id"]))
    else:
        other = connection.execute("SELECT task_id FROM email_sends WHERE provider_reference = ?", (provider_reference,)).fetchone()
        if other and other["task_id"] != task["id"]:
            raise WorkflowError(409, "This provider reference already belongs to another approved message.")
        connection.execute("UPDATE email_sends SET provider_reference = ? WHERE task_id = ?",
                           (provider_reference, task["id"]))


def delivery_state(task_status, provider_reference, events):
    # An acceptance or delay event cannot erase documented delivery or a terminal outcome.
    terminal = [event for event in events if OUTBOUND_STATUS[event["event_type"]] in TERMINAL_STATUS]
    if terminal:
        return OUTBOUND_STATUS[terminal[-1]["event_type"]]
    if any(event["event_type"] == "email.delivery_delayed" for event in events):
        return "delayed"
    if provider_reference or any(event["event_type"] == "email.sent" for event in events):
        return "accepted"
    return {"reconcile": "unknown", "succeeded": "unknown"}.get(task_status, task_status)


def outbound_event(connection, provider_event_id, provider_reference, event_type, occurred_at):
    if erased_identifier(connection, "send", provider_reference):
        return False
    changed = connection.execute(
        """INSERT INTO email_provider_events VALUES (?, ?, ?, ?, ?)
           ON CONFLICT(id) DO NOTHING""",
        (provider_event_id, provider_reference, event_type, occurred_at, timestamp()),
    )
    if changed.rowcount:
        task = connection.execute(
            """SELECT t.opening_id, t.application_id FROM email_sends s
               JOIN tasks t ON t.id = s.task_id WHERE s.provider_reference = ?""",
            (provider_reference,),
        ).fetchone()
        if task:
            audit(connection, task["opening_id"], "system:email-provider", "email.provider_event",
                  "Recorded provider delivery event", None,
                  {"provider_event_id": provider_event_id, "event_type": event_type},
                  application_id=task["application_id"])
    return bool(changed.rowcount)


def email_history(connection, send):
    reference = send["provider_reference"]
    events = [dict(event) for event in connection.execute(
        """SELECT id, event_type, occurred_at, recorded_at FROM email_provider_events
           WHERE provider_reference = ? ORDER BY occurred_at, recorded_at, id""",
        (reference,),
    )] if reference else []
    details = dict(send)
    result = json.loads(send["task_result"]) if send["task_result"] else {}
    details["retryable"] = send["task_status"] == "failed" and result.get("retryable") is True
    details["delivery"] = delivery_state(send["task_status"], reference, events)
    details["events"] = events
    details.pop("task_result")
    return details
