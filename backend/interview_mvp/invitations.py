"""Phase C: emailing round links through the existing email review queue.

Drafting an invitation issues a fresh private link (replacing any earlier one) and writes it into an email
draft. The recruiter reviews, edits and approves the draft as with outcome emails, and the usual dispatch
queue sends it, so the dispatch pause and provider checks still apply. At send time the invitation must
still be current: the candidate is still in that round, the link hasn't been replaced or expired, and the
round isn't already submitted. Otherwise the send is refused rather than delivering a dead link.

The link sits in the email body, as it must to reach the candidate. Erasing the candidate removes it.
"""

import time
from datetime import datetime, timezone

from .database import WorkflowError, audit, identifier, timestamp
from .plans import active_rounds, is_current, progress, shortlist_decision
from .security import token_digest
from .workflow import application_for, check_opening_state, opening_for


KINDS = {"async_voice": "voice", "knockout": "round", "written_test": "round", "take_home": "round", "live_interview": "booking"}
LINK, EXPIRES = "[private link]", "[expiry date]"
SESSION_TABLES = {"voice": "assessment_sessions", "round": "round_sessions", "booking": "interview_bookings"}
TEMPLATES = {
    "voice": ("Next step for your {role} application: {round}",
              "Hi {name},\n\nThank you for your interest in the {role} role. The next step is the {round}: you'll record short spoken "
              "answers to a few questions on our platform, whenever suits you.\n\nYour private link: {link}\n\n"
              "The link is personal to you and stays open until {expires}. Please don't share it.\n\nRecruiting team"),
    "round": ("Next step for your {role} application: {round}",
              "Hi {name},\n\nThank you for your interest in the {role} role. The next step is the {round}, which you complete on our "
              "platform.\n\nYour private link: {link}\n\nThe link is personal to you and stays open until {expires}. "
              "Please don't share it.\n\nRecruiting team"),
    "booking": ("Choose a time for your {round} ({role})",
                "Hi {name},\n\nWe'd like to invite you to the {round} for the {role} role. Please choose a time that suits you:\n\n"
                "{link}\n\nThe link is personal to you and stays open until {expires}. You can change your time until two hours "
                "before the interview.\n\nRecruiting team"),
}


def invitation_preview(application, opening, round_):
    """The invitation as a recruiter reviews it before any link exists."""
    fields = {"name": " ".join(application["name"].split()), "role": " ".join(opening["title"].split()), "round": round_["name"],
              "link": LINK, "expires": EXPIRES}
    subject, body = (part.format(**fields) for part in TEMPLATES[KINDS[round_["kind"]]])
    return subject[:200], body


def invitation_is_current(connection, opening, application, message):
    if message["template"] == "booking_cancelled":
        from .email_records import decision_for, decision_is_current

        booking = connection.execute("SELECT * FROM interview_bookings WHERE id = ? AND application_id = ?",
                                     (message["invite_session_id"], application["id"])).fetchone()
        decision = decision_for(connection, application["id"])
        current = shortlist_decision(connection, opening, application) or (
            decision if decision_is_current(decision, opening, application) else None)
        return bool(current and current["id"] == message["decision_id"] and booking
                    and booking["expires_at"] == 0 and booking["slot_id"] is None
                    and booking["token_digest"] == message["invite_link_digest"])
    decision = shortlist_decision(connection, opening, application)
    if decision is None or decision["id"] != message["decision_id"] or application["email"] is None:
        return False
    if not is_current(progress(connection, opening, application), message["invite_round_id"]):
        return False
    session = connection.execute(f"SELECT * FROM {SESSION_TABLES[message['invite_kind']]} WHERE id = ?",
                                 (message["invite_session_id"],)).fetchone()
    if session is None or session["token_digest"] != message["invite_link_digest"] or session["expires_at"] <= time.time():
        return False
    return message["invite_kind"] == "booking" or not session["submitted_at"]


