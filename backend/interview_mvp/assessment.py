"""Versioned voice assessments, candidate access and durable audio submission."""

import hashlib
import hmac
import json
import secrets
import time
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from . import blobs, usage
from .database import WorkflowError, audit, encode, identifier, one, timestamp
from .identity import (CODE_ATTEMPTS, CODE_BODY, CODE_SECONDS, CODE_SUBJECT, BROWSER_SECONDS, FAILED_SENDS_PER_HOUR, SEND_FAILED,
                       SEND_FAILURES_EXHAUSTED, SEND_UNCERTAIN, SENDS_PER_HOUR, STILLS_PER_QUESTION, browser_verified, deliver_code,
                       mask_email, photo_ready, recent_send_failures, require_browser, require_identity_photos, session_mode,
                       template_approved, valid_jpeg, verification)
from .operations import dispatch_paused
from .media import decoded_duration_ms
from .plans import active_rounds, is_current, latest_voice_version, progress, public_round, reached, shortlist_decision, voice_round
from .security import token_digest
from .workflow import application_for, check_opening_state, opening_for


MAX_AUDIO_BYTES = 20 * 1024 * 1024
MIN_QUESTIONS = 2
MAX_QUESTIONS = 10
QuestionText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class AssessmentSettings(BaseModel):
    """Limits the hiring manager publishes with a question set. Immutable once the version is approved."""

    model_config = ConfigDict(extra="forbid")
    finalist_count: int = Field(3, ge=1, le=50)
    max_recording_seconds: int = Field(180, ge=30, le=300)
    max_attempts: int = Field(2, ge=1, le=3)
    access_days: int = Field(7, ge=1, le=14)
    # The API defaults keep pre-M8 behaviour; the question editor fills in the recommended email code and 30 s preparation.
    identity_mode: Literal["link", "email_code", "photo"] = "link"
    prep_seconds: int | None = Field(None, ge=0, le=300)  # None: show every question up front, no timer


# Versions published before settings existed keep their original behaviour: top 3, 3-minute answers,
# 7-day links and unlimited re-recording. Versions published before M8 keep link-only access and show
# every question up front (prep_seconds None).
LEGACY_SETTINGS = {"finalist_count": 3, "max_recording_seconds": 180, "max_attempts": None, "access_days": 7,
                   "identity_mode": "link", "prep_seconds": None}


def version_settings(version):
    if version is None or not version["settings"]:
        return dict(LEGACY_SETTINGS)
    return AssessmentSettings.model_validate_json(version["settings"]).model_dump()


def answer_deadline(settings, started_epoch):
    """Preparation time, then each allowed recording plus a minute to save it."""
    return started_epoch + settings["prep_seconds"] + (settings["max_attempts"] or 1) * (settings["max_recording_seconds"] + 60)

def recovery_for(connection, session_id, question_index):
    return connection.execute("SELECT * FROM assessment_recovery WHERE session_id = ? AND question_index = ?",
                              (session_id, question_index)).fetchone()

def effective_deadline(connection, session_id, question_index, settings, start):
    recovery = recovery_for(connection, session_id, question_index)
    return answer_deadline(settings, start["started_epoch"]) + (recovery["deadline_extension"] if recovery else 0)


class InvalidAssessmentLink(WorkflowError):
    """The candidate token matched no live session; repeated failures are rate limited."""

    def __init__(self):
        super().__init__(404, "This assessment link is invalid or has expired.")


