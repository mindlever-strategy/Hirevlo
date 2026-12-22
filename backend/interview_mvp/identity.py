"""M8 identity checks: email codes, the verified candidate browser, photo evidence and identity reviews.

Every signal here flags a candidate for a person to look at. Nothing rejects a candidate or lowers a score.
"""

from datetime import datetime, timedelta, timezone
import hmac
import json
import logging
import time
from types import SimpleNamespace

from . import blobs
from .database import WorkflowError, audit, identifier, one, timestamp
from .email_provider import EmailRateLimited, EmailRejected
from .security import token_digest
from .workflow import application_for, check_opening_state, opening_for


MODES = ("link", "email_code", "photo")
CODE_SECONDS = 10 * 60
CODE_ATTEMPTS = 5
SENDS_PER_HOUR = 3
# A send the provider refused (rejected or rate limited) delivered nothing, so it doesn't use up one of the three sends
# above. It is still a provider call: a candidate whose address the provider keeps refusing gets this many tries an hour.
FAILED_SENDS_PER_HOUR = 3
BROWSER_SECONDS = 4 * 60 * 60
BROWSER_COOKIE = "candidate_session"
MAX_IMAGE_BYTES = 500 * 1024
STILLS_PER_QUESTION = 6
RETENTION_DAYS = 30
REVIEW_OUTCOMES = ("consistent", "flag")

CODE_SUBJECT = "Your verification code for the {role} assessment"
CODE_BODY = """Hi {name},

Your verification code is {code}. It expires in 10 minutes.

Enter it on the assessment page to continue. If you didn't open your assessment link just now, you can ignore this email: nobody can start your assessment without this code.

Recruiting team"""


LOGGER = logging.getLogger(__name__)

SEND_FAILED = "We couldn't send your code just now. That attempt doesn't count toward your code limit. Try again in a minute."
SEND_UNCERTAIN = ("We couldn't confirm that your code was sent. It may still arrive: check your inbox and spam folder "
                  "for a few minutes before asking for another.")
SEND_FAILURES_EXHAUSTED = "We couldn't send a code several times in the last hour. Try again later or contact the recruiting team."


def deliver_code(mail, message):
    """Hand one code email to the provider. The provider call is synchronous: it returns only once the provider answers.

    Returns ("accepted", provider reference), ("failed", None) when the provider refused before accepting (nothing was
    sent), or ("uncertain", None) for anything else: a timeout, a 5xx or a reply without a message id may still mean
    the email went out, so it is never treated as a plain failure.
    """
    try:
        reference = mail.send(SimpleNamespace(payload=message, operation_id="code:" + identifier(), kind="verification_email"))
    except (EmailRejected, EmailRateLimited) as error:
        LOGGER.warning("Verification email refused by the provider: %s", type(error).__name__)
        return "failed", None
    except Exception as error:  # noqa: BLE001 - every other outcome is unknown, never "not sent"
        LOGGER.warning("Verification email outcome unknown: %s", type(error).__name__)
        return "uncertain", None
    return "accepted", reference if isinstance(reference, str) and len(reference) <= 200 else None


def recent_send_failures(connection, opening_id, application_id, action, now):
    """Refused sends for this candidate in the last hour, counted from the append-only audit trail."""
    since = datetime.fromtimestamp(now - 3600, timezone.utc).isoformat(timespec="milliseconds")
    return connection.execute("""SELECT COUNT(*) FROM audit_events WHERE opening_id = ? AND application_id = ?
                                 AND action = ? AND occurred_at > ?""", (opening_id, application_id, action, since)).fetchone()[0]


def session_mode(session, version):
    """The identity mode a candidate session runs in: the round's setting, unless a recruiter lowered it for this candidate."""
    if session["identity_mode"]:
        return session["identity_mode"]
    stored = json.loads(version["settings"]) if version["settings"] else {}
    return stored.get("identity_mode", "link")


def mask_email(address):
    if not address or "@" not in address:
        return None
    name, domain = address.split("@", 1)
    return name[:1] + "***@" + domain


def template_approved(connection, opening_id):
    return connection.execute("""SELECT t.approved_at, t.justification, s.username AS approved_by FROM verification_templates t
                                 JOIN staff s ON s.id = t.approved_by WHERE t.opening_id = ?""", (opening_id,)).fetchone()


def verification(connection, session_id):
    return connection.execute("SELECT * FROM candidate_verifications WHERE session_id = ?", (session_id,)).fetchone()


