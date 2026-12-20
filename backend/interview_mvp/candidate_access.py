"""Email verification scoped to a particular candidate link and purpose."""

import hmac
import json
import secrets
import time
from types import SimpleNamespace

from .database import WorkflowError, audit, encode, identifier, timestamp
from .identity import BROWSER_SECONDS, CODE_ATTEMPTS, CODE_SECONDS, SENDS_PER_HOUR, mask_email, template_approved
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
            all_rows = connection.execute(
                f"SELECT * FROM candidate_link_codes WHERE purpose = ? AND application_id = ?{connection.row_lock}",
                (purpose, application["id"])).fetchall()
            recent = [float(value) for row in all_rows for value in json.loads(row["send_times"]) if value > now - 3600]
            if len(recent) >= SENDS_PER_HOUR:
                raise WorkflowError(429, "Too many codes requested. Try again later.")
            old = next((row for row in all_rows if row["session_id"] == session["id"]), None)
            own = [value for value in json.loads(old["send_times"]) if value > now - 3600] if old else []
            connection.execute("""INSERT INTO candidate_link_codes (purpose, session_id, application_id, link_digest,
                 code_digest, code_expires, attempts, send_times) VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                 ON CONFLICT(purpose, session_id) DO UPDATE SET link_digest=excluded.link_digest,
                 code_digest=excluded.code_digest, code_expires=excluded.code_expires, attempts=0, send_times=excluded.send_times,
                 browser_digest=NULL, browser_expires=NULL, verified_at=NULL""",
                 (purpose, session["id"], application["id"], session["token_digest"], token_digest(code),
                  now + CODE_SECONDS, encode(own + [now])))
            audit(connection, opening["id"], "system:identity", "identity.link_code_requested", "Approved verification template",
                  None, {"purpose": purpose, "session_id": session["id"]}, application_id=application["id"])
            recipient, opening_id, application_id = application["email"], opening["id"], application["id"]
            message = {"recipient": recipient, "subject": "Your recruiting verification code",
                       "body": f"Your verification code is {code}. It expires in 10 minutes. Enter it on the recruiting page.",
                       "thread_token": secrets.token_hex(8)}
        try:
            self.mail.send(SimpleNamespace(payload=message, operation_id="code:" + identifier(), kind="verification_email"))
        except Exception as error:
            raise WorkflowError(502, "We couldn't confirm delivery of your code. Try again later.") from error
        with self.database.connect(write=True) as connection:
            if connection.execute("SELECT 1 FROM applications WHERE id = ?", (application_id,)).fetchone():
                audit(connection, opening_id, "system:identity", "identity.link_code_sent", "Provider accepted verification email",
                      None, {"purpose": purpose, "session_id": session["id"]}, application_id=application_id)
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
