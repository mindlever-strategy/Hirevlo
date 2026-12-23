"""Scoped interview panels, availability and individually submitted scorecards."""

import json
import time
from datetime import timedelta

from . import blobs
from .database import WorkflowError, audit, encode, identifier, one, timestamp
from .email_provider import mailbox
from .identity import interview_evidence, require_identity_photos
from .plans import is_current, progress
from .rounds import published_content, scorecard_areas
from .workflow import application_for, check_opening_state, opening_for


def assignments(connection, round_id):
    return connection.execute("""SELECT a.*,s.username FROM interview_assignments a JOIN staff s ON s.id=a.staff_id
        WHERE round_id=? ORDER BY s.username""", (round_id,)).fetchall()


def assigned_round(connection, actor, round_id):
    round_ = one(connection, """SELECT r.*,p.opening_id FROM hiring_rounds r JOIN hiring_plans p ON p.id=r.plan_id
        JOIN openings o ON o.active_plan_id=p.id JOIN interview_assignments a ON a.round_id=r.id
        WHERE r.id=? AND a.staff_id=? AND r.kind='live_interview'""", (round_id, actor))
    return round_, one(connection, "SELECT * FROM openings WHERE id=?", (round_["opening_id"],))


def slot_conflict(connection, round_id, starts_at, minutes, *, exclude_booking=None):
    from .scheduling import _start, parse_start
    start = parse_start(starts_at)
    end = start + timedelta(minutes=minutes)
    for member in assignments(connection, round_id):
        buffer = timedelta(minutes=member["buffer_minutes"])
        for block in connection.execute("SELECT starts_at,ends_at FROM interviewer_blocks WHERE staff_id=?", (member["staff_id"],)):
            if start - buffer < parse_start(block["ends_at"]) and end + buffer > parse_start(block["starts_at"]):
                return True
        for other in connection.execute("""SELECT s.starts_at,s.minutes,a.buffer_minutes FROM interview_bookings b
            JOIN interview_slots s ON s.id=b.slot_id JOIN interview_assignments a ON a.round_id=b.round_id
            WHERE a.staff_id=? AND s.cancelled_at IS NULL AND (b.hold_until IS NULL OR b.hold_until>?)
              AND (? IS NULL OR b.id<>?)""", (member["staff_id"], time.time(), exclude_booking, exclude_booking)):
            before = timedelta(minutes=other["buffer_minutes"])
            other_start = _start(other)
            other_end = other_start + timedelta(minutes=other["minutes"])
            if start - buffer < other_end + before and end + buffer > other_start - before:
                return True
    return False


def slot_bookable(connection, slot, *, exclude_booking=None):
    panel = assignments(connection, slot["round_id"])
    if not panel:
        return True  # existing unassigned live rounds preserve the local scheduling workflow
    checked = connection.execute("SELECT 1 FROM slot_external_checks WHERE slot_id=?", (slot["id"],)).fetchone()
    confirmations = {row[0] for row in connection.execute("SELECT staff_id FROM slot_confirmations WHERE slot_id=?", (slot["id"],))}
    return bool(checked and {row["staff_id"] for row in panel} <= confirmations
                and not slot_conflict(connection, slot["round_id"], slot["starts_at"], slot["minutes"], exclude_booking=exclude_booking))


def require_interview_feedback(connection, opening, application_id, round_):
    panel = assignments(connection, round_["id"])
    if not panel:
        if opening["candidate_access_mode"] == "email_code":
            raise WorkflowError(409, "Assign the interview panel before recording a completed interview.")
        return
    booking = connection.execute("SELECT * FROM interview_bookings WHERE application_id=? AND round_id=?",
                                 (application_id, round_["id"])).fetchone()
    if not booking or booking["slot_id"] is None or booking["hold_until"] is not None:
        raise WorkflowError(409, "Confirm the interview booking before recording its outcome.")
    submitted = {row[0] for row in connection.execute("SELECT DISTINCT staff_id FROM interview_feedback WHERE application_id=? AND round_id=?",
                                                    (application_id, round_["id"]))}
    if not {row["staff_id"] for row in panel} <= submitted:
        raise WorkflowError(409, "Every assigned interviewer must submit feedback before advancing the candidate.")


