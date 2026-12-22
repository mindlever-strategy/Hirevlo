
import json

from .database import WorkflowError, audit, encode, identifier, one, timestamp
from .email_provider import event_time, mailbox, provider_id, reply_text
from .email_records import (OUTBOUND_STATUS, decision_for, decision_is_current, email_history, outbound_event)
from .privacy import erased_reply, reply_tokens
from .resume_duplicates import duplicate_blocks_progress
from .workflow import application_for, change_task_status, check_opening_state, enqueue_task, opening_for


TEMPLATES = {
    "shortlist": ("Update on your {role} application",
                  "Hi {name},\n\nThank you for applying for the {role} role. You've been shortlisted at the initial screening stage. Our recruiting team will follow up about next steps.\n\nRecruiting team"),
    "reject": ("Update on your {role} application",
               "Hi {name},\n\nThank you for your interest in the {role} role and for taking the time to apply. We have decided not to advance your application at this stage. We appreciate your interest and wish you well in your search.\n\nRecruiting team"),
    "clarification": ("A follow-up on your {role} application",
                      "Hi {name},\n\nThank you for applying for the {role} role. Could you share a little more about the experience most relevant to this role? You can reply to this message.\n\nRecruiting team"),
    "acknowledgment": ("Re: Your {role} application",
                       "Hi {name},\n\nThanks for getting in touch about your {role} application. Our recruiting team has received your message.\n\nRecruiting team"),
}


def current_version(connection, message_id):
    return one(connection, "SELECT * FROM email_versions WHERE message_id = ? ORDER BY revision DESC LIMIT 1",
               (message_id,))


def template_content(template, application, opening):
    def single_line(text):
        return " ".join(text.split())
    fields = {"name": single_line(application["name"]), "role": single_line(opening["title"])}
    subject, body = (part.format(**fields) for part in TEMPLATES[template])
    return subject[:200], body


def active_subject(value):
    if any(line in value for line in "\r\n\x00"):
        raise WorkflowError(422, "Use a single line for the email subject.")
    return value.strip()


