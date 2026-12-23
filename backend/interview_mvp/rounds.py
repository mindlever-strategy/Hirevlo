"""Phase B round types: knock-out questions, written tests, take-home assignments, manual steps and interview scorecards.

Each round's content (questions, brief, scorecard areas, instructions) is drafted, published by the hiring
manager and then locked. Candidates answer knock-out questions, written tests and take-home assignments on
a private link, like the voice round. Machines only mark what is safe to mark: multiple-choice answers and
knock-out rules. A failed knock-out is held for a person to review, never rejected automatically. Moving a
candidate on is a recorded human decision in ``plans.HiringPlans.decide``.
"""

import json
import secrets
import time
from datetime import datetime, timezone
from typing import Annotated, Literal, Union

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from .scanning import NoScanner, file_problem
from .assessment import InvalidAssessmentLink
from .candidate_access import browser_allowed, require_browser, verification_prompt
from .identity import template_approved
from . import blobs, usage
from .database import WorkflowError, audit, encode, identifier, one, timestamp
from .plans import active_rounds, is_current, progress, public_round, reached
from .security import token_digest
from .workflow import application_for, check_opening_state, opening_for


CANDIDATE_KINDS = {"knockout", "written_test", "take_home"}
CONTENT_KINDS = CANDIDATE_KINDS | {"live_interview", "manual_step"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
GRACE_SECONDS = 30
Short = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Long = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
Brief = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=8000)]
Strict = ConfigDict(extra="forbid")


class KnockoutQuestion(BaseModel):
    model_config = Strict
    text: Long
    type: Literal["yes_no", "number"]
    required: Literal["yes", "no"] | None = None
    minimum: float | None = None
    maximum: float | None = None

    @model_validator(mode="after")
    def rule_matches_type(self):
        if self.type == "yes_no" and (self.required is None or self.minimum is not None or self.maximum is not None):
            raise ValueError("A yes/no question needs the required answer only.")
        if self.type == "number" and (self.required is not None or (self.minimum is None and self.maximum is None)
                                      or (self.minimum is not None and self.maximum is not None and self.minimum > self.maximum)):
            raise ValueError("A number question needs a valid minimum, maximum or both.")
        return self


class KnockoutContent(BaseModel):
    model_config = Strict
    questions: Annotated[list[KnockoutQuestion], Field(min_length=1, max_length=10)]
    access_days: int = Field(7, ge=1, le=14)


class ChoiceQuestion(BaseModel):
    model_config = Strict
    type: Literal["choice"]
    text: Long
    options: Annotated[list[Short], Field(min_length=2, max_length=6)]
    correct: int = Field(ge=0)

    @model_validator(mode="after")
    def correct_is_an_option(self):
        if self.correct >= len(self.options):
            raise ValueError("The correct answer must be one of the options.")
        return self


class ShortQuestion(BaseModel):
    model_config = Strict
    type: Literal["short"]
    text: Long
    rubric: Long
    points: int = Field(ge=1, le=10)


class WrittenTestContent(BaseModel):
    model_config = Strict
    questions: Annotated[list[Annotated[Union[ChoiceQuestion, ShortQuestion], Field(discriminator="type")]], Field(min_length=1, max_length=40)]
    time_limit_minutes: int = Field(30, ge=5, le=180)
    pass_mark: int = Field(60, ge=0, le=100)
    access_days: int = Field(7, ge=1, le=14)


class TakeHomeContent(BaseModel):
    model_config = Strict
    brief: Brief
    rubric: Brief
    allow_upload: bool = True
    due_days: int = Field(5, ge=1, le=14)


class ScorecardContent(BaseModel):
    model_config = Strict
    focus_areas: Annotated[list[Short], Field(min_length=1, max_length=8)]
    duration_minutes: int = Field(45, ge=15, le=180)

    @model_validator(mode="after")
    def areas_are_distinct(self):
        if len({area.casefold() for area in self.focus_areas}) != len(self.focus_areas):
            raise ValueError("Focus areas must be different from each other.")
        return self


