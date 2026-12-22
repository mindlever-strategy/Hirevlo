"""The scheduling agent: rules only, no model. It offers times that fit the panel, and says what is overdue.

It knows this app's calendar and nothing else: interviewers still confirm each time, and somebody still checks the outside
calendar, exactly as before. Working hours come from INTERVIEW_WORKING_HOURS, for example "10:00-18:00+05:30".
"""

from datetime import datetime, time as clock_time, timedelta, timezone
import hashlib
import logging
import os
import re
import time

from ..interviewers import assignments, slot_conflict
from ..plans import active_rounds, is_current, progress
from ..rounds import published_content
from ..scheduling import _start

logger = logging.getLogger(__name__)
DEFAULT_HOURS = "10:00-18:00+05:30"
MOST_SLOTS = 8
DAYS_AHEAD = 15
CHASE_BEFORE_SECONDS = 12 * 3600
ATTENDANCE_AFTER = timedelta(hours=2)


def working_hours(environ=os.environ):
    """(first start, end of day, time zone)."""
    value = (environ.get("INTERVIEW_WORKING_HOURS") or DEFAULT_HOURS).strip()
    match = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)([+-])(\d\d):([0-5]\d)", value)
    if match and (match[1], match[2]) < (match[3], match[4]) and int(match[6]) <= 14:
        zone = timezone((1 if match[5] == "+" else -1) * timedelta(hours=int(match[6]), minutes=int(match[7])))
        return clock_time(int(match[1]), int(match[2])), clock_time(int(match[3]), int(match[4])), zone
    logger.warning("INTERVIEW_WORKING_HOURS must look like 10:00-18:00+05:30; using %s", DEFAULT_HOURS)
    return working_hours({})


def future_slots(connection, round_id, now):
    return [slot for slot in connection.execute("SELECT * FROM interview_slots WHERE round_id = ? AND cancelled_at IS NULL ORDER BY starts_at",
                                                (round_id,)).fetchall() if _start(slot) > now]