def browser_verified(connection, session, browser):
    row = verification(connection, session["id"])
    return bool(browser and row and row["browser_digest"] and row["browser_expires"] > time.time()
                and hmac.compare_digest(row["browser_digest"], token_digest(browser)))


def require_browser(connection, session, version, browser):
    if session_mode(session, version) != "link" and not browser_verified(connection, session, browser):
        raise WorkflowError(401, "Enter the code we emailed you to continue. Codes keep this assessment yours if the link is forwarded.")


def valid_jpeg(image):
    from .media import valid_jpeg as decode_jpeg

    return decode_jpeg(image, MAX_IMAGE_BYTES)


def photo_ready(connection, session_id):
    kinds = {row["kind"] for row in connection.execute(
        "SELECT DISTINCT kind FROM identity_captures WHERE session_id = ? AND kind <> 'answer_still'", (session_id,))}
    return {"id_document": "id_document" in kinds, "selfie": "selfie" in kinds}


def require_identity_photos(connection, session, version):
    if session_mode(session, version) == "photo" and (
            not session["consent_at"] or not all(photo_ready(connection, session["id"]).values())):
        raise WorkflowError(409, "Accept consent and take your ID photo and selfie before continuing.")


def captures(connection, session_id):
    return [dict(row) for row in connection.execute(
        """SELECT id, kind, question_index, captured_at FROM identity_captures WHERE session_id = ?
           ORDER BY CASE kind WHEN 'id_document' THEN 0 WHEN 'selfie' THEN 1 ELSE 2 END, question_index, captured_at""", (session_id,))]


def reviews(connection, application_id):
    return [dict(row) for row in connection.execute(
        """SELECT r.id, r.session_id, r.round_id, r.outcome, r.reason, r.created_at, s.username AS reviewer
           FROM identity_reviews r JOIN staff s ON s.id = r.reviewer_id WHERE r.application_id = ? ORDER BY r.created_at, r.rowid""",
        (application_id,))]


def latest_session_review(connection, session_id):
    return connection.execute("""SELECT outcome, reason, created_at FROM identity_reviews WHERE session_id = ?
                                 AND outcome IN ('consistent', 'flag') ORDER BY created_at DESC, rowid DESC LIMIT 1""", (session_id,)).fetchone()


def identity_summary(connection, session, version):
    """Everything a reviewer compares by eye, plus the integrity signals for this voice session."""
    starts = connection.execute("SELECT question_index, tab_switches FROM assessment_question_starts WHERE session_id = ?",
                                (session["id"],)).fetchall()
    checks = connection.execute("SELECT question_index, voice_check FROM assessment_analysis WHERE session_id = ?",
                                (session["id"],)).fetchall()
    latest = latest_session_review(connection, session["id"])
    photos = captures(connection, session["id"])
    answered = {row[0] for row in connection.execute(
        "SELECT question_index FROM assessment_answers WHERE session_id = ?", (session["id"],))}
    return {
        "mode": session_mode(session, version),
        "lowered": bool(session["identity_mode"]),
        "verified_at": (verification(connection, session["id"]) or {"verified_at": None})["verified_at"],
        "captures": photos,
        "incomplete_stills": [index for index in sorted(answered) if session_mode(session, version) == "photo"
                              and _current_stills(connection, session["id"], index) < 2],
        "tab_switches": {row["question_index"]: row["tab_switches"] for row in starts if row["tab_switches"]},
        "multiple_voices": [row["question_index"] for row in checks if row["voice_check"] == "multiple"],
        "voice_check_unavailable": any(row["voice_check"] == "unavailable" for row in checks),
        "review": dict(latest) if latest else None,
    }


def _current_stills(connection, session_id, question_index):
    attempt = connection.execute("""SELECT u.attempt_id FROM assessment_upload_attempts u JOIN assessment_answers a
        ON a.session_id=u.session_id AND a.question_index=u.question_index AND a.digest=u.digest
        WHERE u.session_id=? AND u.question_index=? ORDER BY u.rowid DESC LIMIT 1""", (session_id, question_index)).fetchone()
    return connection.execute("""SELECT COUNT(*) FROM identity_captures c LEFT JOIN capture_attempts a ON a.capture_id=c.id
        WHERE c.session_id=? AND c.question_index=? AND c.kind='answer_still' AND (? IS NULL OR a.attempt_id=?)""",
        (session_id, question_index, attempt["attempt_id"] if attempt else None, attempt["attempt_id"] if attempt else None)).fetchone()[0]


