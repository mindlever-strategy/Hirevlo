"""Hiring plans: the ordered rounds of an opening, and which round each candidate has reached.

Round 1 is always the resume screen (the M1-M5 flow). Later rounds are voice rounds (the audio
assessment) or live interviews. A plan is drafted, approved by the hiring manager, then locked.

Where a candidate stands is worked out from records that already exist, so no second copy of the
truth can drift: the screening decision for the resume screen, the latest finalist approval for a
voice round, and ``round_decisions`` for a live interview. AI only recommends; every move to the
next round is a recorded human decision.
"""

import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .database import WorkflowError, audit, encode, identifier, one, timestamp
from .email_records import decision_for
from .resume_duplicates import duplicate_blocks_progress
from .workflow import application_for, check_opening_state, opening_for


MAX_ROUNDS = 8
RoundName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=80)]
Interviewer = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]


class RoundDraft(BaseModel):
    """A round after the resume screen."""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["async_voice", "live_interview", "knockout", "written_test", "take_home", "manual_step"]
    name: RoundName
    interviewer: Interviewer | None = None
    decided_by: Literal["recruiter", "hiring_manager"] = "hiring_manager"


def _rounds(*items):
    return [RoundDraft(kind=kind, name=name) for kind, name in items]


TEMPLATES = {
    "current": ("Current flow", _rounds(("async_voice", "Voice round"), ("live_interview", "CEO interview"))),
    "generalist": ("Startup generalist", _rounds(("async_voice", "Voice round"), ("live_interview", "Founder interview"))),
    "engineer": ("Software engineer", _rounds(("async_voice", "Voice round"), ("take_home", "Take-home assignment"),
                                              ("live_interview", "Technical interview"), ("live_interview", "Founder interview"))),
    "sales": ("Sales", _rounds(("async_voice", "Voice round"), ("live_interview", "Role-play interview"),
                               ("live_interview", "Founder interview"))),
    "campus": ("Campus or fresher", _rounds(("knockout", "Eligibility questions"), ("written_test", "Aptitude test"),
                                            ("async_voice", "Voice round"), ("live_interview", "Panel interview"))),
    "frontline": ("Frontline or operations", _rounds(("knockout", "Knock-out questions"), ("live_interview", "Manager interview"))),
}


def templates():
    return [{"key": key, "name": name, "rounds": [round_.model_dump() for round_ in rounds]} for key, (name, rounds) in TEMPLATES.items()]