class ManualContent(BaseModel):
    model_config = Strict
    instructions: Brief


CONTENT_MODELS = {"knockout": KnockoutContent, "written_test": WrittenTestContent, "take_home": TakeHomeContent,
                  "live_interview": ScorecardContent, "manual_step": ManualContent}


def parse_content(kind, raw):
    try:
        return CONTENT_MODELS[kind].model_validate(raw)
    except ValidationError as error:
        first = error.errors()[0]
        raise WorkflowError(422, "Check the round content: " + first.get("msg", "invalid value").removeprefix("Value error, ")) from None


def published_content(connection, round_id):
    row = connection.execute("""SELECT * FROM round_content WHERE round_id = ? AND approved_at IS NOT NULL
                                ORDER BY revision DESC LIMIT 1""", (round_id,)).fetchone()
    return row


def scorecard_areas(connection, round_id):
    row = published_content(connection, round_id)
    return json.loads(row["content"])["focus_areas"] if row else None


def _content(row):
    return None if row is None else {key: row[key] for key in ("id", "revision", "created_at", "approved_at")} | {"content": json.loads(row["content"])}


def _public_content(kind, content):
    """What the candidate may see: no correct answers, knock-out rules or points they could game."""
    if kind == "knockout":
        return {"questions": [{"text": item["text"], "type": item["type"]} for item in content["questions"]]}
    if kind == "written_test":
        return {"questions": [{"type": item["type"], "text": item["text"]} | ({"options": item["options"]} if item["type"] == "choice" else {"points": item["points"]})
                              for item in content["questions"]],
                "time_limit_minutes": content["time_limit_minutes"]}
    return {"brief": content["brief"], "rubric": content["rubric"], "allow_upload": content["allow_upload"]}


def _clean_answers(kind, content, answers):
    """Validate a candidate's answers against the published content; unknown or malformed entries are refused."""
    if not isinstance(answers, dict):
        raise WorkflowError(422, "Answers must be a set of question numbers and responses.")
    cleaned = {}
    if kind == "take_home":
        for key, value in answers.items():
            if key not in {"notes", "link"} or not isinstance(value, str) or len(value) > (8000 if key == "notes" else 500):
                raise WorkflowError(422, "Send notes (up to 8000 characters) and an optional link (up to 500).")
            value = value.strip()
            if key == "link" and value and not value.startswith("https://"):
                raise WorkflowError(422, "Links must start with https://.")
            if value:
                cleaned[key] = value
        return cleaned
    questions = content["questions"]
    for key, value in answers.items():
        if not key.isdigit() or int(key) >= len(questions):
            raise WorkflowError(422, "Answer only the questions in this round.")
        question = questions[int(key)]
        if value is None or value == "":
            continue
        if question["type"] == "yes_no" and value not in {"yes", "no"}:
            raise WorkflowError(422, "Answer yes or no.")
        if question["type"] == "number" and (isinstance(value, bool) or not isinstance(value, (int, float)) or abs(value) > 1e9):
            raise WorkflowError(422, "Answer with a number.")
        if question["type"] == "choice" and (isinstance(value, bool) or not isinstance(value, int) or not 0 <= value < len(question["options"])):
            raise WorkflowError(422, "Choose one of the options.")
        if question["type"] == "short" and (not isinstance(value, str) or len(value) > 4000):
            raise WorkflowError(422, "Short answers can be up to 4000 characters.")
        cleaned[key] = value.strip() if isinstance(value, str) else value
    return cleaned


def _knockout_result(content, answers):
    for index, question in enumerate(content["questions"]):
        answer = answers.get(str(index))
        if question["type"] == "yes_no" and answer != question["required"]:
            return "review"
        if question["type"] == "number" and (answer is None or (question["minimum"] is not None and answer < question["minimum"])
                                             or (question["maximum"] is not None and answer > question["maximum"])):
            return "review"
    return "pass"


