"""Email verification scoped to a particular candidate link and purpose."""

import hmac
import json
import secrets
import time

from .database import WorkflowError, audit, encode, timestamp
from .identity import (BROWSER_SECONDS, CODE_ATTEMPTS, CODE_SECONDS, FAILED_SENDS_PER_HOUR, SEND_FAILED, SEND_FAILURES_EXHAUSTED,
                       SEND_UNCERTAIN, SENDS_PER_HOUR, deliver_code, mask_email, recent_send_failures, template_approved)
from .operations import dispatch_paused
from .security import token_digest


def verification_row(connection, purpose, session):
    # Locked in a write transaction (PostgreSQL): two parallel guesses must each see the other's attempt count, and a
    # correct code can be used once.
    return connection.execute(
        f"SELECT * FROM candidate_link_codes WHERE purpose = ? AND session_id = ? AND link_digest = ?{connection.row_lock}",
        (purpose, session["id"], session["token_digest"])).fetchone()


def browser_allowed(connection, purpose, session, browser):
    if session["access_mode"] == "link":
        return True
    row = verification_row(connection, purpose, session)
    return bool(browser and row and row["browser_digest"] and row["browser_expires"] > time.time()
                and hmac.compare_digest(row["browser_digest"], token_digest(browser)))


def require_browser(connection, purpose, session, browser):
    if not browser_allowed(connection, purpose, session, browser):
        raise WorkflowError(401, "Enter the verification code emailed to you before continuing.")


def verification_prompt(connection, purpose, session, opening, application):
    row = verification_row(connection, purpose, session)
    return {"verification_required": True, "role_title": opening["title"], "email_hint": mask_email(application["email"]),
            "support_email": opening["support_email"], "code_active": bool(row and row["code_digest"]
                and row["code_expires"] > time.time() and row["attempts"] < CODE_ATTEMPTS)}