class CandidateEmail:
    def __init__(self, database):
        self.database = database

    def _require_decision(self, connection, opening, application):
        decision = decision_for(connection, application["id"])
        if not decision_is_current(decision, opening, application) or duplicate_blocks_progress(connection, application):
            raise WorkflowError(409, "A current recruiter decision and verified candidate email are required.")
        return decision

    @staticmethod
    def _finalized(connection, application_id):
        final = connection.execute("SELECT outcome FROM final_hiring_decisions WHERE application_id=? ORDER BY rowid DESC LIMIT 1", (application_id,)).fetchone()
        return bool(final and final["outcome"] in {"hire", "reject", "withdraw"})

    def _details(self, connection, application_id, opening):
        application = application_for(connection, opening["id"], application_id)
        decision = decision_for(connection, application_id)
        decision_current = decision_is_current(decision, opening, application) and not duplicate_blocks_progress(connection, application)
        finalized = self._finalized(connection, application_id)
        messages = []
        for message in connection.execute(
            "SELECT id, application_id, reply_id, decision_id, template, created_at, invite_kind, invite_round_id, invite_session_id, "
            "invite_link_digest, notice_key, notice_kind, notice_ref, notice_recipient, notice_context FROM email_messages "
            "WHERE application_id = ? ORDER BY rowid DESC", (application_id,),
        ):
            current = current_version(connection, message["id"])
            versions = [dict(version) for version in connection.execute(
                "SELECT * FROM email_versions WHERE message_id = ? ORDER BY revision DESC", (message["id"],),
            )]
            sends = [email_history(connection, send) for send in connection.execute(
                """SELECT s.*, v.revision, t.status AS task_status, t.dispatch_started_at, t.last_error,
                          t.attempts, t.result AS task_result
                   FROM email_sends s JOIN email_versions v ON v.id = s.version_id JOIN tasks t ON t.id = s.task_id
                   WHERE v.message_id = ? ORDER BY v.revision DESC""",
                (message["id"],),
            )]
            locked = any(
                send["provider_reference"] or send["task_status"] == "reconcile"
                or (send["task_status"] == "running" and send["dispatch_started_at"]) for send in sends
            )
            if message["notice_kind"]:
                from .notices import notice_current
                current_message = notice_current(connection, opening, application, message)
            elif message["invite_kind"]:
                from .invitations import invitation_is_current
                current_message = invitation_is_current(connection, opening, application, message)
            else:
                current_message = decision_current and message["decision_id"] == decision["id"] and (not finalized or message["template"] == "acknowledgment")
            public = {key: message[key] for key in message.keys() if key not in {"invite_session_id", "invite_link_digest", "notice_context"}}
            messages.append(public | {
                "current": dict(current), "versions": versions, "sends": sends, "locked": locked,
                "decision_current": current_message,
            })
        replies = [dict(row) | {"recipients": json.loads(row["recipients"])} for row in connection.execute(
            "SELECT * FROM email_replies WHERE application_id = ? ORDER BY received_at DESC, id", (application_id,),
        )]
        return {"messages": messages, "replies": replies, "can_draft": decision_current and not finalized}

    def details(self, actor, opening_id, application_id):
        with self.database.connect() as connection:
            opening = opening_for(connection, opening_id, actor)
            return self._details(connection, application_id, opening)

    def draft(self, actor, opening_id, application_id, justification, *, reply_id=None):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active", "paused"})
            application = application_for(connection, opening_id, application_id)
            decision = self._require_decision(connection, opening, application)
            if not reply_id and self._finalized(connection, application_id):
                raise WorkflowError(409, "The candidate has a final hiring decision. Review its communication instead.")
            if reply_id:
                one(connection, "SELECT id FROM email_replies WHERE id = ? AND application_id = ?", (reply_id, application_id))
                template = "acknowledgment"
            else:
                template = decision["disposition"]
            existing = connection.execute(
                """SELECT id FROM email_messages WHERE (reply_id IS NULL AND invite_kind IS NULL AND notice_key IS NULL AND ? IS NULL AND decision_id = ?)
                   OR (reply_id IS NOT NULL AND reply_id = ?)""", (reply_id, decision["id"], reply_id),
            ).fetchone()
            if existing:
                return self._details(connection, application_id, opening)
            message_id = identifier()
            connection.execute("""INSERT INTO email_messages (id, application_id, decision_id, reply_id, template, thread_token, created_by, created_at)
                                  VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                               (message_id, application_id, decision["id"], reply_id, template, identifier(),
                                actor, timestamp()))
            subject, body = template_content(template, application, opening)
            revision = self._write_version(connection, message_id, 1, application["email"], subject, body, actor)
            audit(connection, opening_id, actor, "email.draft_created", justification, None,
                  {"message_id": message_id, "version_id": revision, "decision_id": decision["id"], "template": template},
                  application_id=application_id)
            return self._details(connection, application_id, opening)

    @staticmethod
    def _write_version(connection, message_id, revision, recipient, subject, body, actor):
        version_id = identifier()
        connection.execute("INSERT INTO email_versions VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                           (version_id, message_id, revision, recipient, subject, body, actor, timestamp()))
        return version_id

    def _editable(self, connection, opening, application, message_id):
        """The message and the decision it rests on: the current outcome decision, or for an invitation its shortlist decision."""
        message = one(connection, "SELECT * FROM email_messages WHERE id = ? AND application_id = ?", (message_id, application["id"]))
        if message["notice_kind"]:
            from .notices import notice_current
            if not notice_current(connection, opening, application, message):
                raise WorkflowError(409, "The workflow notification is out of date. Refresh the candidate record.")
            return message, None
        if message["invite_kind"]:
            from .invitations import invitation_is_current
            if not invitation_is_current(connection, opening, application, message):
                raise WorkflowError(409, "This invitation is out of date: its link was replaced or expired, or the candidate has moved on. Draft a new one.")
            return message, one(connection, "SELECT * FROM decisions WHERE id = ?", (message["decision_id"],))
        decision = self._require_decision(connection, opening, application)
        if message["template"] != "acknowledgment" and self._finalized(connection, application["id"]):
            raise WorkflowError(409, "This screening notification was superseded by the final hiring decision.")
        self._message(connection, application["id"], message_id, decision["id"])
        return message, decision

    @staticmethod
    def _message(connection, application_id, message_id, decision_id):
        message = one(connection, "SELECT * FROM email_messages WHERE id = ? AND application_id = ?",
                      (message_id, application_id))
        if message["decision_id"] != decision_id:
            raise WorkflowError(409, "This message belongs to an earlier recruiter decision.")
        return message

    def edit(self, actor, opening_id, application_id, message_id, version_id, recipient, subject, body, justification):
        address = mailbox(recipient)
        if not address or address != recipient.lower():
            raise WorkflowError(422, "Enter one candidate email address.")
        subject = active_subject(subject)
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active", "paused"})
            application = application_for(connection, opening_id, application_id)
            message, decision = self._editable(connection, opening, application, message_id)
            if message["notice_kind"] and address.casefold() != message["notice_recipient"].casefold():
                raise WorkflowError(409, "The recipient must match the workflow notification.")
            current = current_version(connection, message_id)
            if current["id"] != version_id:
                raise WorkflowError(409, "This email draft changed. Refresh to view its current version.")
            sends = connection.execute(
                """SELECT t.*, s.provider_reference FROM email_sends s
                   JOIN email_versions v ON v.id = s.version_id JOIN tasks t ON t.id = s.task_id
                   WHERE v.message_id = ?""", (message_id,),
            ).fetchall()
            if any(task["provider_reference"] or task["status"] == "reconcile" or
                   (task["status"] == "running" and task["dispatch_started_at"]) for task in sends):
                raise WorkflowError(409, "Dispatch has started. Wait for the provider outcome before taking further action.")
            for task in sends:
                if task["status"] in {"queued", "failed", "running"}:
                    change_task_status(connection, task, "cancelled", "The approved email version was edited", actor=actor)
            updated = self._write_version(connection, message_id, current["revision"] + 1, address, subject, body, actor)
            audit(connection, opening_id, actor, "email.draft_edited", justification,
                  {"version_id": version_id, "recipient": current["recipient"]},
                  {"version_id": updated, "recipient": address, "requires_approval": True},
                  application_id=application_id)
            return self._details(connection, application_id, opening)

    def approve(self, actor, opening_id, application_id, message_id, version_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            application = application_for(connection, opening_id, application_id)
            message, decision = self._editable(connection, opening, application, message_id)
            current = current_version(connection, message_id)
            if current["id"] != version_id:
                raise WorkflowError(409, "Approve the current version of this message.")
            expected_recipient = message["notice_recipient"] if message["notice_kind"] else application["email"]
            if not expected_recipient or current["recipient"].casefold() != expected_recipient.casefold():
                raise WorkflowError(409, "The recipient must match the authorized email address.")
            existing = connection.execute("SELECT id FROM email_sends WHERE version_id = ?", (version_id,)).fetchone()
            if not existing:
                send_id = identifier()
                task_id = enqueue_task(connection, application, "candidate_email", {"send_id": send_id},
                                       operation_id=f"outreach:{send_id}", criteria_id=decision["criteria_id"] if decision else opening["active_criteria_id"])
                connection.execute(
                    """INSERT INTO email_sends (id, version_id, task_id, approved_by, approved_at, justification)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (send_id, version_id, task_id, actor, timestamp(), justification),
                )
                audit(connection, opening_id, actor, "email.approved", justification, None,
                      {"version_id": version_id, "recipient": current["recipient"], "decision_id": decision["id"] if decision else message["notice_ref"],
                       "disposition": decision["disposition"] if decision else message["notice_kind"], "task_id": task_id},
                      application_id=application_id)
            return self._details(connection, application_id, opening)

    def handle_reply(self, actor, opening_id, application_id, reply_id, resolution):
        with self.database.connect(write=True) as connection:
            opening_for(connection, opening_id, actor, "recruiter")
            application_for(connection, opening_id, application_id)
            reply = one(connection, "SELECT * FROM email_replies WHERE id = ? AND application_id = ?", (reply_id, application_id))
            if reply["handled_at"]:
                raise WorkflowError(409, "This reply is already marked handled.")
            connection.execute(
                "UPDATE email_replies SET handled_by = ?, handled_at = ?, resolution_note = ? WHERE id = ?",
                (actor, timestamp(), resolution, reply_id),
            )
            audit(connection, opening_id, actor, "email.reply_handled", resolution, {"handled": False},
                  {"handled": True, "reply_id": reply_id}, application_id=application_id)

    def unmatched(self, actor, opening_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor, "recruiter")
            return [dict(reply) | {"recipients": json.loads(reply["recipients"])} for reply in connection.execute(
                """SELECT r.* FROM email_replies r WHERE r.application_id IS NULL AND EXISTS (
                       SELECT 1 FROM applications WHERE opening_id = ? AND email = r.sender COLLATE NOCASE
                   ) AND NOT EXISTS (
                       SELECT 1 FROM applications WHERE opening_id <> ? AND email = r.sender COLLATE NOCASE
                   ) ORDER BY r.received_at DESC LIMIT 100""", (opening_id, opening_id),
            )]

    def route(self, actor, opening_id, reply_id, application_id, justification):
        with self.database.connect(write=True) as connection:
            opening_for(connection, opening_id, actor, "recruiter")
            application = application_for(connection, opening_id, application_id)
            reply = one(connection, """SELECT r.* FROM email_replies r WHERE r.id = ? AND r.application_id IS NULL
                            AND r.sender = ? COLLATE NOCASE AND NOT EXISTS (
                                SELECT 1 FROM applications WHERE opening_id <> ? AND email = r.sender COLLATE NOCASE
                            )""", (reply_id, application["email"], opening_id))
            connection.execute("UPDATE email_replies SET application_id = ? WHERE id = ?", (application_id, reply_id))
            audit(connection, opening_id, actor, "email.reply_routed", justification,
                  {"application_id": None}, {"application_id": application_id, "reply_id": reply["id"]},
                  application_id=application_id)