def draft_booking_cancellation(connection, opening, application, booking, actor):
    """Create a reviewable notice using the existing round-message approval and dispatch queue."""
    from .candidate_email import CandidateEmail
    from .database import one
    from .email_records import decision_for

    decision = decision_for(connection, application["id"])
    if decision is None or not application["email"]:
        # Resolving a reservation must remain possible even when the candidate's
        # contact has been removed. The audit records that staff follow-up is required.
        return None

    round_ = one(connection, "SELECT name FROM hiring_rounds WHERE id = ?", (booking["round_id"],))
    message_id = identifier()
    connection.execute("""INSERT INTO email_messages (id, application_id, decision_id, reply_id, template, thread_token, created_by,
                          created_at, invite_kind, invite_round_id, invite_session_id, invite_link_digest)
                          VALUES (?, ?, ?, NULL, 'booking_cancelled', ?, ?, ?, 'booking', ?, ?, ?)""",
                       (message_id, application["id"], decision["id"], identifier(), actor, timestamp(),
                        booking["round_id"], booking["id"], booking["token_digest"]))
    subject = "Interview booking cancelled – " + " ".join(opening["title"].split())
    name = " ".join(application["name"].split())
    body = (f"Hi {name},\n\nYour {round_['name']} booking or booking link has been cancelled. "
            "The recruiting team will contact you about any next steps. We appreciate your patience.\n\nRecruiting team")
    CandidateEmail._write_version(connection, message_id, 1, application["email"], subject[:200], body, actor)
    return message_id


def _base(base_url):
    base = base_url.rstrip("/")
    if not base.startswith(("http://", "https://")):
        raise WorkflowError(422, "The workspace address must start with http:// or https://.")
    return base


class Invitations:
    def __init__(self, database, email):
        self.database = database
        self.email = email

    def draft(self, actor, opening_id, application_id, round_id, base_url, justification, *, content=None):
        """``content`` is an optional (subject, body) approved in the inbox, holding LINK and EXPIRES in place of the
        link that only exists once this draft issues it."""
        base = _base(base_url)
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            application = application_for(connection, opening_id, application_id)
            round_ = next((row for row in active_rounds(connection, opening) if row["id"] == round_id), None)
            if round_ is None or round_["kind"] not in KINDS:
                raise WorkflowError(404, "This round has no candidate link to email.")
            decision = shortlist_decision(connection, opening, application)
            if decision is None or application["email"] is None:
                raise WorkflowError(409, "A current shortlist decision and verified candidate email are required.")
            kind = KINDS[round_["kind"]]
            if kind == "voice":
                from .assessment import issue_voice_link
                where = progress(connection, opening, application)
                if where["current_round_id"] != round_id:
                    raise WorkflowError(409, "The candidate must be in this voice round.")
                session_id, token, expires, _ = issue_voice_link(connection, opening, application, True)
                path = "/assessment/"
            elif kind == "round":
                from .rounds import issue_round_link
                session_id, token, expires = issue_round_link(connection, opening, application, round_, True)
                path = "/round/"
            else:
                from .scheduling import Scheduling
                if not connection.execute("""SELECT 1 FROM interview_slots WHERE round_id = ? AND cancelled_at IS NULL
                                             AND starts_at > ?""", (round_id, datetime.now(timezone.utc).isoformat())).fetchone():
                    raise WorkflowError(409, "Offer at least one interview time before inviting candidates to book.")
                session_id, token, expires = Scheduling(self.database)._issue(connection, opening, application, round_id, True)
                path = "/book/"
            fields = {"name": " ".join(application["name"].split()), "role": " ".join(opening["title"].split()), "round": round_["name"],
                      "link": base + path + token, "expires": datetime.fromtimestamp(expires, timezone.utc).strftime("%d %B %Y")}
            if content is None:
                subject, body = (part.format(**fields) for part in TEMPLATES[kind])
            else:
                subject, body = (part.replace(LINK, fields["link"]).replace(EXPIRES, fields["expires"]) for part in content)
            message_id = identifier()
            connection.execute("""INSERT INTO email_messages (id, application_id, decision_id, reply_id, template, thread_token, created_by,
                                  created_at, invite_kind, invite_round_id, invite_session_id, invite_link_digest)
                                  VALUES (?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?, ?)""",
                               (message_id, application_id, decision["id"], "invite_" + kind, identifier(), actor, timestamp(),
                                kind, round_id, session_id, token_digest(token)))
            version_id = self.email._write_version(connection, message_id, 1, application["email"], subject[:200], body, actor)
            # The audit trail records the invitation, never the link itself.
            audit(connection, opening_id, actor, "email.invitation_drafted", justification, None,
                  {"message_id": message_id, "version_id": version_id, "round_id": round_id, "kind": kind, "session_id": session_id},
                  application_id=application_id)
            return {"message_id": message_id} | self.email._details(connection, application_id, opening)