def interview_evidence(connection, opening, application_id, round_id):
    """Find the relevant approved photo session before this interview."""
    for session in connection.execute(
            """SELECT s.*, v.settings FROM assessment_sessions s JOIN assessment_versions v ON v.id = s.assessment_id
               JOIN hiring_rounds r ON r.id = v.round_id
               WHERE s.application_id = ? AND s.opening_id = ? AND s.submitted_at IS NOT NULL
                 AND r.plan_id = ? AND v.criteria_id = ?
                 AND r.position < (SELECT position FROM hiring_rounds WHERE id = ?)
                 AND EXISTS (SELECT 1 FROM assessment_finalists f WHERE f.session_id = s.id
                     AND f.approval_id = (SELECT id FROM assessment_finalist_approvals WHERE assessment_id = v.id ORDER BY rowid DESC LIMIT 1))
               ORDER BY r.position DESC, s.rowid DESC""",
            (application_id, opening["id"], opening["active_plan_id"], opening["active_criteria_id"], round_id)):
        if session_mode(session, session) == "photo":
            return {"session_id": session["id"], "captures": [item for item in captures(connection, session["id"]) if item["kind"] != "answer_still"],
                    "review": (lambda row: dict(row) if row else None)(latest_session_review(connection, session["id"]))}
    return None


def require_interview_confirmation(connection, opening, application_id, round_):
    evidence = interview_evidence(connection, opening, application_id, round_["id"])
    if evidence is None:
        return
    require_current = connection.execute(
        """SELECT 1 FROM identity_reviews WHERE application_id = ? AND round_id = ? AND session_id = ?
           AND outcome = 'confirmed_at_interview' AND rowid > COALESCE(
             (SELECT MAX(rowid) FROM identity_reviews WHERE session_id = ? AND outcome IN ('consistent', 'flag')), 0)""",
        (application_id, round_["id"], evidence["session_id"], evidence["session_id"])).fetchone()
    if not require_current or evidence["review"] is None or evidence["review"]["outcome"] != "consistent":
        raise WorkflowError(409, "Confirm the candidate's identity against the reviewed photos for this interview before advancing.")


def finalist_identity_problems(connection, sessions):
    """Names of photo-mode finalists without a Consistent identity review; finalists can't be approved until this is empty."""
    missing = []
    for session_id, name in sessions:
        session = one(connection, "SELECT s.*, v.settings FROM assessment_sessions s JOIN assessment_versions v ON v.id = s.assessment_id WHERE s.id = ?",
                      (session_id,))
        if session_mode(session, session) == "photo":
            latest = latest_session_review(connection, session_id)
            if (latest is None or latest["outcome"] != "consistent" or not session["consent_at"]
                    or not all(photo_ready(connection, session_id).values())):
                missing.append(name)
    return missing


def expire_identity_images(database, *, now=None):
    """Delete identity images 30 days after their opening was terminated. Each deletion is audited."""
    now = now or datetime.now(timezone.utc)
    deleted = 0
    with database.connect(write=True) as connection:
        for opening in connection.execute(
                """SELECT o.id, COALESCE(o.closed_at,(SELECT MAX(occurred_at) FROM audit_events e WHERE e.opening_id = o.id AND e.action = 'opening.terminate')) AS ended
                   FROM openings o WHERE o.state IN ('terminated','closed')
                     AND EXISTS (SELECT 1 FROM identity_captures c JOIN assessment_sessions s ON s.id = c.session_id WHERE s.opening_id = o.id)""").fetchall():
            if opening["ended"] is None or datetime.fromisoformat(opening["ended"]) > now - timedelta(days=RETENTION_DAYS):
                continue
            for session in connection.execute("""SELECT s.id, s.application_id, COUNT(c.id) AS images FROM assessment_sessions s
                    JOIN identity_captures c ON c.session_id = s.id WHERE s.opening_id = ? GROUP BY s.id""", (opening["id"],)).fetchall():
                blobs.delete_keys(connection, blobs.keys_where(connection, blobs.IDENTITY_IMAGES, "t.session_id = ?", (session["id"],)))
                connection.execute("DELETE FROM identity_captures WHERE session_id = ?", (session["id"],))
                audit(connection, opening["id"], "system:retention", "identity.images_expired",
                      f"Identity images are kept {RETENTION_DAYS} days after the opening ends", None,
                      {"session_id": session["id"], "images": session["images"]}, application_id=session["application_id"])
                deleted += session["images"]
    return deleted


