"""Phase C: interview scheduling for live rounds, without any outside calendar service.

Staff offer interview times (with a meeting link or a place). The recruiter sends a candidate a private
booking link; the candidate picks one free time and can change it until two hours before. Each booking
can be downloaded as a calendar file (.ics) that works in Google Calendar, Outlook and Apple Calendar.
"""

import secrets
import time
from datetime import datetime, timedelta, timezone

from . import usage
from .assessment import InvalidAssessmentLink
from .candidate_access import browser_allowed, require_browser, verification_prompt
from .identity import template_approved
from .database import WorkflowError, audit, identifier, one, timestamp
from .plans import active_rounds, is_current, progress, reached
from .security import token_digest
from .workflow import application_for, check_opening_state, opening_for


CHANGE_CUTOFF = timedelta(hours=2)
BOOKING_DAYS = 14


def parse_start(value):
    try:
        moment = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        raise WorkflowError(422, "Give the start time as a date and time with a time zone.") from None
    if moment.tzinfo is None:
        raise WorkflowError(422, "Give the start time with a time zone.")
    return moment.astimezone(timezone.utc).replace(microsecond=0)


def _now():
    return datetime.now(timezone.utc)


def _start(slot):
    return datetime.fromisoformat(slot["starts_at"])


def _public_slot(slot, booked_by=None):
    result = {key: slot[key] for key in ("id", "starts_at", "minutes", "location", "cancelled_at")}
    return result | ({"booked_by": booked_by} if booked_by is not None else {})


def _escape(text):
    return text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,").replace("\r", "").replace("\n", "\\n")


def calendar_file(slot, summary, description):
    start = _start(slot)
    end = start + timedelta(minutes=slot["minutes"])
    stamp = "%Y%m%dT%H%M%SZ"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//HireVlo//Hiring workspace//EN", "METHOD:PUBLISH", "BEGIN:VEVENT",
             f"UID:{slot['id']}@blaiselogic-hiring", f"DTSTAMP:{_now().strftime(stamp)}", f"DTSTART:{start.strftime(stamp)}",
             f"DTEND:{end.strftime(stamp)}", f"SUMMARY:{_escape(summary)}", f"LOCATION:{_escape(slot['location'])}",
             f"DESCRIPTION:{_escape(description)}", "END:VEVENT", "END:VCALENDAR"]
    return ("\r\n".join(lines) + "\r\n").encode()

def expire_holds(connection):
    from .notices import booking_notice
    for booking in connection.execute("SELECT * FROM interview_bookings WHERE slot_id IS NOT NULL AND hold_until IS NOT NULL AND hold_until<=?", (time.time(),)).fetchall():
        application = one(connection, "SELECT * FROM applications WHERE id=?", (booking["application_id"],))
        opening = one(connection, "SELECT * FROM openings WHERE id=?", (application["opening_id"],))
        connection.execute("UPDATE interview_bookings SET slot_id=NULL,booked_at=NULL,booked_by=NULL,hold_until=NULL,revision=revision+1 WHERE id=?", (booking["id"],))
        updated = one(connection, "SELECT * FROM interview_bookings WHERE id=?", (booking["id"],))
        booking_notice(connection, opening, application, updated, "expired", "The unconfirmed interview reservation expired. Recruiting will arrange the next step.")
        audit(connection, opening["id"], "system:scheduling", "schedule.hold_expired", "Interview confirmation deadline elapsed",
              {"slot_id": booking["slot_id"]}, {"booking_id": booking["id"]}, application_id=application["id"])