def record_reply(database, provider_reference, received_at, details, reply_domain):
    sender = mailbox(details.get("from"))
    raw_addresses = details.get("to")
    if not isinstance(raw_addresses, list):
        raise WorkflowError(502, "The provider returned invalid reply recipients.")
    recipients = [address for item in raw_addresses[:100] if (address := mailbox(item))]
    tokens = reply_tokens(recipients, reply_domain)
    with database.connect(write=True) as connection:
        if erased_reply(connection, provider_reference, tokens):
            return False
        if connection.execute("SELECT id FROM email_replies WHERE provider_id = ?", (provider_reference,)).fetchone():
            return False
        matches = {}
        for token in tokens:
            for row in connection.execute("""
                SELECT DISTINCT m.id, m.application_id FROM email_messages m
                JOIN email_versions v ON v.message_id = m.id JOIN email_sends s ON s.version_id = v.id
                JOIN tasks t ON t.id = s.task_id WHERE m.thread_token = ?
                AND v.recipient = ? COLLATE NOCASE
                AND (s.provider_reference IS NOT NULL OR
                     (t.dispatch_started_at IS NOT NULL AND t.status IN ('running','reconcile')))
            """, (token, sender)):
                matches[row["id"]] = row["application_id"]
        matched_id, application_id = next(iter(matches.items())) if len(matches) == 1 else (None, None)
        reply_id = identifier()
        subject = " ".join(str(details.get("subject") or "(No subject)").split())[:250]
        connection.execute(
            """INSERT INTO email_replies (id, provider_id, sender, recipients, subject, body, received_at,
                                         application_id, thread_message_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (reply_id, provider_reference, sender, encode(recipients), subject, reply_text(details), received_at,
             application_id, matched_id),
        )
        if application_id:
            opening = one(connection, "SELECT opening_id FROM applications WHERE id = ?", (application_id,))
            audit(connection, opening["opening_id"], "system:email-provider", "email.reply_received",
                  "Matched the approved recipient and private reply address", None, {"reply_id": reply_id},
                  application_id=application_id)
        return True


def accept_webhook(database, provider, signed_id, event):
    if not isinstance(event, dict):
        raise WorkflowError(400, "Invalid email event.")
    kind = event.get("type")
    if not isinstance(kind, str) or kind not in OUTBOUND_STATUS and kind != "email.received":
        return False
    data = event.get("data")
    if not isinstance(data, dict):
        raise WorkflowError(400, "Invalid email event data.")
    reference = provider_id(data.get("email_id"))
    occurred = event_time(event.get("created_at"))
    if kind in OUTBOUND_STATUS:
        with database.connect(write=True) as connection:
            return outbound_event(connection, signed_id, reference, kind, occurred)
    with database.connect() as connection:
        if connection.execute("SELECT id FROM email_replies WHERE provider_id = ?", (reference,)).fetchone():
            return False
    if provider is None:
        raise WorkflowError(503, "The inbound email provider is not configured.")
    try:
        details = provider.receive(reference)
    except Exception as error:
        raise WorkflowError(503, "Could not retrieve the inbound email. The provider can retry.") from error
    if not isinstance(details, dict) or details.get("id") != reference:
        raise WorkflowError(502, "The email provider returned an unexpected reply reference.")
    return record_reply(database, reference, occurred, details, provider.reply_domain)
