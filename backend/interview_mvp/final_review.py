"""Manager-owned final decisions, candidate-specific follow-ups and normal opening closure."""

import hashlib
import json
import secrets
import time
from datetime import datetime, timedelta, timezone

from .assessment import InvalidAssessmentLink
from .candidate_access import browser_allowed, require_browser, verification_prompt
from .candidate_status import status_for
from .database import WorkflowError, audit, encode, identifier, one, timestamp
from .email_records import decision_for
from .identity import template_approved
from .notices import booking_notice, draft_notice
from .plans import active_rounds, progress
from .scores import overall, round_scores
from .security import token_digest
from .workflow import application_for, check_opening_state, opening_for


TERMINAL = {"hire", "reject", "withdraw"}
SUPPLEMENTAL = {"additional_interview", "reassessment"}


def latest_decision(connection, application_id):
    return connection.execute("SELECT * FROM final_hiring_decisions WHERE application_id=? ORDER BY rowid DESC LIMIT 1",
                              (application_id,)).fetchone()


def review_evidence(connection, opening, application):
    aid = application["id"]
    rounds = active_rounds(connection, opening)
    where = progress(connection, opening, application, rounds=rounds)
    scores = round_scores(connection, opening, rounds).get(aid, {})
    screening = decision_for(connection, aid)
    profile = connection.execute("""SELECT revision,verified_at FROM resume_profile_versions WHERE application_id=?
                                    ORDER BY revision DESC LIMIT 1""", (aid,)).fetchone()
    records = {
        "round_decisions": [dict(row) for row in connection.execute("SELECT id,round_id,outcome,scorecard,decided_at FROM round_decisions WHERE application_id=? ORDER BY rowid", (aid,))],
        "round_work": [dict(row) for row in connection.execute("""SELECT s.id,s.round_id,s.content_id,s.submitted_at,s.auto_score,s.auto_result,
                       r.score,r.reviewed_at FROM round_sessions s LEFT JOIN round_reviews r ON r.session_id=s.id WHERE s.application_id=? ORDER BY s.id""", (aid,))],
        "voice": [dict(row) for row in connection.execute("""SELECT s.id,s.assessment_id,s.submitted_at,a.question_index,a.score,a.requires_review,
                  a.completed_at,r.score AS reviewed_score,r.reviewed_at FROM assessment_sessions s
                  LEFT JOIN assessment_analysis a ON a.session_id=s.id LEFT JOIN assessment_answer_reviews r
                  ON r.session_id=a.session_id AND r.question_index=a.question_index WHERE s.application_id=? ORDER BY s.id,a.question_index""", (aid,))],
        "written_alternatives": [dict(row) for row in connection.execute("""SELECT t.session_id,t.question_index,t.saved_at,t.reviewed_score,t.reviewed_at
                  FROM assessment_text_answers t JOIN assessment_sessions s ON s.id=t.session_id WHERE s.application_id=? ORDER BY t.session_id,t.question_index""", (aid,))],
        "identity": [dict(row) for row in connection.execute("SELECT id,session_id,round_id,outcome,reason,created_at FROM identity_reviews WHERE application_id=? ORDER BY rowid", (aid,))],
        "feedback": [dict(row) for row in connection.execute("SELECT id,round_id,staff_id,revision,notes,scorecard,submitted_at FROM interview_feedback WHERE application_id=? ORDER BY rowid", (aid,))],
        "followups": [dict(row) for row in connection.execute("SELECT id,reviewed_at,score,review_reason FROM candidate_followups WHERE application_id=? AND reviewed_at IS NOT NULL ORDER BY rowid", (aid,))],
        "approvals": [dict(row) for row in connection.execute("""SELECT a.id,a.snapshot,f.score FROM assessment_finalist_approvals a
                      JOIN assessment_finalists f ON f.approval_id=a.id JOIN assessment_sessions s ON s.id=f.session_id
                      WHERE s.application_id=? ORDER BY a.rowid""", (aid,))],
    }
    data = {"plan_id": opening["active_plan_id"], "criteria_id": opening["active_criteria_id"],
            "application_version": application["version"], "screening": dict(screening) if screening else None,
            "profile_revision": [profile["revision"], profile["verified_at"]] if profile else None,
            "progress": {key: where[key] for key in ("rounds", "outcome", "blocked_by_round_id")},
            "scores": scores, "weights": {row["id"]: row["weight"] for row in rounds}, "overall": overall(rounds, scores),
            "records": records}
    snapshot = hashlib.sha256(encode(data).encode()).hexdigest()
    return data | {"snapshot": snapshot}