class Scheduling:
    def __init__(self, database):
        self.database = database

    @staticmethod
    def _live_round(connection, opening, round_id):
        row = next((item for item in active_rounds(connection, opening) if item["id"] == round_id), None)
        if row is None or row["kind"] != "live_interview":
            raise WorkflowError(404, "Interview round not found in this opening's hiring plan.")
        return row

    @staticmethod
    def _taken(connection, slot_id):
        return connection.execute("SELECT 1 FROM interview_bookings WHERE slot_id = ?", (slot_id,)).fetchone() is not None

    def staff_view(self, connection, opening, round_id):
        """Slots and bookings for the round screen (called inside RoundWork.state's connection)."""
        slots = connection.execute("SELECT * FROM interview_slots WHERE round_id = ? ORDER BY starts_at", (round_id,)).fetchall()
        bookings = {row["application_id"]: row for row in connection.execute("SELECT * FROM interview_bookings WHERE round_id = ?", (round_id,))}
        names = {row["id"]: row["name"] for row in connection.execute("SELECT id, name FROM applications WHERE opening_id = ?", (opening["id"],))}
        holder = {row["slot_id"]: names.get(row["application_id"]) for row in bookings.values() if row["slot_id"]}
        from .interviewers import assignments, slot_bookable
        confirmed = {}
        for row in connection.execute("""SELECT c.slot_id, s.username FROM slot_confirmations c JOIN staff s ON s.id = c.staff_id ORDER BY s.username"""):
            confirmed.setdefault(row["slot_id"], []).append(row["username"])
        checked = {row[0] for row in connection.execute("SELECT slot_id FROM slot_external_checks")}
        return {"slots": [_public_slot(slot, holder.get(slot["id"])) | {"bookable": not slot["cancelled_at"] and slot_bookable(connection, slot,
                          exclude_booking=next((row["id"] for row in bookings.values() if row["slot_id"] == slot["id"]), None)),
                          "confirmed_by": confirmed.get(slot["id"], []), "external_checked": slot["id"] in checked}
                          for slot in slots],
                "panel": [dict(row) for row in assignments(connection, round_id)],
                "bookings": {application_id: {"slot_id": row["slot_id"], "booked_at": row["booked_at"], "expires_at": row["expires_at"],
                                              "booking_id": row["id"], "revision": row["revision"], "hold_until": row["hold_until"],
                                              } for application_id, row in bookings.items()}}

    def add_slot(self, actor, opening_id, round_id, starts_at, minutes, location, justification):
        start = parse_start(starts_at)
        if start <= _now():
            raise WorkflowError(422, "Offer a time in the future.")
        with self.database.connect(write=True) as connection:
            from .interviewers import assigned_round, assignments
            try:
                opening = opening_for(connection, opening_id, actor)
            except WorkflowError as error:
                if error.status != 404:
                    raise
                _, opening = assigned_round(connection, actor, round_id)
                if opening["id"] != opening_id:
                    raise WorkflowError(404, "Interview round not found.")
            check_opening_state(opening, {"active"})
            self._live_round(connection, opening, round_id)
            if opening["candidate_access_mode"] == "email_code" and not assignments(connection, round_id):
                raise WorkflowError(409, "Assign the interview panel before offering times.")
            clash = connection.execute("""SELECT starts_at, minutes FROM interview_slots WHERE round_id = ? AND cancelled_at IS NULL""", (round_id,)).fetchall()
            end = start + timedelta(minutes=minutes)
            if any(_start(other) < end and start < _start(other) + timedelta(minutes=other["minutes"]) for other in clash):
                raise WorkflowError(409, "This time overlaps another time offered for this round.")
            slot_id = identifier()
            connection.execute("INSERT INTO interview_slots (id, round_id, starts_at, minutes, location, created_by, created_at, cancelled_by, cancelled_at) VALUES (?, ?, ?, ?, ?, ?, ?, NULL, NULL)",
                               (slot_id, round_id, start.isoformat(), minutes, location, actor, timestamp()))
            audit(connection, opening_id, actor, "schedule.slot_added", justification, None,
                  {"round_id": round_id, "slot_id": slot_id, "starts_at": start.isoformat(), "minutes": minutes})
        return slot_id

    def cancel_slot(self, actor, opening_id, round_id, slot_id, justification):
        from .notices import booking_notice
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            self._live_round(connection, opening, round_id)
            slot = one(connection, f"SELECT * FROM interview_slots WHERE id = ? AND round_id = ?{connection.row_lock}", (slot_id, round_id))
            if slot["cancelled_at"]:
                raise WorkflowError(409, "This time is already cancelled.")
            booking = connection.execute("SELECT * FROM interview_bookings WHERE slot_id = ?", (slot_id,)).fetchone()
            connection.execute("UPDATE interview_slots SET cancelled_by = ?, cancelled_at = ? WHERE id = ?", (actor, timestamp(), slot_id))
            if booking:
                # The candidate keeps their link and can pick another time.
                connection.execute("UPDATE interview_bookings SET slot_id = NULL, booked_at = NULL, booked_by = NULL,hold_until=NULL,revision=revision+1 WHERE id = ?", (booking["id"],))
                application = application_for(connection, opening_id, booking["application_id"])
                booking_notice(connection, opening, application, one(connection, "SELECT * FROM interview_bookings WHERE id=?", (booking["id"],)),
                               "cancelled", "The interview time was cancelled. Please choose another available time.")
            audit(connection, opening_id, actor, "schedule.slot_cancelled", justification, None,
                  {"round_id": round_id, "slot_id": slot_id, "released_booking": bool(booking)},
                  application_id=booking["application_id"] if booking else None)

    def revoke_booking(self, actor, opening_id, application_id, round_id, justification):
        """Resolve an outstanding appointment or link before changing a shortlist.

        Keep the booking record and audit trail. A new link requires a new staff action.
        """
        from .invitations import draft_booking_cancellation

        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active", "paused"})
            self._live_round(connection, opening, round_id)
            application = application_for(connection, opening_id, application_id)
            booking = one(connection, "SELECT * FROM interview_bookings WHERE application_id = ? AND round_id = ?",
                          (application_id, round_id))
            if booking["expires_at"] == 0 and booking["slot_id"] is None:
                return
            if connection.execute("SELECT 1 FROM round_decisions WHERE application_id = ? AND round_id = ? AND outcome = 'advance'",
                                  (application_id, round_id)).fetchone():
                raise WorkflowError(409, "This interview has a recorded completion. Keep its booking history.")
            connection.execute("UPDATE interview_bookings SET slot_id = NULL, booked_at = NULL, booked_by = NULL, expires_at = 0, hold_until=NULL, revision=revision+1 WHERE id = ?",
                               (booking["id"],))
            from .interviewers import assignments
            from .notices import booking_notice
            if assignments(connection, round_id):
                booking_notice(connection, opening, application, one(connection, "SELECT * FROM interview_bookings WHERE id=?", (booking["id"],)),
                               "cancelled", "The booking or booking link was cancelled. Recruiting will contact you.")
                message_id = None
            else:
                message_id = draft_booking_cancellation(connection, opening, application, booking, actor)
            audit(connection, opening_id, actor, "schedule.booking_revoked", justification,
                  {"slot_id": booking["slot_id"]}, {"round_id": round_id, "booking_id": booking["id"], "message_id": message_id},
                  application_id=application_id)

    def _issue(self, connection, opening, application, round_id, replace):
        """Create or replace a candidate's booking link; shared with emailed invitations."""
        if not is_current(progress(connection, opening, application), round_id):
            raise WorkflowError(409, "The candidate must be in this interview round.")
        booking = connection.execute("SELECT * FROM interview_bookings WHERE application_id = ? AND round_id = ?",
                                     (application["id"], round_id)).fetchone()
        if booking and not replace:
            raise WorkflowError(409, "A booking link already exists. Choose to replace it if needed.")
        usage.check_can_invite(connection, opening, application)
        token, expires = secrets.token_urlsafe(32), time.time() + BOOKING_DAYS * 86400
        mode = opening["candidate_access_mode"]
        if mode != "link" and (not application["email"] or not template_approved(connection, opening["id"])):
            raise WorkflowError(409, "Approve the verification email and confirm the candidate email before issuing the link.")
        if booking:
            booking_id = booking["id"]
            connection.execute("UPDATE interview_bookings SET token_digest = ?, expires_at = ?, access_mode = ? WHERE id = ?", (token_digest(token), expires, mode, booking_id))
        else:
            booking_id = identifier()
            connection.execute("INSERT INTO interview_bookings (id, round_id, application_id, token_digest, expires_at, created_at, access_mode) VALUES (?, ?, ?, ?, ?, ?, ?)",
                               (booking_id, round_id, application["id"], token_digest(token), expires, timestamp(), mode))
        return booking_id, token, expires

    def issue_link(self, actor, opening_id, application_id, round_id, replace, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            self._live_round(connection, opening, round_id)
            application = application_for(connection, opening_id, application_id)
            booking_id, token, expires = self._issue(connection, opening, application, round_id, replace)
            audit(connection, opening_id, actor, "schedule.link_issued", justification, None, {"round_id": round_id, "booking_id": booking_id},
                  application_id=application_id)
            return {"session_id": booking_id, "path": "/book/" + token, "expires_at": expires}

    def _book(self, connection, opening, booking, slot_id, actor, justification="Candidate chose an interview time"):
        from .interviewers import assignments, slot_bookable
        from .notices import booking_notice
        expire_holds(connection)
        booking = one(connection, "SELECT * FROM interview_bookings WHERE id=?", (booking["id"],))
        # Two candidates choosing one slot queue on this row, so the second sees it taken (409), not a unique violation.
        slot = connection.execute(f"SELECT * FROM interview_slots WHERE id = ? AND round_id = ?{connection.row_lock}",
                                  (slot_id, booking["round_id"])).fetchone()
        if slot is None or slot["cancelled_at"] or _start(slot) - CHANGE_CUTOFF <= _now():
            raise WorkflowError(409, "This time is no longer available. Choose another.")
        if booking["slot_id"] == slot_id:
            return
        if not slot_bookable(connection, slot, exclude_booking=booking["id"]):
            raise WorkflowError(409, "The interview panel has not confirmed availability or has a conflicting appointment.")
        if booking["slot_id"]:
            current = one(connection, "SELECT * FROM interview_slots WHERE id = ?", (booking["slot_id"],))
            if not current["cancelled_at"] and _start(current) - CHANGE_CUTOFF <= _now():
                raise WorkflowError(409, "Your interview is less than two hours away and can't be moved here. Contact the recruiting team.")
        if self._taken(connection, slot_id):
            raise WorkflowError(409, "Someone else just booked this time. Choose another.")
        panel = assignments(connection, booking["round_id"])
        hold = min(time.time() + 86400, (_start(slot) - CHANGE_CUTOFF).timestamp()) if panel else None
        connection.execute("UPDATE interview_bookings SET slot_id = ?, booked_at = ?, booked_by = ?, hold_until=?,revision=revision+1 WHERE id = ?",
                           (slot_id, timestamp(), actor, hold, booking["id"]))
        application = application_for(connection, opening["id"], booking["application_id"])
        usage.record(connection, opening["id"], application["id"])
        updated = one(connection, "SELECT * FROM interview_bookings WHERE id=?", (booking["id"],))
        booking_notice(connection, opening, application, updated, "pending" if panel else "confirmed",
                       f"Interview {'requested' if panel else 'confirmed'} for {slot['starts_at']} at {slot['location']}.")
        audit(connection, opening["id"], actor if actor != "candidate" else "candidate:booking", "schedule.booked",
              justification, {"slot_id": booking["slot_id"]}, {"round_id": booking["round_id"], "slot_id": slot_id, "by_staff": actor != "candidate"},
              application_id=booking["application_id"])

    def book_for_candidate(self, actor, opening_id, application_id, round_id, slot_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            self._live_round(connection, opening, round_id)
            application = application_for(connection, opening_id, application_id)
            booking = connection.execute("SELECT * FROM interview_bookings WHERE application_id = ? AND round_id = ?", (application_id, round_id)).fetchone()
            if booking is None:
                booking_id, _, _ = self._issue(connection, opening, application, round_id, False)
                booking = one(connection, "SELECT * FROM interview_bookings WHERE id = ?", (booking_id,))
            elif not is_current(progress(connection, opening, application), round_id):
                raise WorkflowError(409, "The candidate must be in this interview round.")
            self._book(connection, opening, booking, slot_id, actor, justification)

    def staff_calendar(self, actor, opening_id, round_id, slot_id):
        with self.database.connect() as connection:
            opening = opening_for(connection, opening_id, actor)
            round_ = self._live_round(connection, opening, round_id)
            slot = one(connection, f"SELECT * FROM interview_slots WHERE id = ? AND round_id = ?{connection.row_lock}", (slot_id, round_id))
            holder = connection.execute("""SELECT a.name FROM interview_bookings b JOIN applications a ON a.id = b.application_id
                                           WHERE b.slot_id = ?""", (slot_id,)).fetchone()
            who = holder["name"] if holder else "open time"
            return calendar_file(slot, f"{round_['name']}: {who} ({opening['title']})", f"{opening['title']} interview with {who}.")

    # Candidate: private link

    @staticmethod
    def _access(connection, token, *, mutable=False, browser=None, verify=True):
        booking = connection.execute("SELECT * FROM interview_bookings WHERE token_digest = ? AND expires_at > ?",
                                     (token_digest(token), time.time())).fetchone()
        if booking is None:
            raise InvalidAssessmentLink()
        opening = one(connection, "SELECT o.* FROM openings o JOIN applications a ON a.opening_id = o.id WHERE a.id = ?", (booking["application_id"],))
        application = application_for(connection, opening["id"], booking["application_id"])
        round_ = one(connection, "SELECT * FROM hiring_rounds WHERE id = ?", (booking["round_id"],))
        if verify:
            require_browser(connection, "booking", booking, browser)
        where = progress(connection, opening, application)
        if not reached(where, round_["id"]):
            raise InvalidAssessmentLink()
        if mutable and (opening["state"] != "active" or not is_current(where, round_["id"])):
            raise WorkflowError(409, "This interview can no longer be scheduled here. Contact the recruiting team.")
        return booking, opening, application, round_

    def candidate_state(self, token, browser=None):
        from .candidate_status import status_for
        from .interviewers import slot_bookable

        with self.database.connect(write=True) as connection:
            expire_holds(connection)
            booking, opening, application, round_ = self._access(connection, token, verify=False)
            if not browser_allowed(connection, "booking", booking, browser):
                return verification_prompt(connection, "booking", booking, opening, application)
            where = progress(connection, opening, application)
            cutoff = (_now() + CHANGE_CUTOFF).isoformat()
            free = connection.execute("""SELECT * FROM interview_slots s WHERE round_id = ? AND cancelled_at IS NULL AND starts_at > ?
                                         AND NOT EXISTS (SELECT 1 FROM interview_bookings b WHERE b.slot_id = s.id AND b.id != ?)
                                         ORDER BY starts_at""", (booking["round_id"], cutoff, booking["id"])).fetchall()
            chosen = one(connection, "SELECT * FROM interview_slots WHERE id = ?", (booking["slot_id"],)) if booking["slot_id"] else None
            return {"round_name": round_["name"], "role_title": opening["title"], "candidate_name": application["name"],
                    "interviewer": round_["interviewer"], "expires_at": booking["expires_at"],
                    "booked": _public_slot(chosen) if chosen else None, "hold_until": booking["hold_until"],
                    "on_hold": bool(where["blocked_by_round_id"]),
                    "can_change": opening["state"] == "active" and is_current(where, round_["id"])
                    and (chosen is None or _start(chosen) - CHANGE_CUTOFF > _now()),
                    "slots": [{key: slot[key] for key in ("id", "starts_at", "minutes")} for slot in free if slot["id"] != booking["slot_id"]
                              and slot_bookable(connection, slot, exclude_booking=booking["id"])]} | status_for(connection, opening, application)

    def candidate_book(self, token, slot_id, browser=None):
        with self.database.connect(write=True) as connection:
            booking, opening, _, _ = self._access(connection, token, mutable=True, browser=browser)
            self._book(connection, opening, booking, slot_id, "candidate")
        return self.candidate_state(token, browser)

    def confirm_booking(self, actor, round_id, booking_id, revision, justification):
        from .interviewers import assigned_round, assignments, slot_bookable
        from .notices import booking_notice
        with self.database.connect(write=True) as connection:
            expire_holds(connection)
            _, opening = assigned_round(connection, actor, round_id)
            check_opening_state(opening, {"active"})
            booking = one(connection, "SELECT * FROM interview_bookings WHERE id=? AND round_id=?", (booking_id, round_id))
            if booking["revision"] != revision or booking["slot_id"] is None:
                raise WorkflowError(409, "The booking changed or expired.")
            application = application_for(connection, opening["id"], booking["application_id"])
            if not is_current(progress(connection, opening, application), round_id):
                raise WorkflowError(409, "The candidate is not currently eligible for this interview.")
            if booking["hold_until"] is None:
                return {"confirmed": True}
            slot = one(connection, "SELECT * FROM interview_slots WHERE id=?", (booking["slot_id"],))
            if not slot_bookable(connection, slot, exclude_booking=booking_id):
                raise WorkflowError(409, "The interview time is no longer available.")
            inserted = connection.execute("INSERT INTO booking_confirmations VALUES (?,?,?,?) ON CONFLICT DO NOTHING",
                                          (booking_id, revision, actor, timestamp())).rowcount
            if inserted:
                audit(connection, opening["id"], actor, "schedule.interviewer_confirmed", justification, None,
                      {"booking_id": booking_id, "revision": revision}, application_id=application["id"])
            confirmed = {row[0] for row in connection.execute("SELECT staff_id FROM booking_confirmations WHERE booking_id=? AND revision=?", (booking_id, revision))}
            complete = {row["staff_id"] for row in assignments(connection, round_id)} <= confirmed
            if complete:
                connection.execute("UPDATE interview_bookings SET hold_until=NULL WHERE id=?", (booking_id,))
                updated = one(connection, "SELECT * FROM interview_bookings WHERE id=?", (booking_id,))
                booking_notice(connection, opening, application, updated, "confirmed",
                               f"Your interview is confirmed for {slot['starts_at']} at {slot['location']}.")
            return {"confirmed": complete}

    def cancel_booking(self, token, browser=None):
        with self.database.connect(write=True) as connection:
            booking, opening, application, _ = self._access(connection, token, mutable=True, browser=browser)
            if booking["slot_id"] is not None:
                slot = one(connection, "SELECT * FROM interview_slots WHERE id=?", (booking["slot_id"],))
                if _start(slot) - CHANGE_CUTOFF <= _now():
                    raise WorkflowError(409, "Contact recruiting to cancel an interview within two hours of its start.")
                self._release(connection, opening, application, booking, "candidate:booking", "Candidate cancelled the interview", "cancelled")
        return self.candidate_state(token, browser)

    @staticmethod
    def _release(connection, opening, application, booking, actor, reason, kind):
        from .notices import booking_notice
        connection.execute("UPDATE interview_bookings SET slot_id=NULL,booked_at=NULL,booked_by=NULL,hold_until=NULL,revision=revision+1 WHERE id=?", (booking["id"],))
        updated = one(connection, "SELECT * FROM interview_bookings WHERE id=?", (booking["id"],))
        booking_notice(connection, opening, application, updated, kind, "Recruiting will contact you to arrange another interview time.")
        audit(connection, opening["id"], actor, "schedule." + kind, reason, {"slot_id": booking["slot_id"]},
              {"booking_id": booking["id"]}, application_id=application["id"])

    def no_show(self, actor, opening_id, application_id, round_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active"})
            self._live_round(connection, opening, round_id)
            application = application_for(connection, opening_id, application_id)
            booking = one(connection, "SELECT * FROM interview_bookings WHERE round_id=? AND application_id=? AND slot_id IS NOT NULL", (round_id, application_id))
            slot = one(connection, "SELECT * FROM interview_slots WHERE id=?", (booking["slot_id"],))
            if _start(slot) > _now() or booking["hold_until"] is not None:
                raise WorkflowError(409, "A no-show can only be recorded after a confirmed interview start.")
            self._release(connection, opening, application, booking, actor, justification, "no_show")

    def candidate_calendar(self, token, browser=None):
        with self.database.connect() as connection:
            booking, opening, _, round_ = self._access(connection, token, browser=browser)
            if not booking["slot_id"] or booking["hold_until"] is not None:
                raise WorkflowError(404, "Choose an interview time first.")
            slot = one(connection, "SELECT * FROM interview_slots WHERE id = ?", (booking["slot_id"],))
            with_whom = f" with {round_['interviewer']}" if round_["interviewer"] else ""
            return calendar_file(slot, f"{round_['name']} · {opening['title']}", f"Your {round_['name'].lower()}{with_whom} for the {opening['title']} role. Where: {slot['location']}")