class Interviewers:
    def __init__(self, database):
        self.database = database

    def assign(self, actor, opening_id, round_id, username, email, buffer_minutes, justification, remove=False):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"draft", "active", "paused"})
            round_ = one(connection, "SELECT * FROM hiring_rounds WHERE id=? AND plan_id=? AND kind='live_interview'",
                         (round_id, opening["active_plan_id"]))
            staff = one(connection, "SELECT * FROM staff WHERE username=? COLLATE NOCASE AND customer_id=?", (username, opening["customer_id"]))
            if connection.execute("SELECT 1 FROM interview_slots WHERE round_id=? AND cancelled_at IS NULL", (round_id,)).fetchone():
                raise WorkflowError(409, "Resolve the offered times before changing the interview panel.")
            if remove:
                connection.execute("DELETE FROM interview_assignments WHERE round_id=? AND staff_id=?", (round_id, staff["id"]))
            else:
                address = mailbox(email or "")
                if not address:
                    raise WorkflowError(422, "Enter the interviewer's verified contact email.")
                connection.execute("""INSERT INTO interview_assignments VALUES (?,?,?,?,?,?)
                    ON CONFLICT(round_id,staff_id) DO UPDATE SET email=excluded.email,buffer_minutes=excluded.buffer_minutes,
                    assigned_by=excluded.assigned_by,assigned_at=excluded.assigned_at""",
                    (round_id, staff["id"], address, buffer_minutes, actor, timestamp()))
            audit(connection, opening_id, actor, "interview.panel_changed", justification, None,
                  {"round_id": round_["id"], "staff_id": staff["id"], "removed": remove})
            return [dict(row) for row in assignments(connection, round_id)]

    def block(self, actor, starts_at, ends_at):
        from .scheduling import parse_start
        start, end = parse_start(starts_at), parse_start(ends_at)
        if end <= start:
            raise WorkflowError(422, "The blocked interval must end after it starts.")
        with self.database.connect(write=True) as connection:
            # Refuse to introduce a block across existing confirmed commitments.
            for booking in connection.execute("""SELECT b.id,s.starts_at,s.minutes,a.buffer_minutes FROM interview_bookings b
                JOIN interview_slots s ON s.id=b.slot_id JOIN interview_assignments a ON a.round_id=b.round_id
                WHERE a.staff_id=? AND (b.hold_until IS NULL OR b.hold_until>?)""", (actor, time.time())):
                booked = parse_start(booking["starts_at"])
                buffer = timedelta(minutes=booking["buffer_minutes"])
                if start < booked + timedelta(minutes=booking["minutes"]) + buffer and end > booked - buffer:
                    raise WorkflowError(409, "Resolve the conflicting booking before blocking this time.")
            block_id = identifier()
            connection.execute("INSERT INTO interviewer_blocks VALUES (?,?,?,?,?)", (block_id, actor, start.isoformat(), end.isoformat(), timestamp()))
        return {"id": block_id}

    def unblock(self, actor, block_id):
        with self.database.connect(write=True) as connection:
            one(connection, "SELECT id FROM interviewer_blocks WHERE id=? AND staff_id=?", (block_id, actor))
            connection.execute("DELETE FROM interviewer_blocks WHERE id=?", (block_id,))

    def confirm_slot(self, actor, round_id, slot_id, justification):
        with self.database.connect(write=True) as connection:
            _, opening = assigned_round(connection, actor, round_id)
            check_opening_state(opening, {"active"})
            slot = one(connection, "SELECT * FROM interview_slots WHERE id=? AND round_id=? AND cancelled_at IS NULL", (slot_id, round_id))
            if slot_conflict(connection, round_id, slot["starts_at"], slot["minutes"]):
                raise WorkflowError(409, "The offered time conflicts with another appointment or blocked interval.")
            connection.execute("INSERT INTO slot_confirmations VALUES (?,?,?) ON CONFLICT DO NOTHING", (slot_id, actor, timestamp()))
            audit(connection, opening["id"], actor, "interview.availability_confirmed", justification, None, {"slot_id": slot_id})

    def external_check(self, actor, opening_id, round_id, slot_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            check_opening_state(opening, {"active"})
            slot = one(connection, """SELECT s.* FROM interview_slots s JOIN hiring_rounds r ON r.id=s.round_id
                WHERE s.id=? AND s.round_id=? AND r.plan_id=? AND s.cancelled_at IS NULL""", (slot_id, round_id, opening["active_plan_id"]))
            if slot_conflict(connection, round_id, slot["starts_at"], slot["minutes"]):
                raise WorkflowError(409, "Resolve the conflicting appointment before confirming external availability.")
            connection.execute("""INSERT INTO slot_external_checks VALUES (?,?,?,?) ON CONFLICT (slot_id) DO UPDATE SET
                checked_by = excluded.checked_by, checked_at = excluded.checked_at, reason = excluded.reason""",
                (slot_id, actor, timestamp(), justification))
            audit(connection, opening_id, actor, "interview.external_calendar_checked", justification, None, {"slot_id": slot_id})

    def assigned(self, actor):
        from .scheduling import Scheduling
        rows = []
        with self.database.connect() as connection:
            for round_ in connection.execute("""SELECT r.*,p.opening_id,o.title AS role_title FROM interview_assignments a
                JOIN hiring_rounds r ON r.id=a.round_id JOIN hiring_plans p ON p.id=r.plan_id JOIN openings o ON o.active_plan_id=p.id
                WHERE a.staff_id=? ORDER BY o.title,r.position""", (actor,)):
                opening = one(connection, "SELECT * FROM openings WHERE id=?", (round_["opening_id"],))
                slots = Scheduling(self.database).staff_view(connection, opening, round_["id"])
                rows.append({"round_id": round_["id"], "opening_id": opening["id"], "role_title": opening["title"],
                             "name": round_["name"], "state": opening["state"], "schedule": slots,
                             "candidates": [dict(row) for row in connection.execute("""SELECT a.id,a.name,b.id AS booking_id,b.revision,b.hold_until,b.slot_id
                                 FROM interview_bookings b JOIN applications a ON a.id=b.application_id WHERE b.round_id=? AND b.slot_id IS NOT NULL""",
                                 (round_["id"],))]})
            return {"rounds": rows, "blocks": [dict(row) for row in connection.execute("SELECT * FROM interviewer_blocks WHERE staff_id=? ORDER BY starts_at", (actor,))]}

    @staticmethod
    def _booked_case(connection, actor, round_id, application_id):
        round_, opening = assigned_round(connection, actor, round_id)
        application = application_for(connection, opening["id"], application_id)
        booking = one(connection, "SELECT * FROM interview_bookings WHERE round_id=? AND application_id=? AND slot_id IS NOT NULL",
                      (round_id, application_id))
        if booking["hold_until"] is not None and booking["hold_until"] <= time.time():
            raise WorkflowError(409, "The unconfirmed reservation expired.")
        return round_, opening, application, booking

    def briefing(self, actor, round_id, application_id):
        with self.database.connect() as connection:
            round_, opening, application, booking = self._booked_case(connection, actor, round_id, application_id)
            profile = connection.execute("SELECT content FROM resume_profile_versions WHERE application_id=? AND verified_at IS NOT NULL ORDER BY revision DESC LIMIT 1", (application_id,)).fetchone()
            values = json.loads(profile["content"]).get("values", {}) if profile else {}
            # Curated experience only; contact data and original files stay in the recruiting workspace.
            experience = {key: values.get(key) for key in ("experience", "skills", "projects", "education", "certifications")}
            content = published_content(connection, round_id)
            from .assessment_analysis import _analysis_rows
            prior = []
            for session in connection.execute("""SELECT s.id FROM assessment_sessions s JOIN assessment_versions v ON v.id=s.assessment_id
                JOIN hiring_rounds r ON r.id=v.round_id WHERE s.application_id=? AND r.position<?
                AND r.plan_id=? AND s.submitted_at IS NOT NULL""", (application_id, round_["position"], round_["plan_id"])):
                prior += [{"question_index": a["question_index"], "evidence": a["evaluation"], "score": a["reviewed_score"] if a["reviewed_score"] is not None else a["score"],
                           "needs_review": bool(a["requires_review"] and a["reviewed_score"] is None)} for a in _analysis_rows(connection, session["id"])]
            scorecard = json.loads(content["content"]) if content else None
            own = connection.execute("SELECT * FROM interview_feedback WHERE round_id=? AND application_id=? AND staff_id=? ORDER BY revision DESC LIMIT 1",
                                     (round_id, application_id, actor)).fetchone()
            identity = interview_evidence(connection, opening, application_id, round_id)
            from .agents.proposals import interview_brief
            return {"candidate_name": application["name"], "role_title": opening["title"], "experience": experience,
                    "brief": interview_brief(connection, round_id, application_id),
                    "earlier_evidence": prior, "scorecard": scorecard, "identity": identity,
                    "feedback": dict(own) if own else None, "booking_revision": booking["revision"]}

    def feedback(self, actor, round_id, application_id, notes, scorecard, expected_revision):
        with self.database.connect(write=True) as connection:
            round_, opening, application, booking = self._booked_case(connection, actor, round_id, application_id)
            check_opening_state(opening, {"active"})
            if booking["hold_until"] is not None or not is_current(progress(connection, opening, application), round_id):
                raise WorkflowError(409, "Confirm the interview and review the current candidate stage first.")
            areas = scorecard_areas(connection, round_id)
            if areas is not None and (set(scorecard) != set(areas) or any(type(value) is not int or not 1 <= value <= 5 for value in scorecard.values())):
                raise WorkflowError(422, "Rate every published scorecard area from 1 to 5.")
            if areas is None and scorecard:
                raise WorkflowError(422, "This interview has no published scorecard.")
            previous = connection.execute("""SELECT MAX(revision) FROM interview_feedback
                WHERE round_id=? AND application_id=? AND staff_id=?""", (round_id, application_id, actor)).fetchone()[0] or 0
            if previous != expected_revision:
                raise WorkflowError(409, "Your feedback changed. Refresh the briefing.")
            connection.execute("INSERT INTO interview_feedback VALUES (?,?,?,?,?,?,?,?)",
                               (identifier(), application_id, round_id, actor, previous+1, notes, encode(scorecard), timestamp()))
            audit(connection, opening["id"], actor, "interview.feedback_submitted", "Interviewer recorded feedback",
                  None, {"round_id": round_id, "revision": previous+1}, application_id=application_id)
        return self.briefing(actor, round_id, application_id)

    def image(self, actor, round_id, application_id, capture_id):
        with self.database.connect() as connection:
            _, opening, _, _ = self._booked_case(connection, actor, round_id, application_id)
            evidence = interview_evidence(connection, opening, application_id, round_id)
            if evidence is None or capture_id not in {item["id"] for item in evidence["captures"]}:
                raise WorkflowError(404, "Identity image is unavailable.")
            row = one(connection, f"SELECT {blobs.select_columns(connection, blobs.IDENTITY_IMAGES)}, mime_type FROM identity_captures WHERE id=?", (capture_id,))
            return blobs.read(connection, blobs.IDENTITY_IMAGES, row), row["mime_type"]

    def confirm_identity(self, actor, round_id, application_id, reason):
        with self.database.connect(write=True) as connection:
            round_, opening, application, booking = self._booked_case(connection, actor, round_id, application_id)
            check_opening_state(opening, {"active"})
            if booking["hold_until"] is not None or not is_current(progress(connection, opening, application), round_id):
                raise WorkflowError(409, "Confirm the interview booking first.")
            evidence = interview_evidence(connection, opening, application_id, round_id)
            if evidence is None or evidence["review"] is None or evidence["review"]["outcome"] != "consistent":
                raise WorkflowError(409, "The identity photos need a consistent review first.")
            session = one(connection, "SELECT s.*,v.settings FROM assessment_sessions s JOIN assessment_versions v ON v.id=s.assessment_id WHERE s.id=?", (evidence["session_id"],))
            require_identity_photos(connection, session, session)
            connection.execute("INSERT INTO identity_reviews VALUES (?,?,?,?,?,'confirmed_at_interview',?,?,?)",
                               (identifier(), opening["id"], application_id, session["id"], round_id, reason, actor, timestamp()))
            audit(connection, opening["id"], actor, "identity.confirmed_at_interview", reason, None, {"round_id": round_id}, application_id=application_id)
        return {"confirmed": True}