class LinkVerification:
    def __init__(self, database, mail):
        self.database = database
        self.mail = mail

    def send(self, purpose, access, token):
        """Email a fresh code for this link. Same three steps as AudioAssessments.send_code:

        request (reserved in send_times, audited identity.link_code_requested), then the synchronous provider call outside
        any transaction, then the outcome: accepted activates the code (identity.link_code_sent); failed releases the
        reservation and leaves the previous code and verified browser alone (identity.link_code_send_failed, capped by
        FAILED_SENDS_PER_HOUR); uncertain activates the code and keeps the send counted (identity.link_code_send_uncertain).
        """
        now = time.time()
        code = f"{secrets.randbelow(10 ** 6):06d}"
        with self.database.connect(write=True) as connection:
            session, opening, application, *_ = access(connection, token, verify=False)
            if session["access_mode"] == "link":
                raise WorkflowError(409, "This link does not require a verification code.")
            if opening["state"] not in {"active", "paused", "closed"} or not application["email"] or not template_approved(connection, opening["id"]):
                raise WorkflowError(409, "Verification is unavailable. Contact the recruiting team.")
            if self.mail is None or (dispatch_paused(connection) and not getattr(self.mail, "local", False)):
                raise WorkflowError(503, "Verification email is unavailable. Try again later.")
            # Create this link's row first (no code yet) so the locked read below serialises concurrent requests.
            connection.execute("""INSERT INTO candidate_link_codes (purpose, session_id, application_id, link_digest)
                VALUES (?, ?, ?, ?) ON CONFLICT(purpose, session_id) DO NOTHING""",
                (purpose, session["id"], application["id"], session["token_digest"]))
            all_rows = connection.execute(
                f"SELECT * FROM candidate_link_codes WHERE purpose = ? AND application_id = ?{connection.row_lock}",
                (purpose, application["id"])).fetchall()
            recent = [float(value) for row in all_rows for value in json.loads(row["send_times"]) if value > now - 3600]
            if len(recent) >= SENDS_PER_HOUR:
                raise WorkflowError(429, "Too many codes requested. Try again later.")
            if recent_send_failures(connection, opening["id"], application["id"], "identity.link_code_send_failed", now) >= FAILED_SENDS_PER_HOUR:
                raise WorkflowError(429, SEND_FAILURES_EXHAUSTED)
            own = next(row for row in all_rows if row["session_id"] == session["id"])
            own = [value for value in json.loads(own["send_times"]) if value > now - 3600]
            connection.execute("UPDATE candidate_link_codes SET send_times = ? WHERE purpose = ? AND session_id = ?",
                               (encode(own + [now]), purpose, session["id"]))
            audit(connection, opening["id"], "system:identity", "identity.link_code_requested", "Approved verification template",
                  None, {"purpose": purpose, "session_id": session["id"]}, application_id=application["id"])
            recipient, opening_id, application_id = application["email"], opening["id"], application["id"]
            session_id, link_digest = session["id"], session["token_digest"]
            message = {"recipient": recipient, "subject": "Your recruiting verification code",
                       "body": f"Your verification code is {code}. It expires in 10 minutes. Enter it on the recruiting page.",
                       "thread_token": secrets.token_hex(8)}
        outcome, reference = deliver_code(self.mail, message)
        with self.database.connect(write=True) as connection:
            row = connection.execute(
                f"SELECT * FROM candidate_link_codes WHERE purpose = ? AND session_id = ?{connection.row_lock}",
                (purpose, session_id)).fetchone()
            present = row is not None and connection.execute("SELECT 1 FROM applications WHERE id = ?", (application_id,)).fetchone()
            details = {"purpose": purpose, "session_id": session_id}
            if present and outcome == "failed":
                times = json.loads(row["send_times"])
                if now in times:
                    times.remove(now)
                connection.execute("UPDATE candidate_link_codes SET send_times = ? WHERE purpose = ? AND session_id = ?",
                                   (encode(times), purpose, session_id))
                audit(connection, opening_id, "system:identity", "identity.link_code_send_failed", "Provider refused verification email",
                      None, details, application_id=application_id)
            elif present:
                # A newer request that already settled keeps its code: only the latest request's code is ever active.
                connection.execute("""UPDATE candidate_link_codes SET link_digest = ?, code_digest = ?, code_expires = ?, attempts = 0,
                    browser_digest = NULL, browser_expires = NULL, verified_at = NULL
                    WHERE purpose = ? AND session_id = ? AND (code_expires IS NULL OR code_expires <= ?)""",
                    (link_digest, token_digest(code), now + CODE_SECONDS, purpose, session_id, now + CODE_SECONDS))
                if outcome == "accepted":
                    audit(connection, opening_id, "system:identity", "identity.link_code_sent", "Provider accepted verification email",
                          None, details | {"provider_reference": reference}, application_id=application_id)
                else:
                    audit(connection, opening_id, "system:identity", "identity.link_code_send_uncertain",
                          "Provider did not confirm verification email; it may still arrive", None, details, application_id=application_id)
        if outcome == "failed":
            raise WorkflowError(502, SEND_FAILED)
        if outcome == "uncertain":
            raise WorkflowError(504, SEND_UNCERTAIN)
        return {"sent": True, "email_hint": mask_email(recipient), "expires_in": CODE_SECONDS}

    def verify(self, purpose, access, token, code):
        now = time.time()
        browser = secrets.token_urlsafe(32)
        problem = None
        with self.database.connect(write=True) as connection:
            session, opening, application, *_ = access(connection, token, verify=False)
            row = verification_row(connection, purpose, session)
            if session["access_mode"] == "link" or row is None or row["code_digest"] is None:
                problem = WorkflowError(409, "Request a verification code first.")
            elif row["attempts"] >= CODE_ATTEMPTS:
                problem = WorkflowError(429, "Too many wrong codes. Request a new code.")
            elif row["code_expires"] <= now:
                problem = WorkflowError(409, "This code expired. Request a new code.")
            elif not hmac.compare_digest(row["code_digest"], token_digest(code)):
                connection.execute("UPDATE candidate_link_codes SET attempts = attempts + 1 WHERE purpose = ? AND session_id = ?",
                                   (purpose, session["id"]))
                problem = WorkflowError(422, "That code is incorrect. Check the latest email.")
            else:
                connection.execute("""UPDATE candidate_link_codes SET code_digest=NULL, code_expires=NULL,
                    browser_digest=?, browser_expires=?, verified_at=? WHERE purpose=? AND session_id=?""",
                    (token_digest(browser), now + BROWSER_SECONDS, timestamp(), purpose, session["id"]))
                audit(connection, opening["id"], "candidate:verification", "identity.link_verified", "Candidate entered the code",
                      None, {"purpose": purpose, "session_id": session["id"]}, application_id=application["id"])
        if problem:
            raise problem
        return browser