def insert_plan(connection, opening_id, template_key, rounds, actor, justification, *, approved=False):
    revision = connection.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM hiring_plans WHERE opening_id = ?",
                                  (opening_id,)).fetchone()[0]
    plan_id = identifier()
    now = timestamp()
    connection.execute("""INSERT INTO hiring_plans (id, opening_id, revision, template_key, created_by, created_at,
                          approved_by, approved_at, justification) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL, ?)""",
                       (plan_id, opening_id, revision, template_key, actor, now, justification))
    connection.execute("INSERT INTO hiring_rounds (id, plan_id, position, kind, name, interviewer, decided_by) VALUES (?, ?, 1, 'resume_screen', 'Resume screen', NULL, 'recruiter')",
                       (identifier(), plan_id))
    for position, round_ in enumerate(rounds, 2):
        connection.execute("INSERT INTO hiring_rounds (id, plan_id, position, kind, name, interviewer, decided_by) VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (identifier(), plan_id, position, round_.kind, round_.name, round_.interviewer, round_.decided_by))
    if approved:
        # Default plan for a new opening: the current flow, so a new opening behaves as before.
        connection.execute("UPDATE hiring_plans SET approved_at = ? WHERE id = ?", (now, plan_id))
        connection.execute("UPDATE openings SET active_plan_id = ? WHERE id = ?", (plan_id, opening_id))
    return plan_id


def plan_rounds(connection, plan_id):
    return connection.execute("SELECT * FROM hiring_rounds WHERE plan_id = ? ORDER BY position", (plan_id,)).fetchall()


def active_rounds(connection, opening):
    if not opening["active_plan_id"]:
        raise WorkflowError(409, "This opening has no approved hiring plan.")
    return plan_rounds(connection, opening["active_plan_id"])


def public_round(row):
    return {key: row[key] for key in ("id", "position", "kind", "name", "interviewer", "decided_by", "weight")}


def voice_round(connection, opening, round_id=None):
    """The voice round named, or the first one in the active plan."""
    rounds = [row for row in active_rounds(connection, opening) if row["kind"] == "async_voice"]
    if round_id is None:
        return rounds[0] if rounds else None
    match = next((row for row in rounds if row["id"] == round_id), None)
    if match is None:
        raise WorkflowError(404, "Voice round not found in this opening's hiring plan.")
    return match


def shortlist_decision(connection, opening, application):
    """The current shortlist decision that lets a candidate past the resume screen, or None."""
    decision = decision_for(connection, application["id"])
    if (decision is None or decision["disposition"] != "shortlist" or decision["screening_result_id"] is None
            or decision["criteria_id"] != opening["active_criteria_id"] or application["rescreen_required"]
            or application["stage"] not in {"decision_recorded", "communication_complete"}
            or (application["stage"] == "decision_recorded" and decision["application_version"] != application["version"])
            or duplicate_blocks_progress(connection, application)):
        return None
    return decision


def latest_voice_version(connection, opening, round_id, *, published=False):
    return connection.execute(
        """SELECT * FROM assessment_versions WHERE opening_id = ? AND criteria_id = ? AND round_id = ?
           AND (? = 0 OR approved_at IS NOT NULL)
           ORDER BY CASE WHEN ? = 1 THEN (CASE WHEN EXISTS (SELECT 1 FROM assessment_sessions s
                    WHERE s.assessment_id = assessment_versions.id) THEN 1 ELSE 0 END) ELSE 0 END DESC, revision DESC LIMIT 1""",
        (opening["id"], opening["active_criteria_id"], round_id, int(published), int(published)),
    ).fetchone()


def voice_round_members(connection, opening, round_id, members):
    """Keep the approved membership visible and determine whether it still authorizes new work."""
    from .assessment_analysis import _comparison

    version = latest_voice_version(connection, opening, round_id, published=True)
    if version is None or not connection.execute("SELECT 1 FROM assessment_finalist_approvals WHERE assessment_id = ?",
                                                (version["id"],)).fetchone():
        return set(), False, True
    approval = _comparison(connection, opening, round_id, members=members)["approved"]
    if approval is None:
        return set(), False, True
    return {row["application_id"] for row in approval["members"]}, True, approval["snapshot_current"]


def progress(connection, opening, application, rounds=None, members=None):
    """Each round's status for one candidate: passed, current, rejected, not_advanced or not_reached.

    ``members`` caches voice-round shortlists when called for many candidates.
    """
    rounds = rounds if rounds is not None else active_rounds(connection, opening)
    members = members if members is not None else {}
    statuses, current, outcome = [], None, "ready_for_final_review"
    blocked_by = None
    for row in rounds:
        if current is not None or outcome == "rejected":
            statuses.append({"round_id": row["id"], "status": "not_reached"})
            continue
        if row["kind"] == "resume_screen":
            if shortlist_decision(connection, opening, application):
                status = "passed"
            else:
                decision = decision_for(connection, application["id"])
                rejected = decision is not None and decision["disposition"] == "reject" and decision["criteria_id"] == opening["active_criteria_id"]
                status = "rejected" if rejected else "current"
        elif row["kind"] == "async_voice":
            if row["id"] not in members:
                members[row["id"]] = voice_round_members(connection, opening, row["id"], members)
            shortlisted, approved, fresh = members[row["id"]]
            status = "passed" if application["id"] in shortlisted else "not_advanced" if approved else "current"
            if status == "passed" and not fresh and blocked_by is None:
                blocked_by = row["id"]
        else:
            latest = connection.execute("""SELECT outcome FROM round_decisions WHERE application_id = ? AND round_id = ?
                                           ORDER BY decided_at DESC, rowid DESC LIMIT 1""", (application["id"], row["id"])).fetchone()
            status = "passed" if latest and latest["outcome"] == "advance" else "rejected" if latest else "current"
            if status == "passed" and blocked_by is None:
                # Records created before the readiness guards remain visible, but their
                # incomplete evidence cannot authorize additional decisions.
                from .rounds import require_completed_round
                from .identity import require_interview_confirmation
                try:
                    require_completed_round(connection, application, row)
                    if row["kind"] == "live_interview":
                        require_interview_confirmation(connection, opening, application["id"], row)
                except WorkflowError:
                    blocked_by = row["id"]
            if latest is None and row["kind"] == "knockout":
                # The hiring manager approved the knock-out rules when publishing them; meeting every rule moves the
                # candidate on. Missing a rule never rejects anyone: a person reviews it.
                session = connection.execute("""SELECT auto_result FROM round_sessions WHERE application_id = ? AND round_id = ?
                                                AND submitted_at IS NOT NULL""", (application["id"], row["id"])).fetchone()
                if session and session["auto_result"] == "pass":
                    status = "passed"
        statuses.append({"round_id": row["id"], "status": status})
        if status == "rejected":
            outcome, current = "rejected", row["id"]
        elif status in {"current", "not_advanced"}:
            outcome, current = "in_progress", row["id"]
    final = connection.execute("SELECT outcome FROM final_hiring_decisions WHERE application_id=? ORDER BY rowid DESC LIMIT 1",
                               (application["id"],)).fetchone()
    return {"rounds": statuses, "current_round_id": current, "outcome": outcome, "blocked_by_round_id": blocked_by,
            "final_outcome": final["outcome"] if final else None}


def reached(progress_, round_id):
    """True when the candidate is in this round now or has passed it."""
    status = next((item["status"] for item in progress_["rounds"] if item["round_id"] == round_id), None)
    return status in {"current", "passed", "not_advanced"}


def is_current(progress_, round_id):
    return (progress_["current_round_id"] == round_id and progress_["outcome"] == "in_progress"
            and progress_["blocked_by_round_id"] is None and not progress_.get("final_outcome"))


def _plan(connection, row):
    return dict(row) | {"rounds": [public_round(item) for item in plan_rounds(connection, row["id"])]}


def _later_round_activity(connection, opening_id):
    """True once any candidate has started a round after the resume screen."""
    return connection.execute(
        """SELECT EXISTS (SELECT 1 FROM assessment_sessions WHERE opening_id = ?)
           OR EXISTS (SELECT 1 FROM round_decisions d JOIN applications a ON a.id = d.application_id WHERE a.opening_id = ?)
           OR EXISTS (SELECT 1 FROM round_sessions r JOIN applications a ON a.id = r.application_id WHERE a.opening_id = ?)
           OR EXISTS (SELECT 1 FROM interview_bookings b JOIN applications a ON a.id = b.application_id WHERE a.opening_id = ?)""",
        (opening_id, opening_id, opening_id, opening_id)).fetchone()[0]


class HiringPlans:
    def __init__(self, database):
        self.database = database

    def state(self, actor, opening_id):
        with self.database.connect() as connection:
            opening = opening_for(connection, opening_id, actor)
            rounds = active_rounds(connection, opening)
            active = one(connection, "SELECT * FROM hiring_plans WHERE id = ?", (opening["active_plan_id"],))
            draft = connection.execute("""SELECT * FROM hiring_plans WHERE opening_id = ? AND approved_at IS NULL
                                          AND revision > ? ORDER BY revision DESC LIMIT 1""", (opening_id, active["revision"])).fetchone()
            from .scores import overall, round_scores  # scores imports modules that import this one
            members, candidates, scores = {}, [], round_scores(connection, opening, rounds)
            for application in connection.execute("SELECT * FROM applications WHERE opening_id = ? ORDER BY name, id", (opening_id,)):
                mine = scores.get(application["id"], {})
                where = progress(connection, opening, application, rounds, members)
                for item in where["rounds"]:
                    item["score"] = mine.get(item["round_id"])
                candidates.append({"application_id": application["id"], "name": application["name"]} | where | overall(rounds, mine))
            return {"active": _plan(connection, active), "draft": _plan(connection, draft) if draft else None,
                    "templates": templates(), "candidates": candidates, "locked": bool(_later_round_activity(connection, opening_id))}

    def draft(self, actor, opening_id, template_key, rounds, justification):
        if template_key not in TEMPLATES and template_key != "custom":
            raise WorkflowError(422, "Choose a known plan template or 'custom'.")
        rounds = rounds if rounds is not None else (TEMPLATES[template_key][1] if template_key in TEMPLATES else None)
        if not rounds or len(rounds) + 1 > MAX_ROUNDS:
            raise WorkflowError(422, f"A hiring plan needs between 1 and {MAX_ROUNDS - 1} rounds after the resume screen.")
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            check_opening_state(opening, {"draft", "active"})
            plan_id = insert_plan(connection, opening_id, template_key, rounds, actor, justification)
            audit(connection, opening_id, actor, "plan.drafted", justification, None,
                  {"plan_id": plan_id, "template": template_key, "rounds": [round_.model_dump() for round_ in rounds]})
        return self.state(actor, opening_id)

    def approve(self, actor, opening_id, plan_id, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"draft", "active"})
            plan = one(connection, "SELECT * FROM hiring_plans WHERE id = ? AND opening_id = ?", (plan_id, opening_id))
            latest = connection.execute("SELECT MAX(revision) FROM hiring_plans WHERE opening_id = ?", (opening_id,)).fetchone()[0]
            if plan["approved_at"] is not None or plan["revision"] != latest:
                raise WorkflowError(409, "Approve the latest draft plan. Refresh to see the current plan.")
            if _later_round_activity(connection, opening_id):
                # Phase A keeps it simple: once any candidate is past the resume screen, the plan stays as it is.
                raise WorkflowError(409, "Candidates have already started later rounds, so this opening's plan can no longer change. "
                                         "Round names and interviewers can still be edited.")
            retired_slots = [row["id"] for row in connection.execute(
                """SELECT s.id FROM interview_slots s JOIN hiring_rounds r ON r.id = s.round_id
                   WHERE r.plan_id = ? AND s.cancelled_at IS NULL""", (opening["active_plan_id"],))]
            if retired_slots:
                connection.executemany("UPDATE interview_slots SET cancelled_by = ?, cancelled_at = ? WHERE id = ?",
                                       [(actor, timestamp(), slot_id) for slot_id in retired_slots])
            connection.execute("UPDATE hiring_plans SET approved_by = ?, approved_at = ? WHERE id = ?", (actor, timestamp(), plan_id))
            connection.execute("UPDATE openings SET active_plan_id = ?, version = version + 1 WHERE id = ?", (plan_id, opening_id))
            audit(connection, opening_id, actor, "plan.approved", justification, {"plan_id": opening["active_plan_id"]},
                  {"plan_id": plan_id, "revision": plan["revision"], "retired_slots": retired_slots})
        return self.state(actor, opening_id)

    def change_round_details(self, actor, opening_id, round_id, name, interviewer, justification):
        """Rename a round or change its interviewer. The plan's structure stays locked."""
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"draft", "active", "paused"})
            row = next((item for item in active_rounds(connection, opening) if item["id"] == round_id), None)
            if row is None or row["kind"] == "resume_screen":
                raise WorkflowError(404, "Round not found in this opening's hiring plan.")
            connection.execute("UPDATE hiring_rounds SET name = ?, interviewer = ? WHERE id = ?", (name, interviewer, round_id))
            audit(connection, opening_id, actor, "round.details_changed", justification,
                  {"round_id": round_id, "name": row["name"], "interviewer": row["interviewer"]},
                  {"round_id": round_id, "name": name, "interviewer": interviewer})
        return self.state(actor, opening_id)

    def change_weights(self, actor, opening_id, weights, justification, expected_weights=None):
        """Set how much each round counts towards the overall score. Weights summarise; they never move anyone on."""
        from .scores import set_weights
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"draft", "active", "paused"})
            set_weights(connection, opening, [row for row in active_rounds(connection, opening) if row["kind"] != "resume_screen"],
                        weights, actor, justification, expected_weights)
        return self.state(actor, opening_id)

    def decide(self, actor, opening_id, application_id, round_id, outcome, justification, scorecard=None):
        """Record one candidate's outcome in a round decided by a person (every type except resume and voice)."""
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            row = next((item for item in active_rounds(connection, opening) if item["id"] == round_id), None)
            if row is None or row["kind"] in {"resume_screen", "async_voice"}:
                raise WorkflowError(404, "Round not found in this opening's hiring plan.")
            from .rounds import scorecard_areas, require_completed_round  # rounds imports this module
            areas = scorecard_areas(connection, round_id) if row["kind"] == "live_interview" else None
            if areas is None and scorecard is not None:
                raise WorkflowError(422, "This round has no published scorecard.")
            if areas is not None and (not isinstance(scorecard, dict) or set(scorecard) != set(areas) or any(
                    isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 5 for value in scorecard.values())):
                raise WorkflowError(422, "Rate every scorecard area from 1 to 5.")
            opening = opening_for(connection, opening_id, actor, row["decided_by"])
            check_opening_state(opening, {"active"})
            application = application_for(connection, opening_id, application_id)
            where = progress(connection, opening, application)
            if where["blocked_by_round_id"]:
                raise WorkflowError(409, "Review the outstanding evidence or approval in an earlier round before taking another decision.")
            if not is_current(where, round_id):
                raise WorkflowError(409, "This candidate is not waiting on this round.")
            if outcome == "advance":
                require_completed_round(connection, application, row)
                if row["kind"] == "live_interview":
                    from .interviewers import require_interview_feedback
                    from .identity import require_interview_confirmation
                    require_interview_feedback(connection, opening, application_id, row)
                    require_interview_confirmation(connection, opening, application_id, row)
            connection.execute("""INSERT INTO round_decisions (id, application_id, round_id, outcome, decided_by, decided_at, justification, scorecard)
                                  VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                               (identifier(), application_id, round_id, outcome, actor, timestamp(), justification,
                                encode(scorecard) if scorecard is not None else None))
            audit(connection, opening_id, actor, "round.decided", justification, None,
                  {"round_id": round_id, "round": row["name"], "outcome": outcome, "scorecard": scorecard}, application_id=application_id)
        return self.state(actor, opening_id)