class IdentityReviews:
    def __init__(self, database):
        self.database = database

    def code_email(self, actor, opening_id):
        with self.database.connect() as connection:
            opening = opening_for(connection, opening_id, actor)
            approved = template_approved(connection, opening_id)
            return {"approved": dict(approved) if approved else None,
                    "subject": CODE_SUBJECT.format(role=opening["title"]),
                    "body": CODE_BODY.format(name="<candidate name>", code="123456")}

    def approve_code_email(self, actor, opening_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            if template_approved(connection, opening_id) is None:
                connection.execute("INSERT INTO verification_templates VALUES (?, ?, ?, ?)", (opening_id, actor, timestamp(), justification))
                audit(connection, opening_id, actor, "identity.code_email_approved", justification, None,
                      {"subject": CODE_SUBJECT.format(role=opening["title"])})
        return self.code_email(actor, opening_id)

    def image(self, actor, opening_id, capture_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            row = one(connection, f"""SELECT {blobs.select_columns(connection, blobs.IDENTITY_IMAGES, "c")}, c.mime_type FROM identity_captures c
                                     JOIN assessment_sessions s ON s.id = c.session_id WHERE c.id = ? AND s.opening_id = ?""", (capture_id, opening_id))
            return blobs.read(connection, blobs.IDENTITY_IMAGES, row), row["mime_type"]

    def review(self, actor, opening_id, session_id, outcome, reason):
        if outcome not in REVIEW_OUTCOMES:
            raise WorkflowError(422, "Choose Consistent or Flag.")
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            check_opening_state(opening, {"active"})
            session = one(connection, "SELECT * FROM assessment_sessions WHERE id = ? AND opening_id = ?", (session_id, opening_id))
            if not session["submitted_at"]:
                raise WorkflowError(409, "Review identity after the candidate submits.")
            if outcome == "consistent":
                version = one(connection, "SELECT * FROM assessment_versions WHERE id = ?", (session["assessment_id"],))
                require_identity_photos(connection, session, version)
            connection.execute("INSERT INTO identity_reviews VALUES (?, ?, ?, ?, NULL, ?, ?, ?, ?)",
                               (identifier(), opening_id, session["application_id"], session_id, outcome, reason, actor, timestamp()))
            audit(connection, opening_id, actor, "identity.reviewed", reason, None, {"session_id": session_id, "outcome": outcome},
                  application_id=session["application_id"])
            return {"outcome": outcome}

    def confirm_at_interview(self, actor, opening_id, application_id, round_id, reason):
        from .plans import progress, is_current

        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            check_opening_state(opening, {"active"})
            application = application_for(connection, opening_id, application_id)
            round_ = connection.execute("SELECT * FROM hiring_rounds WHERE id = ? AND plan_id = ? AND kind = 'live_interview'",
                                        (round_id, opening["active_plan_id"])).fetchone()
            if round_ is None or not is_current(progress(connection, opening, application), round_id):
                raise WorkflowError(409, "Confirm identity in a live interview round the candidate has reached.")
            opening_for(connection, opening_id, actor, round_["decided_by"])
            evidence = interview_evidence(connection, opening, application_id, round_id)
            if evidence is None:
                raise WorkflowError(409, "This candidate has no identity photos to compare.")
            session = one(connection, "SELECT s.*, v.settings FROM assessment_sessions s JOIN assessment_versions v ON v.id = s.assessment_id WHERE s.id = ?",
                          (evidence["session_id"],))
            require_identity_photos(connection, session, session)
            if evidence["review"] is None or evidence["review"]["outcome"] != "consistent":
                raise WorkflowError(409, "Review the identity photos before confirming the interview.")
            try:
                require_interview_confirmation(connection, opening, application_id, round_)
                return {"confirmed": True}
            except WorkflowError:
                pass
            connection.execute("INSERT INTO identity_reviews VALUES (?, ?, ?, ?, ?, 'confirmed_at_interview', ?, ?, ?)",
                               (identifier(), opening_id, application_id, session["id"], round_id, reason, actor, timestamp()))
            audit(connection, opening_id, actor, "identity.confirmed_at_interview", reason, None, {"round_id": round_id},
                  application_id=application_id)
            return {"confirmed": True}