def free_times(connection, round_, minutes, count, now, hours):
    """The next `count` starts inside working hours that clash with nothing this app knows about: at most four a day."""
    first, last, zone = hours
    offered = [(_start(slot), _start(slot) + timedelta(minutes=slot["minutes"])) for slot in future_slots(connection, round_["id"], now)]
    found, day = [], (now.astimezone(zone) + timedelta(days=2)).date()
    for _ in range(DAYS_AHEAD):
        start, today = datetime.combine(day, first, zone), 0
        while day.weekday() < 5 and today < 4 and start + timedelta(minutes=minutes) <= datetime.combine(day, last, zone):
            end = start + timedelta(minutes=minutes)
            if not any(start < other_end and other_start < end for other_start, other_end in offered) \
                    and not slot_conflict(connection, round_["id"], start.isoformat(), minutes):
                found.append(start.astimezone(timezone.utc).isoformat())
                today += 1
                if len(found) == count:
                    return found
            start += timedelta(minutes=30 * -(-(minutes + 15) // 30))       # leave a quarter of an hour, then the next half hour
        day += timedelta(days=1)
    return found


def _slot_draft(connection, opening, round_, waiting, now, hours):
    slots = future_slots(connection, round_["id"], now)
    taken = {row["slot_id"] for row in connection.execute("SELECT slot_id FROM interview_bookings WHERE round_id = ? AND slot_id IS NOT NULL", (round_["id"],))}
    missing = len(waiting) - sum(slot["id"] not in taken for slot in slots)
    if missing <= 0 or (opening["candidate_access_mode"] == "email_code" and not assignments(connection, round_["id"])):
        return None
    import json
    content = published_content(connection, round_["id"])
    minutes = json.loads(content["content"])["duration_minutes"] if content else 45
    starts = free_times(connection, round_, minutes, min(MOST_SLOTS, max(3, missing + 1)), now, hours)
    if not starts:
        return None
    previous = connection.execute("SELECT location FROM interview_slots WHERE round_id = ? ORDER BY created_at DESC LIMIT 1", (round_["id"],)).fetchone()
    known = [slot["id"] for slot in slots]
    key = hashlib.sha256(" ".join(sorted([application["id"] for application in waiting] + known)).encode()).hexdigest()[:24]
    return {"action": "schedule.slots", "dedupe_key": f"slots:{round_['id']}:{key}",
            "summary": f"Offer {len(starts)} times for {round_['name']} · {len(waiting)} waiting",
            "payload": {"round_id": round_["id"], "starts": starts, "minutes": minutes, "location": previous["location"] if previous else "", "known": known},
            "evidence": [{"label": "After you approve", "kind": "note", "outcome": "next", "excerpts": [], "rationale":
                          "Each interviewer confirms the times, and somebody checks their outside calendar. Candidates can book only then."}]}


def plan_scheduling(database, opening_id, shadow):
    from .orchestrator import _applications, _opening, write_proposals
    drafts, now, hours = [], datetime.now(timezone.utc), working_hours()
    with database.connect() as connection:
        opening = _opening(connection, opening_id)
        if opening is None:
            return 0
        rounds, members = active_rounds(connection, opening), {}
        waiting = {round_["id"]: [] for round_ in rounds if round_["kind"] == "live_interview"}
        for application in _applications(connection, opening_id):
            where = progress(connection, opening, application, rounds, members)
            round_ = next((item for item in rounds if item["id"] == where["current_round_id"]), None)
            if round_ is None or round_["id"] not in waiting or not is_current(where, round_["id"]):
                continue
            booking = connection.execute("SELECT * FROM interview_bookings WHERE application_id = ? AND round_id = ?",
                                         (application["id"], round_["id"])).fetchone()
            if booking is None or booking["slot_id"] is None:
                waiting[round_["id"]].append(application)
                continue
            slot = connection.execute("SELECT * FROM interview_slots WHERE id = ?", (booking["slot_id"],)).fetchone()
            if booking["hold_until"] is not None:
                if 0 < booking["hold_until"] - time.time() < CHASE_BEFORE_SECONDS:
                    confirmed = {row["staff_id"] for row in connection.execute(
                        "SELECT staff_id FROM booking_confirmations WHERE booking_id = ? AND revision = ?", (booking["id"], booking["revision"]))}
                    missing = [row["username"] for row in assignments(connection, round_["id"]) if row["staff_id"] not in confirmed]
                    drafts.append({"action": "schedule.chase", "application_id": application["id"], "dedupe_key": f"chase:{booking['id']}:{booking['revision']}",
                                   "summary": f"{application['name']}'s {round_['name']} is about to lapse",
                                   "payload": {"booking_id": booking["id"], "revision": booking["revision"], "starts": [slot["starts_at"]]},
                                   "evidence": [{"label": "Not confirmed yet", "kind": "note", "outcome": "overdue", "excerpts": [],
                                                 "rationale": ", ".join(missing) + " must confirm, or the candidate loses this time."}]})
            elif _start(slot) + timedelta(minutes=slot["minutes"]) + ATTENDANCE_AFTER < now and connection.execute(
                    "SELECT 1 FROM interview_feedback WHERE application_id = ? AND round_id = ?", (application["id"], round_["id"])).fetchone() is None:
                drafts.append({"action": "schedule.attendance", "application_id": application["id"], "dedupe_key": f"attendance:{booking['id']}:{booking['revision']}",
                               "summary": f"Did {application['name']} attend {round_['name']}?",
                               "payload": {"round_id": round_["id"], "booking_id": booking["id"], "revision": booking["revision"], "starts": [slot["starts_at"]],
                                           "attended": None},
                               "evidence": [{"label": "No feedback yet", "kind": "note", "outcome": "overdue", "excerpts": [],
                                             "rationale": "The interview time has passed and no interviewer has submitted a scorecard."}]})
        for round_ in rounds:
            draft = _slot_draft(connection, opening, round_, waiting[round_["id"]], now, hours) if waiting.get(round_["id"]) else None
            drafts += [draft] if draft else []
    return write_proposals(database, opening_id, "scheduling", shadow, drafts)