class QuestionVariant(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: QuestionText
    rubric: QuestionText


class AssessmentQuestion(BaseModel):
    """One question slot. Candidates each get one of its versions at random, so questions are harder to share."""

    model_config = ConfigDict(extra="forbid")
    text: QuestionText
    rubric: QuestionText
    variants: list[QuestionVariant] = Field(default_factory=list, max_length=4)


def slot_variants(question):
    return [{"text": question["text"], "rubric": question["rubric"]}] + list(question.get("variants") or [])


def planned_questions(questions_json, plan_json):
    """The questions as this candidate sees and is scored on them."""
    questions = json.loads(questions_json)
    plan = json.loads(plan_json) if plan_json else [0] * len(questions)
    return [slot_variants(question)[min(choice, len(slot_variants(question)) - 1)] for question, choice in zip(questions, plan)]


def core_count(version):
    """How many questions every candidate in the round answers. Follow-ups come after these."""
    return len(json.loads(version["questions"]))


def follow_ups(session):
    """The follow-up questions frozen on a session when it was created (none for most sessions)."""
    try:
        raw = session["clarifications"]
    except (KeyError, IndexError):
        return []
    return json.loads(raw) if raw else []


def session_questions(version, session):
    """The core questions as this candidate sees them, then the approved follow-ups, each with its kind."""
    core = [{"text": item["text"], "rubric": item["rubric"], "kind": "core"}
            for item in planned_questions(version["questions"], session["question_plan"])]
    extra = [{"text": item["prompt"], "rubric": item.get("rubric", ""), "kind": "followup",
              "criterion_id": item.get("criterion_id"), "label": item.get("label")} for item in follow_ups(session)]
    return core + extra


def approved_clarifications(connection, application_id, decision_id, core):
    """The questions of the recruiter-approved, non-shadow follow-up set for this shortlist decision (empty when none)."""
    rows = connection.execute(
        """SELECT payload, final_payload FROM agent_proposals WHERE application_id = ? AND action = 'voice.clarifications'
           AND status = 'approved' AND shadow = 0 ORDER BY decided_at DESC, rowid DESC""", (application_id,)).fetchall()
    for row in rows:
        payload = json.loads(row["final_payload"] or row["payload"] or "{}")
        if payload.get("decision_id") != decision_id:
            continue
        questions = [{key: item.get(key) for key in ("criterion_id", "label", "prompt", "rubric", "result_id", "guide_digest")}
                     for item in payload.get("questions") or [] if isinstance(item, dict) and str(item.get("prompt") or "").strip()]
        return questions[:max(0, min(3, MAX_QUESTIONS - core))]
    return []


def clarifications_pending(connection, application_id):
    """Is a visible (non-shadow) follow-up set still waiting for a recruiter's decision?"""
    return connection.execute(
        "SELECT 1 FROM agent_proposals WHERE application_id = ? AND action = 'voice.clarifications' AND status = 'pending' AND shadow = 0",
        (application_id,)).fetchone() is not None


def clarification_state(connection, application_id):
    """What the recruiter should see about follow-ups. Only 'pending' blocks the link; everything else issues core questions
    (plus the approved set, if any). A failed set carries its reason."""
    row = connection.execute(
        """SELECT status, last_error, reason, payload, final_payload FROM agent_proposals
           WHERE application_id = ? AND action = 'voice.clarifications' AND shadow = 0 ORDER BY created_at DESC, rowid DESC LIMIT 1""",
        (application_id,)).fetchone()
    if row is None:
        return {"status": "none"}
    if row["status"] == "pending":
        return {"status": "pending"}
    if row["status"] == "approved":
        payload = json.loads(row["final_payload"] or row["payload"] or "{}")
        return {"status": "approved", "count": len(payload.get("questions") or [])}
    if row["status"] == "failed":
        return {"status": "failed", "reason": row["last_error"] or row["reason"] or "The follow-up questions could not be prepared. Core questions only."}
    return {"status": "discarded" if row["status"] == "rejected" else "none"}


def _starts(connection, session_id):
    return {row["question_index"]: row for row in connection.execute(
        "SELECT * FROM assessment_question_starts WHERE session_id = ?", (session_id,))}


def _version(row):
    if row is None:
        return None
    return dict(row) | {"questions": json.loads(row["questions"]), "settings": version_settings(row)}


def _latest_version(connection, opening, *, published=False, round_id=None):
    """Latest question set of a voice round (the plan's first voice round when none is named)."""
    round_ = voice_round(connection, opening, round_id)
    return None if round_ is None else latest_voice_version(connection, opening, round_["id"], published=published)


_shortlist_decision = shortlist_decision


def _round_session(connection, application_id, round_id):
    return connection.execute(
        """SELECT s.* FROM assessment_sessions s JOIN assessment_versions v ON v.id = s.assessment_id
           WHERE s.application_id = ? AND v.round_id = ? ORDER BY s.rowid DESC LIMIT 1""", (application_id, round_id),
    ).fetchone()


def _answer_metadata(connection, session_id):
    return [dict(row) for row in connection.execute(
        """SELECT a.question_index, a.mime_type, a.duration_ms, a.saved_at, a.attempts,
           (SELECT u.attempt_id FROM assessment_upload_attempts u WHERE u.session_id=a.session_id
            AND u.question_index=a.question_index AND u.digest=a.digest ORDER BY u.rowid DESC LIMIT 1) AS attempt_id
           FROM assessment_answers a WHERE a.session_id = ? ORDER BY a.question_index""", (session_id,),
    )]


def _public_session(connection, session, version, *, candidate=False):
    settings = version_settings(version)
    questions = session_questions(version, session)
    reveal = settings["prep_seconds"] is not None and session["response_mode"] == "audio"
    starts = _starts(connection, session["id"]) if reveal else {}
    now = time.time()
    items = []
    for index, question in enumerate(questions):
        start = starts.get(index)
        item = {"text": question["text"] if not (candidate and reveal and start is None) else None}
        # Core questions carry no flag, so a session without follow-ups looks exactly as it did before this feature.
        if question["kind"] == "followup":
            item["kind"] = "followup"
            if not candidate:
                item |= {"criterion_id": question["criterion_id"], "criterion": question["label"]}
        if reveal:
            deadline = effective_deadline(connection, session["id"], index, settings, start) if start else None
            item |= {"started_epoch": start["started_epoch"] if start else None, "deadline_epoch": deadline,
                     "time_over": bool(deadline and now > deadline)}
        items.append(item)
        recovery = recovery_for(connection, session["id"], index)
        item["max_attempts"] = settings["max_attempts"] + (recovery["extra_attempts"] if recovery else 0) if settings["max_attempts"] is not None else None
    mode = session_mode(session, version)
    return {
        **{key: session[key] for key in ("id", "assessment_id", "created_at", "consent_at", "submitted_at", "expires_at")},
        "questions": items,
        "answers": _answer_metadata(connection, session["id"]) if session["response_mode"] == "audio" else
            [dict(row) for row in connection.execute("SELECT question_index, response, saved_at FROM assessment_text_answers WHERE session_id=? ORDER BY question_index", (session["id"],))],
        "max_recording_seconds": settings["max_recording_seconds"],
        "max_attempts": settings["max_attempts"],
        "prep_seconds": settings["prep_seconds"] if reveal else None,
        "reveal_on_start": reveal,
        "identity_mode": mode,
        "response_mode": session["response_mode"],
        "photos": photo_ready(connection, session["id"]) if mode == "photo" else None,
        "server_time": now,
    }


def _valid_audio(mime_type, audio):
    if mime_type == "audio/webm":
        return audio.startswith(b"\x1a\x45\xdf\xa3")
    if mime_type == "audio/ogg":
        return audio.startswith(b"OggS")
    if mime_type == "audio/mp4":
        return len(audio) >= 12 and audio[4:8] == b"ftyp"
    if mime_type in {"audio/wav", "audio/x-wav"}:
        return len(audio) >= 12 and audio[:4] == b"RIFF" and audio[8:12] == b"WAVE"
    return False


def issue_voice_link(connection, opening, application, replace, lower_to=None):
    """Create or replace a candidate's link to their current voice round; shared with emailed invitations."""
    opening_id, application_id = opening["id"], application["id"]
    decision = _shortlist_decision(connection, opening, application)
    # Invite to the voice round the candidate is in now; a candidate past it or in an interview round can't be invited.
    where = progress(connection, opening, application)
    round_ = connection.execute("SELECT * FROM hiring_rounds WHERE id = ? AND kind = 'async_voice'",
                                (where["current_round_id"],)).fetchone() if is_current(where, where["current_round_id"]) else None
    version = _latest_version(connection, opening, published=True, round_id=round_["id"]) if round_ else None
    if version is None or decision is None:
        raise WorkflowError(409, "An approved shortlist decision and published assessment are required.")
    session = connection.execute("SELECT * FROM assessment_sessions WHERE application_id = ? AND assessment_id = ?",
                                 (application_id, version["id"])).fetchone()
    if session and (session["submitted_at"] or session["decision_id"] != decision["id"]):
        raise WorkflowError(409, "This assessment already has a completed or superseded session. Review the existing assessment before arranging reassessment.")
    if session and not replace:
        raise WorkflowError(409, "A candidate link already exists. Choose to replace it if needed.")
    if clarifications_pending(connection, application_id):
        raise WorkflowError(409, "Clarification questions for this candidate are waiting for approval in Approvals.")
    usage.check_can_invite(connection, opening, application)
    settings = version_settings(version)
    if lower_to is not None and settings["identity_mode"] != "photo":
        raise WorkflowError(422, "Only photo checks can be lowered to an email code.")
    mode = lower_to or (session["identity_mode"] if session and session["identity_mode"] else settings["identity_mode"])
    if mode != "link" and template_approved(connection, opening_id) is None:
        raise WorkflowError(409, "Approve the verification code email for this opening first. It's on the voice round's tab.")
    token = secrets.token_urlsafe(32)
    expires = time.time() + settings["access_days"] * 24 * 60 * 60
    if session:
        session_id = session["id"]
        connection.execute("UPDATE assessment_sessions SET token_digest = ?, expires_at = ?, identity_mode = COALESCE(?, identity_mode) WHERE id = ?",
                           (token_digest(token), expires, lower_to, session_id))
        # A new link starts a new code check: the old link's verified browser no longer applies.
        connection.execute("DELETE FROM candidate_verifications WHERE session_id = ?", (session_id,))
    else:
        session_id = identifier()
        plan = [secrets.randbelow(len(slot_variants(question))) for question in json.loads(version["questions"])]
        # The approved follow-up set is frozen on the session here. It stays NULL when there is none.
        extra = approved_clarifications(connection, application_id, decision["id"], len(plan))
        connection.execute(
            """INSERT INTO assessment_sessions (id, opening_id, application_id, assessment_id, decision_id, token_digest, expires_at,
                   created_at, question_plan, identity_mode, clarifications) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (session_id, opening_id, application_id, version["id"], decision["id"], token_digest(token), expires, timestamp(),
             encode(plan), lower_to, encode(extra) if extra else None))
    return session_id, token, expires, version["id"]


class AudioAssessments:
    def __init__(self, database, mail=None):
        self.database = database
        self.mail = mail

    def state(self, actor, opening_id, round_id=None):
        with self.database.connect() as connection:
            opening = opening_for(connection, opening_id, actor)
            round_ = voice_round(connection, opening, round_id)
            if round_ is None:
                return {"round": None, "latest": None, "published": None, "participants": []}
            latest = _latest_version(connection, opening, round_id=round_["id"])
            published = _latest_version(connection, opening, published=True, round_id=round_["id"])
            participants, members = [], {}
            for application in connection.execute("SELECT * FROM applications WHERE opening_id = ? ORDER BY name, id", (opening_id,)):
                where = progress(connection, opening, application, members=members)
                session = _round_session(connection, application["id"], round_["id"])
                if not reached(where, round_["id"]) and session is None:
                    continue
                participant = {"application_id": application["id"], "name": application["name"],
                               "eligible": reached(where, round_["id"]), "invitable": is_current(where, round_["id"]), "session": None,
                               "follow_ups": clarification_state(connection, application["id"])}
                if session is not None:
                    version = one(connection, "SELECT * FROM assessment_versions WHERE id = ?", (session["assessment_id"],))
                    participant["session"] = _public_session(connection, session, version) | {
                        "identity_mode": session_mode(session, version), "lowered": bool(session["identity_mode"])}
                participants.append(participant)
            approved = template_approved(connection, opening_id)
            code_email = {"approved": dict(approved) if approved else None, "subject": CODE_SUBJECT.format(role=opening["title"]),
                          "body": CODE_BODY.format(name="<candidate name>", code="123456")}
            return {"round": public_round(round_), "latest": _version(latest), "published": _version(published), "participants": participants,
                    "code_email": code_email}

    def save_draft(self, actor, opening_id, questions, expected_version_id, justification, settings=None, round_id=None):
        settings = settings or AssessmentSettings()
        if not MIN_QUESTIONS <= len(questions) <= MAX_QUESTIONS:
            raise WorkflowError(422, f"Use between {MIN_QUESTIONS} and {MAX_QUESTIONS} questions.")
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            check_opening_state(opening, {"active"})
            if not opening["active_criteria_id"]:
                raise WorkflowError(409, "Approve the role profile before creating assessment questions.")
            round_ = voice_round(connection, opening, round_id)
            if round_ is None:
                raise WorkflowError(409, "This opening's hiring plan has no voice round.")
            latest = _latest_version(connection, opening, round_id=round_["id"])
            if (latest["id"] if latest else None) != expected_version_id:
                raise WorkflowError(409, "The question set changed. Refresh and review the current version.")
            revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM assessment_versions WHERE opening_id = ?",
                                          (opening_id,)).fetchone()[0]
            version_id = identifier()
            connection.execute(
                """INSERT INTO assessment_versions (id, opening_id, criteria_id, revision, questions, created_by, created_at, settings, round_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (version_id, opening_id, opening["active_criteria_id"], revision,
                 encode([item.model_dump() for item in questions]), actor, timestamp(), encode(settings.model_dump()), round_["id"]))
            audit(connection, opening_id, actor, "assessment.drafted", justification, None,
                  {"version_id": version_id, "revision": revision, "round_id": round_["id"], "question_count": len(questions),
                   "settings": settings.model_dump()})
            return _version(one(connection, "SELECT * FROM assessment_versions WHERE id = ?", (version_id,)))

    def publish(self, actor, opening_id, version_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"active"})
            version = connection.execute("SELECT round_id FROM assessment_versions WHERE id = ? AND opening_id = ?",
                                         (version_id, opening_id)).fetchone()
            latest = _latest_version(connection, opening, round_id=version["round_id"]) if version else None
            if latest is None or latest["id"] != version_id:
                raise WorkflowError(409, "Publish the current question set for the approved role criteria.")
            if latest["approved_at"] is None:
                # Published questions define a cohort. Changing them after links exist would invalidate
                # its approved shortlist and move candidates who already passed back into the round.
                if connection.execute("""SELECT 1 FROM assessment_sessions s JOIN assessment_versions v ON v.id = s.assessment_id
                                         WHERE v.round_id = ? AND v.criteria_id = ? LIMIT 1""",
                                      (version["round_id"], latest["criteria_id"])).fetchone():
                    raise WorkflowError(409, "Candidates already have sessions in this voice round. Keep the published questions for this cohort.")
                connection.execute("UPDATE assessment_versions SET approved_by = ?, approved_at = ? WHERE id = ?",
                                   (actor, timestamp(), version_id))
                audit(connection, opening_id, actor, "assessment.published", justification, None, {"version_id": version_id})
            return _version(one(connection, "SELECT * FROM assessment_versions WHERE id = ?", (version_id,)))

    def issue_link(self, actor, opening_id, application_id, replace, justification, lower_to=None):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            application = application_for(connection, opening_id, application_id)
            session_id, token, expires, version_id = issue_voice_link(connection, opening, application, replace, lower_to)
            audit(connection, opening_id, actor, "assessment.link_issued", justification, None,
                  {"session_id": session_id, "assessment_id": version_id} | ({"identity_mode": lower_to} if lower_to else {}),
                  application_id=application_id)
            if lower_to:
                audit(connection, opening_id, actor, "identity.mode_lowered", justification, {"identity_mode": "photo"},
                      {"session_id": session_id, "identity_mode": lower_to}, application_id=application_id)
            return {"session_id": session_id, "path": "/assessment/" + token, "expires_at": expires}

    @staticmethod
    def _access(connection, token, *, mutable=False, browser=None, verify=True):
        session = connection.execute("SELECT * FROM assessment_sessions WHERE token_digest = ? AND expires_at > ?",
                                     (token_digest(token), time.time())).fetchone()
        if session is None:
            raise InvalidAssessmentLink()
        opening = one(connection, "SELECT * FROM openings WHERE id = ?", (session["opening_id"],))
        application = application_for(connection, opening["id"], session["application_id"])
        version = one(connection, "SELECT * FROM assessment_versions WHERE id = ?", (session["assessment_id"],))
        if not any(row["id"] == version["round_id"] for row in active_rounds(connection, opening)):
            raise InvalidAssessmentLink()
        if mutable or not session["submitted_at"]:
            decision = _shortlist_decision(connection, opening, application)
            if opening["state"] != "active" or decision is None or decision["id"] != session["decision_id"] or version["criteria_id"] != opening["active_criteria_id"]:
                raise WorkflowError(409, "This assessment is no longer available. Contact the recruiting team.")
            if not is_current(progress(connection, opening, application), version["round_id"]):
                raise WorkflowError(409, "This assessment is on hold or no longer current. Contact the recruiting team.")
            current_version = latest_voice_version(connection, opening, version["round_id"], published=True)
            if current_version is None or current_version["id"] != version["id"]:
                raise WorkflowError(409, "This assessment version is no longer current. Contact the recruiting team.")
        if verify:
            require_browser(connection, session, version, browser)
        return session, opening, application, version

    def candidate_state(self, token, browser=None):
        from .candidate_status import status_for
        with self.database.connect() as connection:
            session, opening, application, version = self._access(connection, token, verify=False)
            mode = session_mode(session, version)
            if mode != "link" and not browser_verified(connection, session, browser):
                # Before the code check, show only what the person needs to ask for a code.
                row = verification(connection, session["id"])
                return {"verification_required": True, "identity_mode": mode, "role_title": opening["title"],
                        "email_hint": mask_email(application["email"]), "submitted_at": session["submitted_at"],
                        "support_email": opening["support_email"],
                        "code_active": bool(row and row["code_digest"] and row["code_expires"] > time.time()
                                            and row["attempts"] < CODE_ATTEMPTS)}
            return _public_session(connection, session, version, candidate=True) | {
                "role_title": opening["title"], "candidate_name": application["name"], "verification_required": False} | status_for(connection, opening, application)

    @staticmethod
    def _locked_verification(connection, session_id):
        return connection.execute(f"SELECT * FROM candidate_verifications WHERE session_id = ?{connection.row_lock}",
                                  (session_id,)).fetchone()

    def send_code(self, token):
        """Email a fresh code. The record follows what the provider actually did.

        1. Request (one transaction): checks and limits, then the send is reserved in send_times and audited as
           identity.code_requested. The reservation counts toward the hourly limit, so parallel clicks can't exceed it.
        2. Provider call, outside any transaction (synchronous: the provider answers or the call fails or times out).
        3. Outcome (second transaction):
           - accepted: the new code becomes the active one; audited as identity.code_sent with the provider reference.
           - failed (provider refused): nothing was sent. The reservation is released, so it doesn't use up a send, and
             the previous code, if any, stays as it was. Audited as identity.code_send_failed; FAILED_SENDS_PER_HOUR
             caps these so a refused address can't drive unbounded provider calls.
           - uncertain (timeout, no usable reply): the email may still arrive, so the code is activated and the send
             keeps counting toward the hourly limit. Audited as identity.code_send_uncertain.
        A crash between steps leaves the reservation counted and no new code active: safe, and still bounded.
        """
        now = time.time()
        code = f"{secrets.randbelow(10 ** 6):06d}"
        with self.database.connect(write=True) as connection:
            session, opening, application, version = self._access(connection, token, verify=False)
            if session_mode(session, version) == "link":
                raise WorkflowError(409, "This assessment doesn't use a code.")
            if template_approved(connection, opening["id"]) is None or not application["email"]:
                raise WorkflowError(409, "Codes can't be sent for this assessment yet. Contact the recruiting team.")
            if self.mail is None or (dispatch_paused(connection) and not getattr(self.mail, "local", False)):
                raise WorkflowError(503, "We can't send codes right now. Contact the recruiting team.")
            # Create the row first so the locked read below serialises concurrent requests on PostgreSQL too.
            connection.execute("INSERT INTO candidate_verifications (session_id) VALUES (?) ON CONFLICT(session_id) DO NOTHING",
                               (session["id"],))
            row = self._locked_verification(connection, session["id"])
            recent = [moment for moment in json.loads(row["send_times"]) if moment > now - 3600]
            if len(recent) >= SENDS_PER_HOUR:
                raise WorkflowError(429, f"We've sent {SENDS_PER_HOUR} codes in the last hour. Use the latest one, or try again later.")
            if recent_send_failures(connection, opening["id"], application["id"], "identity.code_send_failed", now) >= FAILED_SENDS_PER_HOUR:
                raise WorkflowError(429, SEND_FAILURES_EXHAUSTED)
            connection.execute("UPDATE candidate_verifications SET send_times = ? WHERE session_id = ?",
                               (encode(recent + [now]), session["id"]))
            audit(connection, opening["id"], "system:identity", "identity.code_requested",
                  "Verification code requested (template approved for this opening)",
                  None, {"session_id": session["id"], "send": len(recent) + 1}, application_id=application["id"])
            message = {"recipient": application["email"], "subject": CODE_SUBJECT.format(role=opening["title"]),
                       "body": CODE_BODY.format(name=application["name"], code=code), "thread_token": secrets.token_hex(8)}
            session_id, opening_id, application_id, email = session["id"], opening["id"], application["id"], application["email"]
        outcome, reference = deliver_code(self.mail, message)
        with self.database.connect(write=True) as connection:
            row = self._locked_verification(connection, session_id)
            present = row is not None and connection.execute("SELECT 1 FROM applications WHERE id = ?", (application_id,)).fetchone()
            if present and outcome == "failed":
                times = json.loads(row["send_times"])
                if now in times:
                    times.remove(now)
                connection.execute("UPDATE candidate_verifications SET send_times = ? WHERE session_id = ?", (encode(times), session_id))
                audit(connection, opening_id, "system:identity", "identity.code_send_failed", "The email provider refused the verification email",
                      None, {"session_id": session_id}, application_id=application_id)
            elif present:
                # A newer request that already settled keeps its code: only the latest request's code is ever active.
                connection.execute("""UPDATE candidate_verifications SET code_digest = ?, code_expires = ?, attempts = 0
                    WHERE session_id = ? AND (code_expires IS NULL OR code_expires <= ?)""",
                    (token_digest(code), now + CODE_SECONDS, session_id, now + CODE_SECONDS))
                if outcome == "accepted":
                    audit(connection, opening_id, "system:identity", "identity.code_sent", "The email provider accepted the verification email",
                          None, {"session_id": session_id, "provider_reference": reference}, application_id=application_id)
                else:
                    audit(connection, opening_id, "system:identity", "identity.code_send_uncertain",
                          "The email provider did not confirm the verification email; it may still arrive",
                          None, {"session_id": session_id}, application_id=application_id)
        if outcome == "failed":
            raise WorkflowError(502, SEND_FAILED)
        if outcome == "uncertain":
            raise WorkflowError(504, SEND_UNCERTAIN)
        return {"sent": True, "email_hint": mask_email(email), "expires_in": CODE_SECONDS}

    def verify_code(self, token, code):
        """Check a code. Returns a browser token for the cookie that every later candidate request needs."""
        now = time.time()
        browser = secrets.token_urlsafe(32)
        problem = None
        with self.database.connect(write=True) as connection:
            session, opening, _, version = self._access(connection, token, verify=False)
            row = verification(connection, session["id"])
            if session_mode(session, version) == "link":
                problem = WorkflowError(409, "This assessment doesn't use a code.")
            elif row is None or row["code_digest"] is None:
                problem = WorkflowError(409, "Ask for a code first.")
            elif row["attempts"] >= CODE_ATTEMPTS:
                problem = WorkflowError(429, "Too many wrong codes. Ask for a new code.")
            elif row["code_expires"] <= now:
                problem = WorkflowError(409, "This code has expired. Ask for a new one.")
            elif not hmac.compare_digest(row["code_digest"], token_digest(code.strip())):
                attempts = row["attempts"] + 1
                connection.execute("UPDATE candidate_verifications SET attempts = ? WHERE session_id = ?", (attempts, session["id"]))
                if attempts >= CODE_ATTEMPTS:
                    audit(connection, opening["id"], "system:identity", "identity.code_locked", "Too many wrong codes", None,
                          {"session_id": session["id"]}, application_id=session["application_id"])
                left = CODE_ATTEMPTS - attempts
                problem = WorkflowError(422, f"That code isn't right. {left} {'try' if left == 1 else 'tries'} left." if left else
                                             "That code isn't right. Ask for a new code.")
            else:
                connection.execute("""UPDATE candidate_verifications SET code_digest = NULL, code_expires = NULL, verified_at = ?,
                    browser_digest = ?, browser_expires = ? WHERE session_id = ?""",
                    (timestamp(), token_digest(browser), now + BROWSER_SECONDS, session["id"]))
                audit(connection, opening["id"], "candidate:assessment", "identity.code_verified", "Candidate entered the emailed code",
                      None, {"session_id": session["id"]}, application_id=session["application_id"])
        if problem:
            raise problem
        return browser

    def consent(self, token, accepted, browser=None, photos=False):
        if not accepted:
            raise WorkflowError(422, "Recording consent is required to start the assessment.")
        with self.database.connect(write=True) as connection:
            session, opening, _, version = self._access(connection, token, mutable=True, browser=browser)
            photo_mode = session_mode(session, version) == "photo"
            if photo_mode and not photos:
                raise WorkflowError(422, "This assessment needs your consent to the identity photos as well.")
            if not session["consent_at"]:
                connection.execute("UPDATE assessment_sessions SET consent_at = ? WHERE id = ?", (timestamp(), session["id"]))
                audit(connection, opening["id"], "candidate:assessment", "assessment.recording_consent", "Candidate accepted recording consent",
                      None, {"session_id": session["id"]} | ({"photos": True} if photo_mode else {}), application_id=session["application_id"])
        return self.candidate_state(token, browser)

    @classmethod
    def _answer_access(cls, connection, token, question_index, browser=None):
        session, opening, _, version = cls._access(connection, token, mutable=True, browser=browser)
        if session["submitted_at"] or not session["consent_at"]:
            raise WorkflowError(409, "Accept recording consent before saving answers. Submitted assessments are locked.")
        if not 0 <= question_index < core_count(version) + len(follow_ups(session)):
            raise WorkflowError(404, "Question not found.")
        require_identity_photos(connection, session, version)
        return session, opening, version

    def start_question(self, token, question_index, browser=None):
        """Reveal one question and start its clock. Starting again returns the same question and deadline."""
        with self.database.connect(write=True) as connection:
            session, opening, version = self._answer_access(connection, token, question_index, browser)
            if version_settings(version)["prep_seconds"] is not None and question_index not in _starts(connection, session["id"]):
                connection.execute("INSERT INTO assessment_question_starts (session_id, question_index, started_at, started_epoch) VALUES (?, ?, ?, ?)",
                                   (session["id"], question_index, timestamp(), time.time()))
                audit(connection, opening["id"], "candidate:assessment", "assessment.question_started", "Candidate revealed a question",
                      None, {"session_id": session["id"], "question_index": question_index}, application_id=session["application_id"])
        return self.candidate_state(token, browser)

    @staticmethod
    def _within_deadline(connection, session, version, question_index, grace=0):
        settings = version_settings(version)
        if settings["prep_seconds"] is None:
            return None
        start = _starts(connection, session["id"]).get(question_index)
        if start is None:
            raise WorkflowError(409, "Start the question before recording an answer.")
        if time.time() > effective_deadline(connection, session["id"], question_index, settings, start) + grace:
            raise WorkflowError(409, "The time for this question is over.")
        return start

    def authorize_answer(self, token, question_index, browser=None, attempt_id=None):
        with self.database.connect() as connection:
            session, _, version = self._answer_access(connection, token, question_index, browser)
            if attempt_id and connection.execute("SELECT 1 FROM assessment_upload_attempts WHERE session_id=? AND question_index=? AND attempt_id=?",
                                                 (session["id"], question_index, attempt_id)).fetchone():
                return
            self._within_deadline(connection, session, version, question_index)

    def save_answer(self, token, question_index, mime_type, duration_ms, audio, browser=None, tab_switches=0, attempt_id=None):
        if len(audio) > MAX_AUDIO_BYTES or not _valid_audio(mime_type, audio):
            raise WorkflowError(422, "Upload a supported audio recording within the 20 MiB limit.")
        with self.database.connect(write=True) as connection:
            session, opening, version = self._answer_access(connection, token, question_index, browser)
            if session["response_mode"] != "audio":
                raise WorkflowError(409, "This assessment uses written responses.")
            digest = hashlib.sha256(audio).hexdigest()
            if attempt_id:
                previous_attempt = connection.execute("SELECT digest FROM assessment_upload_attempts WHERE session_id=? AND question_index=? AND attempt_id=?",
                                                      (session["id"], question_index, attempt_id)).fetchone()
                if previous_attempt:
                    if previous_attempt["digest"] != digest:
                        raise WorkflowError(409, "This attempt identifier belongs to a different recording.")
                    return _public_session(connection, session, version, candidate=True) | {
                        "role_title": opening["title"], "candidate_name": one(connection, "SELECT name FROM applications WHERE id=?", (session["application_id"],))["name"]}
            start = self._within_deadline(connection, session, version, question_index)
            settings = version_settings(version)
            if not 1 <= duration_ms <= settings["max_recording_seconds"] * 1000:
                raise WorkflowError(422, "Recording duration must be within the assessment time limit.")
            duration_ms = decoded_duration_ms(mime_type, audio, settings["max_recording_seconds"])
            if start is not None:
                connection.execute("""UPDATE assessment_question_starts SET tab_switches = CASE WHEN tab_switches > ? THEN tab_switches ELSE ? END
                       WHERE session_id = ? AND question_index = ?""",
                                   (max(0, min(1000, tab_switches)),) * 2 + (session["id"], question_index))
            previous = connection.execute("SELECT digest, attempts FROM assessment_answers WHERE session_id = ? AND question_index = ?",
                                          (session["id"], question_index)).fetchone()
            # Re-sending the same recording (a network retry) is not a new attempt.
            if previous is None or previous["digest"] != digest:
                attempts = 1 if previous is None else previous["attempts"] + 1
                recovery = recovery_for(connection, session["id"], question_index)
                maximum = settings["max_attempts"] + (recovery["extra_attempts"] if recovery else 0) if settings["max_attempts"] is not None else None
                if maximum is not None and attempts > maximum:
                    raise WorkflowError(409, f"You have already saved {maximum} recordings for this question, "
                                             "which is the limit for this assessment.")
                connection.execute("""INSERT INTO assessment_answers
                    (session_id, question_index, mime_type, duration_ms, audio, digest, saved_at, attempts) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(session_id, question_index) DO UPDATE SET mime_type = excluded.mime_type,
                    duration_ms = excluded.duration_ms, audio = excluded.audio, digest = excluded.digest, saved_at = excluded.saved_at,
                    attempts = excluded.attempts""",
                    (session["id"], question_index, mime_type, duration_ms, blobs.inline(connection, audio), digest, timestamp(), attempts))
                blobs.attach(connection, blobs.AUDIO, (session["id"], question_index), audio, mime_type)
                audit(connection, opening["id"], "candidate:assessment", "assessment.answer_saved", "Candidate saved an audio answer",
                      None, {"session_id": session["id"], "question_index": question_index, "attempt": attempts},
                      application_id=session["application_id"])
            if attempt_id:
                connection.execute("INSERT INTO assessment_upload_attempts VALUES (?, ?, ?, ?, ?)",
                                   (session["id"], question_index, attempt_id, digest, timestamp()))
        return self.candidate_state(token, browser)

    def save_capture(self, token, kind, question_index, image, browser=None, attempt_id=None):
        """Store an ID photo, a selfie or a webcam still taken in the browser (photo mode only)."""
        if kind not in {"id_document", "selfie", "answer_still"}:
            raise WorkflowError(404, "Unknown photo type.")
        if not valid_jpeg(image):
            raise WorkflowError(422, "Send a JPEG photo of at most 500 KB.")
        with self.database.connect(write=True) as connection:
            session, opening, _, version = self._access(connection, token, mutable=True, browser=browser)
            if session_mode(session, version) != "photo":
                raise WorkflowError(409, "This assessment doesn't use photos.")
            if session["submitted_at"] or not session["consent_at"]:
                raise WorkflowError(409, "Accept the consent first. Submitted assessments are locked.")
            if kind == "answer_still":
                require_identity_photos(connection, session, version)
                if question_index is None or not 0 <= question_index < core_count(version) + len(follow_ups(session)):
                    raise WorkflowError(404, "Question not found.")
                self._within_deadline(connection, session, version, question_index, grace=60)
                if attempt_id and connection.execute("""SELECT 1 FROM identity_captures c JOIN capture_attempts a ON a.capture_id=c.id
                    WHERE c.session_id=? AND c.question_index=? AND c.digest=? AND a.attempt_id=?""",
                    (session["id"], question_index, hashlib.sha256(image).hexdigest(), attempt_id)).fetchone():
                    return {"stored": True}
                taken = connection.execute("""SELECT COUNT(*) FROM identity_captures c LEFT JOIN capture_attempts a ON a.capture_id=c.id
                    WHERE c.session_id=? AND c.kind='answer_still' AND c.question_index=? AND (? IS NULL OR a.attempt_id=?)""",
                    (session["id"], question_index, attempt_id, attempt_id)).fetchone()[0]
                if taken >= STILLS_PER_QUESTION:
                    return {"stored": False}
            else:
                if _starts(connection, session["id"]) or _answer_metadata(connection, session["id"]):
                    raise WorkflowError(409, "Your ID photo and selfie are locked once the first question starts.")
                question_index = None
                connection.execute("DELETE FROM identity_captures WHERE session_id = ? AND kind = ?", (session["id"], kind))
                audit(connection, opening["id"], "candidate:assessment", "identity.photo_taken", "Candidate took an identity photo", None,
                      {"session_id": session["id"], "kind": kind}, application_id=session["application_id"])
            capture_id = identifier()
            connection.execute("INSERT INTO identity_captures VALUES (?, ?, ?, ?, 'image/jpeg', ?, ?, ?)",
                               (capture_id, session["id"], kind, question_index, blobs.inline(connection, image),
                                hashlib.sha256(image).hexdigest(), timestamp()))
            blobs.attach(connection, blobs.IDENTITY_IMAGES, (capture_id,), image, "image/jpeg")
            if kind == "answer_still" and attempt_id:
                connection.execute("INSERT INTO capture_attempts VALUES (?, ?)", (capture_id, attempt_id))
        return {"stored": True}

    def submit(self, token, browser=None):
        with self.database.connect(write=True) as connection:
            session, opening, application, version = self._access(connection, token, browser=browser)
            if not session["submitted_at"]:
                saved = {answer["question_index"] for answer in _public_session(connection, session, version)["answers"]}
                settings = version_settings(version)
                starts = _starts(connection, session["id"]) if settings["prep_seconds"] is not None and session["response_mode"] == "audio" else {}
                # With timed questions, a question whose time ran out without an answer counts as unanswered.
                # Only core questions are required. A follow-up the candidate skips never blocks submission.
                done = all(index in saved or (index in starts and time.time() > effective_deadline(connection, session["id"], index, settings, starts[index]))
                           for index in range(core_count(version)))
                if not session["consent_at"] or not done:
                    raise WorkflowError(409, "Save an answer to every question before submitting.")
                require_identity_photos(connection, session, version)
                submitted_at = timestamp()
                connection.execute("UPDATE assessment_sessions SET submitted_at = ? WHERE id = ?", (submitted_at, session["id"]))
                usage.record(connection, opening["id"], application["id"])
                connection.execute("""INSERT INTO assessment_analysis (session_id, question_index, operation_id)
                    SELECT session_id, question_index, 'assessment:' || session_id || ':' || question_index
                    FROM assessment_answers WHERE session_id = ? ON CONFLICT DO NOTHING""",
                    (session["id"],))   # follow-up answers get rows too. The worker evaluates them apart from the core score.
                audit(connection, opening["id"], "candidate:assessment", "assessment.submitted", "Candidate submitted the completed assessment",
                      None, {"session_id": session["id"]}, application_id=session["application_id"])
                if opening["candidate_access_mode"] == "email_code":
                    from .notices import receipt
                    receipt(connection, opening, application, "assessment", session["id"], submitted_at, "assessment")
        return self.candidate_state(token, browser)

    def accommodation(self, actor, opening_id, session_id, reason):
        """Approve the same question set as a human-marked written alternative."""
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"active", "paused"})
            session = one(connection, "SELECT * FROM assessment_sessions WHERE id=? AND opening_id=?", (session_id, opening_id))
            if session["submitted_at"] or _answer_metadata(connection, session_id) or _starts(connection, session_id):
                raise WorkflowError(409, "Approve the alternative before recorded work or question timers begin.")
            if not template_approved(connection, opening_id):
                raise WorkflowError(409, "Approve the verification email before granting the written alternative.")
            if session["response_mode"] == "text":
                return {"response_mode": "text"}
            connection.execute("""UPDATE assessment_sessions SET response_mode='text', identity_mode='email_code',
                accommodation_by=?, accommodation_reason=?, consent_at=NULL WHERE id=?""", (actor, reason, session_id))
            connection.execute("DELETE FROM candidate_verifications WHERE session_id=?", (session_id,))
            audit(connection, opening_id, actor, "assessment.accommodation_approved", reason, None,
                  {"session_id": session_id, "response_mode": "text", "assessment_method": "Human review of the published rubric"},
                  application_id=session["application_id"])
        return {"response_mode": "text"}

    def save_text(self, token, question_index, response, browser=None):
        response = response.strip()
        if not 1 <= len(response) <= 8000:
            raise WorkflowError(422, "Enter a written response of up to 8,000 characters.")
        with self.database.connect(write=True) as connection:
            session, opening, version = self._answer_access(connection, token, question_index, browser)
            if session["response_mode"] != "text":
                raise WorkflowError(409, "This assessment requires recorded answers.")
            connection.execute("""INSERT INTO assessment_text_answers(session_id,question_index,response,saved_at) VALUES (?,?,?,?)
                ON CONFLICT(session_id,question_index) DO UPDATE SET response=excluded.response,saved_at=excluded.saved_at""",
                (session["id"], question_index, response, timestamp()))
            audit(connection, opening["id"], "candidate:assessment", "assessment.text_saved", "Candidate saved written alternative",
                  None, {"session_id": session["id"], "question_index": question_index}, application_id=session["application_id"])
        return self.candidate_state(token, browser)

    def recover(self, actor, opening_id, session_id, question_index, extra_seconds, extra_attempts, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active", "paused"})
            session = one(connection, "SELECT * FROM assessment_sessions WHERE id=? AND opening_id=?", (session_id, opening_id))
            version = one(connection, "SELECT * FROM assessment_versions WHERE id=?", (session["assessment_id"],))
            if session["submitted_at"] or not (extra_seconds or extra_attempts):
                raise WorkflowError(409, "Recover an unsubmitted assessment with an extension or an additional attempt.")
            if question_index is not None:
                if not 0 <= question_index < core_count(version) + len(follow_ups(session)):
                    raise WorkflowError(404, "Question not found.")
                previous = recovery_for(connection, session_id, question_index)
                extension = previous["deadline_extension"] if previous else 0
                start = _starts(connection, session_id).get(question_index)
                settings = version_settings(version)
                if start and settings["prep_seconds"] is not None:
                    extension += max(0, int(time.time() - effective_deadline(connection, session_id, question_index, settings, start)) + 1)
                connection.execute("""INSERT INTO assessment_recovery VALUES (?,?,?,?)
                    ON CONFLICT(session_id,question_index) DO UPDATE SET deadline_extension=excluded.deadline_extension,
                    extra_attempts=assessment_recovery.extra_attempts+excluded.extra_attempts""",
                    (session_id, question_index, extension + extra_seconds, extra_attempts))
            elif extra_attempts:
                raise WorkflowError(422, "Select the question that needs a replacement attempt.")
            expires = max(time.time(), session["expires_at"]) + extra_seconds if extra_seconds else session["expires_at"]
            connection.execute("UPDATE assessment_sessions SET expires_at=? WHERE id=?", (expires, session_id))
            audit(connection, opening_id, actor, "assessment.recovery_granted", justification,
                  {"expires_at": session["expires_at"]}, {"session_id": session_id, "question_index": question_index,
                  "expires_at": expires, "extra_seconds": extra_seconds, "extra_attempts": extra_attempts}, application_id=session["application_id"])
        return {"expires_at": expires}

    def candidate_audio(self, token, question_index, browser=None):
        with self.database.connect() as connection:
            session, _, _, _ = self._access(connection, token, browser=browser)
            return self._audio(connection, session["id"], question_index)

    def staff_audio(self, actor, opening_id, session_id, question_index):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            session = one(connection, "SELECT id, submitted_at FROM assessment_sessions WHERE id = ? AND opening_id = ?", (session_id, opening_id))
            if not session["submitted_at"]:
                raise WorkflowError(409, "Audio review becomes available after candidate submission.")
            return self._audio(connection, session_id, question_index)

    @staticmethod
    def _audio(connection, session_id, question_index):
        row = one(connection, f"SELECT {blobs.select_columns(connection, blobs.AUDIO)}, mime_type FROM assessment_answers WHERE session_id = ? AND question_index = ?",
                  (session_id, question_index))
        return blobs.read(connection, blobs.AUDIO, row), row["mime_type"]