def parse_future(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None or parsed <= datetime.now(timezone.utc):
            raise ValueError()
        return parsed.astimezone(timezone.utc).isoformat()
    except (AttributeError, ValueError):
        raise WorkflowError(422, "Give a future date and time with a time zone.") from None


class FinalReview:
    def __init__(self, database):
        self.database = database

    def state(self, actor, opening_id, application_id):
        with self.database.connect() as connection:
            opening = opening_for(connection, opening_id, actor)
            application = application_for(connection, opening_id, application_id)
            evidence = review_evidence(connection, opening, application)
            history = [dict(row) for row in connection.execute("""SELECT d.*,s.username AS reviewer FROM final_hiring_decisions d
                       LEFT JOIN staff s ON s.id=d.decided_by WHERE application_id=? ORDER BY d.rowid DESC""", (application_id,))]
            return {"evidence": evidence, "decisions": history,
                    "followups": [dict(row) for row in connection.execute("SELECT * FROM candidate_followups WHERE application_id=? ORDER BY rowid DESC", (application_id,))],
                    "status_link": connection.execute("SELECT 1 FROM candidate_status_links WHERE application_id=? AND expires_at>?", (application_id, time.time())).fetchone() is not None}

    def _record(self, connection, opening, application, actor, outcome, reason, snapshot, prior_id, review_at=None, instructions=None):
        check_opening_state(opening, {"active", "paused"} if outcome == "withdraw" else {"active"})
        current = latest_decision(connection, application["id"])
        evidence = review_evidence(connection, opening, application)
        if (current["id"] if current else None) != prior_id or evidence["snapshot"] != snapshot:
            raise WorkflowError(409, "The decision or evidence changed. Refresh and review it again.")
        if current and current["outcome"] == "withdraw" and outcome != "withdraw":
            raise WorkflowError(409, "The candidate withdrew; a new application requires consent.")
        if current and current["outcome"] == "withdraw" and outcome == "withdraw":
            return current["id"]
        if outcome in {"hire", "hold"} | SUPPLEMENTAL:
            if evidence["progress"]["outcome"] != "ready_for_final_review" or evidence["progress"]["blocked_by_round_id"]:
                raise WorkflowError(409, "Complete the hiring plan and resolve outstanding evidence before making this decision.")
        pending = connection.execute("SELECT 1 FROM candidate_followups WHERE application_id=? AND reviewed_at IS NULL AND cancelled_at IS NULL",
                                     (application["id"],)).fetchone()
        if pending and outcome not in {"reject", "withdraw"}:
            raise WorkflowError(409, "Complete the outstanding candidate-specific follow-up first.")
        if outcome == "hold" or outcome in SUPPLEMENTAL:
            review_at = parse_future(review_at)
        if outcome in SUPPLEMENTAL and not instructions:
            raise WorkflowError(422, "Provide the additional interview or reassessment instructions.")
        decision_id = identifier()
        connection.execute("""INSERT INTO final_hiring_decisions VALUES (?,?,?,?,?,?,?,?,?,?,?, ?,?)""",
                           (decision_id, opening["id"], application["id"], opening["active_plan_id"],
                            opening["active_criteria_id"], snapshot, encode(evidence), outcome, reason, review_at, actor, timestamp(), prior_id))
        if outcome in SUPPLEMENTAL:
            connection.execute("""INSERT INTO candidate_followups (id,application_id,decision_id,instructions,due_at)
                                   VALUES (?,?,?,?,?)""", (identifier(), application["id"], decision_id, instructions, review_at))
        if outcome in {"reject", "withdraw"}:
            connection.execute("UPDATE candidate_followups SET cancelled_at=? WHERE application_id=? AND reviewed_at IS NULL AND cancelled_at IS NULL",
                               (timestamp(), application["id"]))
        if outcome in TERMINAL:
            # Release future appointments and unbooked links. Historical interview bookings stay available to staff.
            for booking in connection.execute("""SELECT b.* FROM interview_bookings b LEFT JOIN interview_slots s ON s.id=b.slot_id
                    WHERE b.application_id=? AND (b.expires_at>0 OR b.slot_id IS NOT NULL)
                    AND (b.slot_id IS NULL OR s.starts_at>?)""", (application["id"], timestamp())).fetchall():
                connection.execute("""UPDATE interview_bookings SET slot_id=NULL,booked_at=NULL,booked_by=NULL,
                    expires_at=0,hold_until=NULL,revision=revision+1 WHERE id=?""", (booking["id"],))
                updated = one(connection, "SELECT * FROM interview_bookings WHERE id=?", (booking["id"],))
                if booking["slot_id"]:
                    booking_notice(connection, opening, application, updated, "cancelled", "The scheduled interview has been cancelled.")
        audit(connection, opening["id"], actor or "candidate:status", "hiring.final_decision", reason,
              {"prior_id": prior_id}, {"decision_id": decision_id, "outcome": outcome, "snapshot": snapshot},
              application_id=application["id"])
        messages = {
            "hire": "The hiring manager has approved your selection. The recruiting team will contact you about next steps.",
            "reject": "Thank you for your time. We have decided not to proceed with your application.",
            "hold": "Your application remains under consideration. We will review it again on " + (review_at or "") + ".",
            "additional_interview": "We would like to arrange another interview. " + (instructions or ""),
            "reassessment": "We would like you to complete an additional assessment. " + (instructions or ""),
            "withdraw": "Your application has been withdrawn. Thank you for your interest.",
        }
        draft_notice(connection, opening, application, "final_outcome", decision_id, "Update on your application",
                     messages[outcome], actor=actor)
        return decision_id

    def decide(self, actor, opening_id, application_id, outcome, reason, snapshot, prior_id, review_at=None, instructions=None):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter" if outcome == "withdraw" else "hiring_manager")
            application = application_for(connection, opening_id, application_id)
            self._record(connection, opening, application, actor, outcome, reason, snapshot, prior_id, review_at, instructions)
        return self.state(actor, opening_id, application_id)

    def review_followup(self, actor, opening_id, application_id, followup_id, score, reason):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"active"})
            application_for(connection, opening_id, application_id)
            item = one(connection, "SELECT * FROM candidate_followups WHERE id=? AND application_id=?", (followup_id, application_id))
            current = latest_decision(connection, application_id)
            if current is None or item["decision_id"] != current["id"] or item["cancelled_at"] or item["reviewed_at"]:
                raise WorkflowError(409, "This follow-up is no longer open for review.")
            if current["outcome"] == "reassessment" and item["submitted_at"] is None:
                raise WorkflowError(409, "Wait for the candidate's additional submission.")
            connection.execute("UPDATE candidate_followups SET reviewed_by=?, reviewed_at=?,score=?,review_reason=? WHERE id=?",
                               (actor, timestamp(), score, reason, followup_id))
            audit(connection, opening_id, actor, "hiring.followup_reviewed", reason, None,
                  {"followup_id": followup_id, "score": score}, application_id=application_id)
        return self.state(actor, opening_id, application_id)

    def issue_status_link(self, actor, opening_id, application_id, base_url, reason):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"active", "paused"})
            application = application_for(connection, opening_id, application_id)
            if not application["email"] or not template_approved(connection, opening_id):
                raise WorkflowError(409, "Approve the verification email and confirm candidate email first.")
            token = secrets.token_urlsafe(32)
            expires = time.time() + 14 * 86400
            link = connection.execute("SELECT * FROM candidate_status_links WHERE application_id=?", (application_id,)).fetchone()
            link_id = link["id"] if link else identifier()
            digest = token_digest(token)
            connection.execute("""INSERT INTO candidate_status_links(id,application_id,token_digest,expires_at,created_at) VALUES (?,?,?,?,?)
                ON CONFLICT(application_id) DO UPDATE SET token_digest=excluded.token_digest,expires_at=excluded.expires_at""",
                (link_id, application_id, digest, expires, timestamp()))
            path = "/status/" + token
            draft_notice(connection, opening, application, "status_link", link_id, "Your application status",
                         "You can check your application and any additional steps here: " + base_url.rstrip("/") + path,
                         event_key=f"status:{link_id}:{digest}", context={"digest": digest}, actor=actor)
            audit(connection, opening_id, actor, "hiring.status_link_issued", reason, None,
                  {"link_id": link_id}, application_id=application_id)
            return {"path": path, "expires_at": expires}

    @staticmethod
    def _access(connection, token, *, verify=True, browser=None):
        link = connection.execute("SELECT * FROM candidate_status_links WHERE token_digest=? AND expires_at>?", (token_digest(token), time.time())).fetchone()
        if link is None:
            raise InvalidAssessmentLink()
        application = one(connection, "SELECT * FROM applications WHERE id=?", (link["application_id"],))
        opening = one(connection, "SELECT * FROM openings WHERE id=?", (application["opening_id"],))
        if verify:
            require_browser(connection, "status", link, browser)
        return link, opening, application

    def candidate_state(self, token, browser=None):
        with self.database.connect() as connection:
            link, opening, application = self._access(connection, token, verify=False)
            if not browser_allowed(connection, "status", link, browser):
                return verification_prompt(connection, "status", link, opening, application)
            decision = latest_decision(connection, application["id"])
            item = connection.execute("""SELECT f.id,f.instructions,f.due_at,f.response,f.submitted_at,f.reviewed_at,d.outcome
                FROM candidate_followups f JOIN final_hiring_decisions d ON d.id=f.decision_id
                WHERE f.application_id=? AND f.cancelled_at IS NULL AND f.decision_id=?""",
                (application["id"], decision["id"] if decision else None)).fetchone()
            return {"role_title": opening["title"], "candidate_name": application["name"], "expires_at": link["expires_at"],
                    "can_withdraw": opening["state"] in {"active", "paused"} and (decision is None or decision["outcome"] not in TERMINAL),
                    "followup": dict(item) if item else None} | status_for(connection, opening, application)

    def submit_followup(self, token, followup_id, response, browser):
        with self.database.connect(write=True) as connection:
            _, opening, application = self._access(connection, token, browser=browser)
            check_opening_state(opening, {"active"})
            item = one(connection, "SELECT * FROM candidate_followups WHERE id=? AND application_id=?", (followup_id, application["id"]))
            decision = latest_decision(connection, application["id"])
            if item["cancelled_at"] or item["reviewed_at"] or decision is None or decision["id"] != item["decision_id"] or decision["outcome"] != "reassessment":
                raise WorkflowError(409, "This follow-up is unavailable.")
            parse_future(item["due_at"])
            if item["submitted_at"]:
                if item["response"] != response:
                    raise WorkflowError(409, "The submitted response is locked.")
            else:
                connection.execute("UPDATE candidate_followups SET response=?,submitted_at=? WHERE id=?", (response, timestamp(), followup_id))
        return self.candidate_state(token, browser)

    def candidate_withdraw(self, token, reason, browser):
        with self.database.connect(write=True) as connection:
            _, opening, application = self._access(connection, token, browser=browser)
            current = latest_decision(connection, application["id"])
            if current and current["outcome"] in TERMINAL:
                if current["outcome"] != "withdraw":
                    raise WorkflowError(409, "Contact the recruiting team about this completed application.")
            else:
                self._record(connection, opening, application, None, "withdraw", reason,
                             review_evidence(connection, opening, application)["snapshot"], current["id"] if current else None)
        return self.candidate_state(token, browser)

    @staticmethod
    def _blockers(connection, opening):
        from .candidate_email import CandidateEmail
        pending, notices, appointments = [], [], []
        for application in connection.execute("SELECT * FROM applications WHERE opening_id=?", (opening["id"],)):
            final = latest_decision(connection, application["id"])
            if final is None or final["outcome"] not in TERMINAL or final["snapshot"] != review_evidence(connection, opening, application)["snapshot"]:
                pending.append(application["id"])
            for message in CandidateEmail(None)._details(connection, application["id"], opening)["messages"]:
                if message["decision_current"] and not any(send["delivery"] in {"accepted", "delivered"} for send in message["sends"]):
                    notices.append(message["id"])
            appointments.extend(row["id"] for row in connection.execute("""SELECT b.id FROM interview_bookings b JOIN interview_slots s ON s.id=b.slot_id
                    WHERE b.application_id=? AND s.starts_at>?""", (application["id"], timestamp())))
        tasks = [row["id"] for row in connection.execute("""SELECT id FROM tasks WHERE opening_id=? AND
            (status IN ('queued','running','reconcile') OR (kind='candidate_email' AND status='failed'))""", (opening["id"],))]
        analysis = [f"{row['session_id']}:{row['question_index']}" for row in connection.execute("""SELECT a.session_id,a.question_index
            FROM assessment_analysis a JOIN assessment_sessions s ON s.id=a.session_id WHERE s.opening_id=?
            AND (a.status IN ('queued','running') OR a.cleanup_needed=1)""", (opening["id"],))]
        return {"pending_candidates": pending, "appointments": appointments, "unsent_messages": notices,
                "provider_tasks": tasks, "assessment_jobs": analysis}

    def closure(self, actor, opening_id, close=False, justification=None):
        with self.database.connect(write=close) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager" if close else None)
            blockers = self._blockers(connection, opening)
            if close:
                check_opening_state(opening, {"active", "paused"})
                if any(blockers.values()):
                    raise WorkflowError(409, "Resolve the listed closure blockers before closing.")
                connection.execute("UPDATE openings SET state='closed', closed_at=?, version=version+1 WHERE id=?",
                                   (timestamp(), opening_id))
                connection.execute("""UPDATE interview_slots SET cancelled_at=?, cancelled_by=? WHERE round_id IN
                    (SELECT id FROM hiring_rounds WHERE plan_id=?) AND cancelled_at IS NULL
                    AND NOT EXISTS (SELECT 1 FROM interview_bookings WHERE slot_id=interview_slots.id)""",
                    (timestamp(), actor, opening["active_plan_id"]))
                audit(connection, opening_id, actor, "opening.closed", justification, {"state": opening["state"]}, {"state": "closed"})
            return {"blockers": blockers, "state": "closed" if close else opening["state"]}