def _written_totals(content, answers):
    total = sum(1 if item["type"] == "choice" else item["points"] for item in content["questions"])
    correct = sum(1 for index, item in enumerate(content["questions"]) if item["type"] == "choice" and answers.get(str(index)) == item["correct"])
    has_short = any(item["type"] == "short" for item in content["questions"])
    return total, correct, has_short


def _deadline(session, kind, content):
    if kind != "written_test" or session["started_epoch"] is None:
        return None
    return max(session["started_epoch"] + content["time_limit_minutes"] * 60, session["deadline_override"] or 0)


def _summary(connection, session, kind, content):
    """Staff view of one candidate's work in a round."""
    review = connection.execute("""SELECT r.*, s.username AS reviewer FROM round_reviews r JOIN staff s ON s.id = r.reviewer_id
                                   WHERE r.session_id = ?""", (session["id"],)).fetchone()
    answers = json.loads(session["answers"])
    result = {key: session[key] for key in ("id", "created_at", "started_at", "submitted_at", "expires_at", "upload_name", "auto_score", "auto_result")}
    result |= {"answers": answers, "deadline": _deadline(session, kind, content),
               "review": None if review is None else {"marks": json.loads(review["marks"]), "score": review["score"], "reviewer": review["reviewer"],
                                                       "reviewed_at": review["reviewed_at"], "justification": review["justification"]}}
    if kind == "written_test":
        total, correct, has_short = _written_totals(content, answers)
        deadline = result["deadline"]
        # A candidate whose time ran out without submitting is marked on the answers they saved in time.
        result["timed_out"] = not session["submitted_at"] and deadline is not None and time.time() > deadline + GRACE_SECONDS
        finished = bool(session["submitted_at"]) or result["timed_out"]
        auto = session["auto_score"] if session["submitted_at"] else round(correct * 100 / total, 2) if finished else None
        result["auto_score"] = auto
        result["needs_marking"] = finished and has_short and review is None
        result["score"] = review["score"] if review else (auto if not has_short else None)
        result["meets_pass_mark"] = None if result["score"] is None else result["score"] >= content["pass_mark"]
    elif kind == "take_home":
        result["needs_marking"] = review is None
        result["score"] = review["score"] if review else None
    return result


def require_completed_round(connection, application, round_):
    """An advance requires the candidate's actual work and any required marking."""
    kind = round_["kind"]
    if kind == "live_interview":
        return  # justification records the interview evidence; a published scorecard is validated by the decision service
    if kind == "manual_step":
        if published_content(connection, round_["id"]) is None:
            raise WorkflowError(409, "Publish the manual step before recording its completion.")
        return
    session = connection.execute("SELECT * FROM round_sessions WHERE application_id = ? AND round_id = ?",
                                 (application["id"], round_["id"])).fetchone()
    if session is None:
        raise WorkflowError(409, "The candidate must complete this round before advancing.")
    content = json.loads(one(connection, "SELECT content FROM round_content WHERE id = ?", (session["content_id"],))["content"])
    summary = _summary(connection, session, kind, content)
    if not session["submitted_at"] and not summary.get("timed_out"):
        raise WorkflowError(409, "The candidate must complete this round before advancing.")
    if kind in {"written_test", "take_home"} and summary["score"] is None:
        raise WorkflowError(409, "Finish marking this round before advancing.")


def issue_round_link(connection, opening, application, round_, replace):
    """Create or replace a candidate's link to a knock-out, written-test or take-home round; shared with emailed invitations."""
    round_id, application_id = round_["id"], application["id"]
    content = published_content(connection, round_id)
    if content is None or not is_current(progress(connection, opening, application), round_id):
        raise WorkflowError(409, "The candidate must be in this round, and its content must be published.")
    session = connection.execute("SELECT * FROM round_sessions WHERE application_id = ? AND round_id = ?", (application_id, round_id)).fetchone()
    if session and session["submitted_at"]:
        raise WorkflowError(409, "This candidate has already submitted this round.")
    if session and not replace:
        raise WorkflowError(409, "A candidate link already exists. Choose to replace it if needed.")
    if round_["kind"] != "knockout":
        usage.check_can_invite(connection, opening, application)
    settings = json.loads(content["content"])
    mode = opening["candidate_access_mode"]
    if mode != "link" and (not application["email"] or not template_approved(connection, opening["id"])):
        raise WorkflowError(409, "Approve the verification email and confirm the candidate email before issuing the link.")
    days = settings["due_days"] if round_["kind"] == "take_home" else settings["access_days"]
    token, expires = secrets.token_urlsafe(32), time.time() + days * 86400
    if session:
        session_id = session["id"]
        connection.execute("UPDATE round_sessions SET token_digest = ?, expires_at = ?, access_mode = ? WHERE id = ?", (token_digest(token), expires, mode, session_id))
    else:
        session_id = identifier()
        connection.execute("""INSERT INTO round_sessions (id, round_id, content_id, application_id, token_digest, expires_at, created_at, access_mode)
                              VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                           (session_id, round_id, content["id"], application_id, token_digest(token), expires, timestamp(), mode))
    return session_id, token, expires


def _interview_identity(connection, opening, application_id, round_id):
    """The ID photo and selfie from the voice round, so the interviewer can confirm it's the same person."""
    from .identity import interview_evidence, reviews

    evidence = interview_evidence(connection, opening, application_id, round_id)
    if evidence is None:
        return None
    return evidence | {"confirmations": [item for item in reviews(connection, application_id)
                                         if item["outcome"] == "confirmed_at_interview" and item["session_id"] == evidence["session_id"]
                                         and (evidence["review"] is None or item["created_at"] >= evidence["review"]["created_at"])]}


class RoundWork:
    def __init__(self, database, scanner=None):
        self.database = database
        self.scanner = scanner if scanner is not None else NoScanner()

    # Staff: content and participants

    @staticmethod
    def _round(connection, opening, round_id, kinds=CONTENT_KINDS):
        row = next((item for item in active_rounds(connection, opening) if item["id"] == round_id), None)
        if row is None or row["kind"] not in kinds:
            raise WorkflowError(404, "Round not found in this opening's hiring plan.")
        return row

    def state(self, actor, opening_id, round_id):
        with self.database.connect() as connection:
            opening = opening_for(connection, opening_id, actor)
            round_ = self._round(connection, opening, round_id)
            latest = connection.execute("SELECT * FROM round_content WHERE round_id = ? ORDER BY revision DESC LIMIT 1", (round_id,)).fetchone()
            published = published_content(connection, round_id)
            content = json.loads(published["content"]) if published else None
            participants, members = [], {}
            for application in connection.execute("SELECT * FROM applications WHERE opening_id = ? ORDER BY name, id", (opening_id,)):
                where = progress(connection, opening, application, members=members)
                if not reached(where, round_id):
                    continue
                status = next(item["status"] for item in where["rounds"] if item["round_id"] == round_id)
                session = connection.execute("SELECT * FROM round_sessions WHERE application_id = ? AND round_id = ?",
                                             (application["id"], round_id)).fetchone()
                decision = connection.execute("""SELECT d.outcome, d.justification, d.decided_at, d.scorecard, s.username AS decided_by
                    FROM round_decisions d JOIN staff s ON s.id = d.decided_by WHERE d.application_id = ? AND d.round_id = ?
                    ORDER BY d.decided_at DESC, d.rowid DESC LIMIT 1""", (application["id"], round_id)).fetchone()
                session_content = json.loads(one(connection, "SELECT content FROM round_content WHERE id = ?", (session["content_id"],))["content"]) if session else None
                advance_blocked = None
                if is_current(where, round_id):
                    try:
                        require_completed_round(connection, application, round_)
                        if round_["kind"] == "live_interview":
                            from .identity import require_interview_confirmation
                            require_interview_confirmation(connection, opening, application["id"], round_)
                    except WorkflowError as error:
                        advance_blocked = str(error)
                participants.append({
                    "application_id": application["id"], "name": application["name"], "status": status,
                    "blocked_by_round_id": where["blocked_by_round_id"],
                    "actionable": is_current(where, round_id),
                    "advance_blocked": advance_blocked,
                    "invitable": is_current(where, round_id) and round_["kind"] in CANDIDATE_KINDS,
                    "session": _summary(connection, session, round_["kind"], session_content) if session else None,
                    "decision": None if decision is None else dict(decision) | {"scorecard": json.loads(decision["scorecard"]) if decision["scorecard"] else None},
                    "identity": _interview_identity(connection, opening, application["id"], round_id) if round_["kind"] == "live_interview" else None,
                })
            schedule = None
            if round_["kind"] == "live_interview":
                from .scheduling import Scheduling  # scheduling imports plans, which rounds also uses
                schedule = Scheduling(self.database).staff_view(connection, opening, round_id)
            return {"round": public_round(round_), "latest": _content(latest), "published": _content(published), "participants": participants,
                    "pass_mark": content.get("pass_mark") if content else None, "schedule": schedule}

    def save_draft(self, actor, opening_id, round_id, raw, expected_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            check_opening_state(opening, {"draft", "active"})
            round_ = self._round(connection, opening, round_id)
            content = parse_content(round_["kind"], raw)
            latest = connection.execute("SELECT id, revision FROM round_content WHERE round_id = ? ORDER BY revision DESC LIMIT 1", (round_id,)).fetchone()
            if (latest["id"] if latest else None) != expected_id:
                raise WorkflowError(409, "This round's content changed. Refresh and review the current version.")
            content_id = identifier()
            connection.execute("INSERT INTO round_content VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)",
                               (content_id, round_id, (latest["revision"] if latest else 0) + 1, encode(content.model_dump()), actor, timestamp()))
            audit(connection, opening_id, actor, "round.content_drafted", justification, None, {"round_id": round_id, "content_id": content_id})
        return self.state(actor, opening_id, round_id)

    def publish(self, actor, opening_id, round_id, content_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"draft", "active"})
            self._round(connection, opening, round_id)
            latest = connection.execute("SELECT * FROM round_content WHERE round_id = ? ORDER BY revision DESC LIMIT 1", (round_id,)).fetchone()
            if latest is None or latest["id"] != content_id:
                raise WorkflowError(409, "Publish the latest draft of this round.")
            if latest["approved_at"] is None:
                if published_content(connection, round_id) is not None and connection.execute("""SELECT EXISTS(SELECT 1 FROM round_sessions WHERE round_id = ?)
                    OR EXISTS(SELECT 1 FROM round_decisions WHERE round_id = ?)
                    OR EXISTS(SELECT 1 FROM interview_bookings WHERE round_id = ?)""",
                    (round_id, round_id, round_id)).fetchone()[0]:
                    raise WorkflowError(409, "Candidates already have activity in this round. Keep the published content for this cohort.")
                connection.execute("UPDATE round_content SET approved_by = ?, approved_at = ? WHERE id = ?", (actor, timestamp(), content_id))
                audit(connection, opening_id, actor, "round.content_published", justification, None, {"round_id": round_id, "content_id": content_id})
        return self.state(actor, opening_id, round_id)

    def issue_link(self, actor, opening_id, application_id, round_id, replace, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            round_ = self._round(connection, opening, round_id, CANDIDATE_KINDS)
            application = application_for(connection, opening_id, application_id)
            session_id, token, expires = issue_round_link(connection, opening, application, round_, replace)
            audit(connection, opening_id, actor, "round.link_issued", justification, None, {"round_id": round_id, "session_id": session_id},
                  application_id=application_id)
            return {"session_id": session_id, "path": "/round/" + token, "expires_at": expires}

    def staff_upload(self, actor, opening_id, session_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            row = one(connection, f"""SELECT {blobs.select_columns(connection, blobs.UPLOADS, "s")}, s.upload_name, s.submitted_at
                                     FROM round_sessions s JOIN applications a ON a.id = s.application_id
                                     WHERE s.id = ? AND a.opening_id = ?""", (session_id, opening_id))
            if not row["submitted_at"] or not blobs.has_content(row, blobs.UPLOADS):
                raise WorkflowError(404, "No submitted file for this candidate.")
            return blobs.read(connection, blobs.UPLOADS, row), row["upload_name"]

    def review(self, actor, opening_id, session_id, marks, score, justification, expected_reviewed_at=None):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            session = one(connection, """SELECT s.* FROM round_sessions s JOIN applications a ON a.id = s.application_id
                                         WHERE s.id = ? AND a.opening_id = ?""", (session_id, opening_id))
            round_ = self._round(connection, opening, session["round_id"], {"written_test", "take_home"})
            opening = opening_for(connection, opening_id, actor, round_["decided_by"])
            check_opening_state(opening, {"active"})
            content = json.loads(one(connection, "SELECT content FROM round_content WHERE id = ?", (session["content_id"],))["content"])
            expired = _deadline(session, round_["kind"], content)
            if not session["submitted_at"] and not (expired and time.time() > expired + GRACE_SECONDS):
                raise WorkflowError(409, "Mark this round after the candidate submits.")
            if connection.execute("SELECT 1 FROM round_decisions WHERE round_id = ? AND application_id = ?",
                                  (round_["id"], session["application_id"])).fetchone():
                raise WorkflowError(409, "This round has a recorded outcome. Resolve the decision before changing its marks.")
            if round_["kind"] == "written_test":
                short = {str(index): item["points"] for index, item in enumerate(content["questions"]) if item["type"] == "short"}
                if not short or score is not None or set((marks or {}).keys()) != set(short) or any(
                        not isinstance(points, int) or isinstance(points, bool) or not 0 <= points <= short[key] for key, points in marks.items()):
                    raise WorkflowError(422, "Give points for every short answer, from 0 up to its maximum.")
                total, correct, _ = _written_totals(content, json.loads(session["answers"]))
                final = round((correct + sum(marks.values())) * 100 / total, 2)
            else:
                if marks or score is None:
                    raise WorkflowError(422, "Give a rubric score from 0 to 100.")
                marks, final = {}, float(score)
            previous = connection.execute("SELECT marks, score, reviewer_id, reviewed_at FROM round_reviews WHERE session_id = ?",
                                          (session_id,)).fetchone()
            if (previous["reviewed_at"] if previous else None) != expected_reviewed_at:
                raise WorkflowError(409, "The marks have changed. Refresh and review the current marks.")
            connection.execute("""INSERT INTO round_reviews VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(session_id) DO UPDATE SET
                                  marks = excluded.marks, score = excluded.score, reviewer_id = excluded.reviewer_id,
                                  reviewed_at = excluded.reviewed_at, justification = excluded.justification""",
                               (session_id, encode(marks), final, actor, datetime.now(timezone.utc).isoformat(), justification))
            audit(connection, opening_id, actor, "round.marked", justification, dict(previous) if previous else None,
                  {"round_id": round_["id"], "session_id": session_id, "score": final, "marks": marks}, application_id=session["application_id"])
        return self.state(actor, opening_id, round_["id"])

    # Candidate: private link

    @staticmethod
    def _access(connection, token, *, mutable=False, browser=None, verify=True):
        session = connection.execute("SELECT * FROM round_sessions WHERE token_digest = ? AND expires_at > ?",
                                     (token_digest(token), time.time())).fetchone()
        if session is None:
            raise InvalidAssessmentLink()
        opening = one(connection, "SELECT o.* FROM openings o JOIN applications a ON a.opening_id = o.id WHERE a.id = ?",
                      (session["application_id"],))
        application = application_for(connection, opening["id"], session["application_id"])
        round_ = one(connection, "SELECT * FROM hiring_rounds WHERE id = ?", (session["round_id"],))
        if round_["plan_id"] != opening["active_plan_id"]:
            raise InvalidAssessmentLink()
        if verify:
            require_browser(connection, "round", session, browser)
        content = json.loads(one(connection, "SELECT content FROM round_content WHERE id = ?", (session["content_id"],))["content"])
        if mutable:
            if session["submitted_at"]:
                raise WorkflowError(409, "You have already submitted this round.")
            if opening["state"] != "active" or not is_current(progress(connection, opening, application), round_["id"]):
                raise WorkflowError(409, "This round is no longer available. Contact the recruiting team.")
        return session, opening, application, round_, content

    def candidate_state(self, token, browser=None):
        from .candidate_status import status_for

        with self.database.connect() as connection:
            session, opening, application, round_, content = self._access(connection, token, verify=False)
            if not browser_allowed(connection, "round", session, browser):
                return verification_prompt(connection, "round", session, opening, application)
            if not session["submitted_at"] and (opening["state"] != "active" or not is_current(progress(connection, opening, application), round_["id"])):
                return {"unavailable": True, "role_title": opening["title"]} | status_for(connection, opening, application)
            started = session["started_at"] is not None or round_["kind"] != "written_test"
            public = _public_content(round_["kind"], content)
            if not started:
                # Written-test questions are revealed only when the candidate starts the timer.
                public = {"time_limit_minutes": public["time_limit_minutes"], "question_count": len(public["questions"])}
            return {"kind": round_["kind"], "round_name": round_["name"], "role_title": opening["title"], "candidate_name": application["name"],
                    "content": public, "started_at": session["started_at"], "submitted_at": session["submitted_at"],
                    "deadline": _deadline(session, round_["kind"], content), "expires_at": session["expires_at"], "now": time.time(),
                    "answers": json.loads(session["answers"]), "upload_name": session["upload_name"]} | status_for(connection, opening, application)

    def start(self, token, browser=None):
        with self.database.connect(write=True) as connection:
            session, opening, _, round_, _ = self._access(connection, token, mutable=True, browser=browser)
            if session["started_at"] is None:
                connection.execute("UPDATE round_sessions SET started_at = ?, started_epoch = ? WHERE id = ?", (timestamp(), time.time(), session["id"]))
                audit(connection, opening["id"], "candidate:round", "round.started", "Candidate started the round", None,
                      {"round_id": round_["id"], "session_id": session["id"]}, application_id=session["application_id"])
        return self.candidate_state(token, browser)

    @staticmethod
    def _check_time(session, round_, content):
        if round_["kind"] == "written_test":
            deadline = _deadline(session, round_["kind"], content)
            if deadline is None:
                raise WorkflowError(409, "Start the test before answering.")
            if time.time() > deadline + GRACE_SECONDS:
                raise WorkflowError(409, "The time limit for this test has passed. Your saved answers have been kept.")

    def recover(self, actor, opening_id, session_id, extra_seconds, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active", "paused"})
            session = one(connection, """SELECT s.* FROM round_sessions s JOIN applications a ON a.id=s.application_id
                WHERE s.id=? AND a.opening_id=?""", (session_id, opening_id))
            round_ = self._round(connection, opening, session["round_id"], CANDIDATE_KINDS)
            if session["submitted_at"] or connection.execute("SELECT 1 FROM round_reviews WHERE session_id=?", (session_id,)).fetchone():
                raise WorkflowError(409, "An assessment with submitted or marked work cannot be extended.")
            content = json.loads(one(connection, "SELECT content FROM round_content WHERE id=?", (session["content_id"],))["content"])
            deadline = _deadline(session, round_["kind"], content)
            override = max(deadline, time.time()) + extra_seconds if deadline else None
            expiry = max(session["expires_at"], override or time.time()) + extra_seconds
            connection.execute("UPDATE round_sessions SET expires_at=?, deadline_override=? WHERE id=?", (expiry, override, session_id))
            audit(connection, opening_id, actor, "round.recovery_granted", justification,
                  {"expires_at": session["expires_at"], "deadline": deadline}, {"session_id": session_id, "expires_at": expiry,
                  "deadline": override}, application_id=session["application_id"])
        return {"expires_at": expiry, "deadline": override}

    def save_answers(self, token, answers, browser=None):
        with self.database.connect(write=True) as connection:
            session, _, _, round_, content = self._access(connection, token, mutable=True, browser=browser)
            self._check_time(session, round_, content)
            cleaned = _clean_answers(round_["kind"], content, answers)
            connection.execute("UPDATE round_sessions SET answers = ? WHERE id = ?", (encode(cleaned), session["id"]))
        return self.candidate_state(token, browser)

    def authorize_upload(self, token, browser=None):
        with self.database.connect() as connection:
            session, _, _, round_, content = self._access(connection, token, mutable=True, browser=browser)
            if round_["kind"] != "take_home" or not content["allow_upload"]:
                raise WorkflowError(409, "This round doesn't take file uploads.")

    def save_upload(self, token, filename, data, browser=None):
        if len(data) > MAX_UPLOAD_BYTES or not data.startswith(b"%PDF-"):
            raise WorkflowError(422, "Upload a PDF file of up to 10 MB.")
        self.authorize_upload(token, browser)            # do not spend a scan on a link that can't upload
        problem = file_problem(self.scanner, data)
        if problem:
            raise WorkflowError(422, problem)
        name = "".join(ch for ch in filename if ch.isalnum() or ch in " ._-")[:120].strip() or "submission.pdf"
        with self.database.connect(write=True) as connection:
            session, opening, _, round_, content = self._access(connection, token, mutable=True, browser=browser)
            if round_["kind"] != "take_home" or not content["allow_upload"]:
                raise WorkflowError(409, "This round doesn't take file uploads.")
            connection.execute("UPDATE round_sessions SET upload = ?, upload_name = ? WHERE id = ?",
                               (blobs.inline(connection, data), name, session["id"]))
            blobs.attach(connection, blobs.UPLOADS, (session["id"],), data)
            audit(connection, opening["id"], "candidate:round", "round.file_uploaded", "Candidate uploaded a file", None,
                  {"round_id": round_["id"], "session_id": session["id"], "bytes": len(data)}, application_id=session["application_id"])
        return self.candidate_state(token, browser)

    def submit(self, token, browser=None):
        with self.database.connect(write=True) as connection:
            session, opening, application, round_, content = self._access(connection, token, browser=browser)
            if session["submitted_at"]:
                return self.candidate_state(token, browser)
            self._access(connection, token, mutable=True, browser=browser)
            if round_["kind"] == "written_test" and session["started_at"] is None:
                raise WorkflowError(409, "Start the test before submitting.")
            # Submitting after the time limit is allowed: it only finalizes the answers saved in time.
            answers = json.loads(session["answers"])
            auto_score = auto_result = None
            if round_["kind"] == "knockout":
                if len(answers) != len(content["questions"]):
                    raise WorkflowError(409, "Answer every question before submitting.")
                auto_result = _knockout_result(content, answers)
            elif round_["kind"] == "written_test":
                total, correct, _ = _written_totals(content, answers)
                auto_score = round(correct * 100 / total, 2)
            elif not answers and not blobs.has_content(session, blobs.UPLOADS):
                raise WorkflowError(409, "Add notes, a link or a file before submitting.")
            submitted_at = timestamp()
            connection.execute("UPDATE round_sessions SET submitted_at = ?, auto_score = ?, auto_result = ? WHERE id = ?",
                               (submitted_at, auto_score, auto_result, session["id"]))
            if round_["kind"] != "knockout":
                usage.record(connection, opening["id"], application["id"])
            audit(connection, opening["id"], "candidate:round", "round.submitted", "Candidate submitted the round", None,
                  {"round_id": round_["id"], "session_id": session["id"], "auto_result": auto_result}, application_id=session["application_id"])
            if opening["candidate_access_mode"] == "email_code":
                from .notices import receipt
                receipt(connection, opening, application, "round", session["id"], submitted_at, round_["name"])
        return self.candidate_state(token, browser)
