"""Decide what each candidate needs next. Plain rules, no model: the same records always lead to the same work.

A pass over an opening retires proposals that are out of date, then lets each switched-on agent look for work. An agent
either starts internal work (a screening of a verified resume) or writes a proposal. Dedupe keys make a repeated pass,
or two processes doing the same pass, harmless.

`planner(agent)` functions take (database, opening_id, shadow) and are listed in PLANNERS.
"""

import json
import logging
import os
import time

from ..candidate_email import CandidateEmail, template_content
from ..database import WorkflowError, encode, identifier, timestamp
from ..email_records import decision_for, decision_is_current
from ..identity import CODE_BODY, CODE_SUBJECT, template_approved
from ..invitations import KINDS, invitation_is_current, invitation_preview
from ..notices import REMINDER
from ..operations import agents_paused
from ..plans import active_rounds, is_current, latest_voice_version, progress, shortlist_decision
from ..resume_duplicates import duplicate_blocks_progress
from ..rounds import published_content
from ..screening import is_reviewable, latest_result
from ..resume_intake import current_profile
from ..workflow import enqueue_task, latest_resume_revision, screening_operation, start_screening
from .actions import outcome_message, reminder_message, round_messages, screening_flags, session_for_round
from .mode import agent_model_id, agent_switches
from .proposals import propose, sweep

logger = logging.getLogger(__name__)
ACTOR = "system:orchestrator"
FULL_PASS_SECONDS = 60          # some work falls due with time alone (reminders, expired links)
REMIND_BEFORE_SECONDS = 48 * 3600
REMIND_AFTER_SECONDS = 24 * 3600


def _applications(connection, opening_id):
    return connection.execute("SELECT * FROM applications WHERE opening_id = ? AND linked_application_id IS NULL ORDER BY name, id",
                              (opening_id,)).fetchall()


def _opening(connection, opening_id):
    return connection.execute("SELECT * FROM openings WHERE id = ? AND state = 'active'", (opening_id,)).fetchone()


def write_proposals(database, opening_id, agent, shadow, drafts):
    """Store what a planner prepared. Each is its own transaction, so one bad draft cannot lose the others."""
    made = 0
    for draft in drafts:
        with database.connect() as connection:
            known = connection.execute("SELECT status, outcome FROM agent_proposals WHERE dedupe_key = ?", (draft["dedupe_key"],)).fetchone()
        if known and (known["status"] != "stale" or known["outcome"]):
            continue
        with database.connect(write=True) as connection:
            made += propose(connection, opening_id=opening_id, agent=agent, shadow=shadow, **draft) is not None
    return made


# ---- screening -------------------------------------------------------------------------------------------------------------

def screening_evidence_lines(result):
    content = json.loads(result["result"])
    excerpts = {item["id"]: item for item in content["evidence"]}
    findings = {item["criterion_id"]: item for item in content["findings"]}
    return [{"label": criterion["label"], "kind": criterion["kind"], "outcome": findings[criterion["id"]]["outcome"],
             "rationale": findings[criterion["id"]]["rationale"],
             "excerpts": [{"text": excerpts[ref]["excerpt"], "location": excerpts[ref]["location"]}
                          for ref in findings[criterion["id"]]["evidence_ids"] if ref in excerpts]}
            for criterion in content["criteria"]]


def review_wording(content):
    """Why a manual review is one, for the summary line."""
    if content.get("review") == "one_question":
        return f" · One question away: {content['open_points'][0]}"
    return {"check_first": " · Check first", "several_unknowns": f" · {len(content.get('open_points', []))} things to ask about",
            "unlikely": " · Unlikely match"}.get(content.get("review"), "")


def plan_screening(database, opening_id, shadow):
    ready, drafts = [], []
    with database.connect() as connection:
        opening = _opening(connection, opening_id)
        if opening is None or opening["active_criteria_id"] is None:
            return 0
        for application in _applications(connection, opening_id):
            waiting = application["stage"] == "ready_to_screen" or (
                application["rescreen_required"] and application["stage"] in {"screening_review", "decision_recorded"})
            if waiting and not duplicate_blocks_progress(connection, application):
                resume = latest_resume_revision(connection, application["id"])
                if resume and resume["verified_at"] and not connection.execute(
                        "SELECT 1 FROM tasks WHERE operation_id = ?",
                        (screening_operation(application, resume["revision"], opening["active_criteria_id"]),)).fetchone():
                    ready.append((application["id"], application["version"]))
                continue
            result = latest_result(connection, application["id"])
            if not is_reviewable(connection, opening, application, result):
                continue
            recommendation = result["recommendation"]
            choice = None if recommendation == "manual_review" else recommendation
            score = "no score" if result["score"] is None else f"{result['score']:g}/100"
            content = json.loads(result["result"])
            wording = {"shortlist": "Shortlist", "reject": "Turn down", "manual_review": "Decide on"}[recommendation]
            drafts.append({
                "action": "screening.decide", "application_id": application["id"], "dedupe_key": f"screening:{result['id']}",
                "summary": f"{wording} {application['name']} · {score}, {result['coverage']:g}% of the criteria evidenced{review_wording(content)}",
                "payload": {"result_id": result["id"], "version": application["version"], "recommendation": recommendation,
                            "disposition": choice, "reasons": content["reasons"]},
                "evidence": screening_evidence_lines(result), "flags": screening_flags(result)})
    started = 0
    for application_id, version in ([] if shadow else ready):       # shadow mode must not start anything
        with database.connect(write=True) as connection:
            opening = _opening(connection, opening_id)
            application = connection.execute(f"SELECT * FROM applications WHERE id = ?{connection.row_lock}", (application_id,)).fetchone()
            if opening is None or application is None:
                continue
            try:
                start_screening(connection, opening, application, opening["active_criteria_id"], version, ACTOR,
                                "Started automatically: the resume is verified and the role criteria are approved")
                started += 1
            except WorkflowError as error:
                logger.info("Screening not started: %s", error)     # the record changed since it was read; the next pass looks again
    return started + write_proposals(database, opening_id, "screening", shadow, drafts)


# ---- communication ---------------------------------------------------------------------------------------------------------

def _round_ready(connection, opening, round_, application=None):
    """Is there something behind the link yet? An invitation to an unpublished round would be refused anyway."""
    if round_["kind"] == "async_voice":
        from ..assessment import clarifications_pending
        if application is not None and clarifications_pending(connection, application["id"]):
            return False        # follow-up questions are waiting for approval; issuing now would be refused
        return latest_voice_version(connection, opening, round_["id"], published=True) is not None
    if round_["kind"] == "live_interview":
        from ..interviewers import slot_bookable
        from ..scheduling import _start
        from datetime import datetime, timezone
        return any(_start(slot) > datetime.now(timezone.utc) and slot_bookable(connection, slot) for slot in connection.execute(
            "SELECT * FROM interview_slots WHERE round_id = ? AND cancelled_at IS NULL", (round_["id"],)).fetchall())
    return published_content(connection, round_["id"]) is not None


def _needs_code(connection, opening, round_):
    """The one-time approval of the verification-code email has to come before a protected link."""
    if template_approved(connection, opening["id"]) is not None:
        return False
    if round_["kind"] == "async_voice":
        from ..assessment import version_settings
        return version_settings(latest_voice_version(connection, opening, round_["id"], published=True))["identity_mode"] != "link"
    return opening["candidate_access_mode"] != "link"


def plan_communication(database, opening_id, shadow):
    drafts, email = [], CandidateEmail(database)
    now = time.time()
    with database.connect() as connection:
        opening = _opening(connection, opening_id)
        if opening is None:
            return 0
        rounds, members = active_rounds(connection, opening), {}
        by_id = {row["id"]: row for row in rounds}
        for application in _applications(connection, opening_id):
            if application["email"] is None or duplicate_blocks_progress(connection, application):
                continue
            finalized = email._finalized(connection, application["id"])
            decision = decision_for(connection, application["id"])
            if decision_is_current(decision, opening, application) and not finalized and outcome_message(connection, decision["id"]) is None:
                subject, body = template_content(decision["disposition"], application, opening)
                drafts.append({"action": "email.outcome", "application_id": application["id"], "dedupe_key": f"outcome:{decision['id']}",
                               "summary": f"Tell {application['name']}: {decision['disposition']}",
                               "payload": {"decision_id": decision["id"], "recipient": application["email"], "subject": subject, "body": body}})
            if connection.execute("SELECT 1 FROM email_messages WHERE application_id = ?", (application["id"],)).fetchone():
                for message in email._details(connection, application["id"], opening)["messages"]:
                    version = message["current"]
                    if message["decision_current"] and not message["locked"] and not any(
                            send["version_id"] == version["id"] for send in message["sends"]):
                        drafts.append({"action": "email.send", "application_id": application["id"], "dedupe_key": f"email:{version['id']}",
                                       "summary": f"{version['subject']} · to {version['recipient']}",
                                       "payload": {"message_id": message["id"], "version_id": version["id"], "recipient": version["recipient"],
                                                   "subject": version["subject"], "body": version["body"]}})
            where = progress(connection, opening, application, rounds, members)
            round_ = by_id.get(where["current_round_id"])
            if round_ is None or round_["kind"] not in KINDS or not is_current(where, round_["id"]) \
                    or shortlist_decision(connection, opening, application) is None or not _round_ready(connection, opening, round_, application):
                continue
            if _needs_code(connection, opening, round_):
                drafts.append({"action": "email.code_template", "dedupe_key": f"code-email:{opening_id}",
                               "summary": "Approve the verification-code email once for this opening",
                               "payload": {"subject": CODE_SUBJECT.format(role=opening["title"]),
                                           "body": CODE_BODY.format(name="<candidate name>", code="123456")}})
                continue
            session = session_for_round(connection, application["id"], round_)
            messages = round_messages(connection, application["id"], round_["id"])
            booked = round_["kind"] == "live_interview" and session is not None and session["slot_id"]
            live = session is not None and session["expires_at"] > now
            if booked or (session is not None and KINDS[round_["kind"]] != "booking" and session["submitted_at"]):
                continue
            if not live and not any(invitation_is_current(connection, opening, application, message) for message in messages):
                subject, body = invitation_preview(application, opening, round_)
                drafts.append({"action": "email.invite", "application_id": application["id"],
                               "dedupe_key": f"invite:{application['id']}:{round_['id']}:{len(messages)}",
                               "summary": f"Invite {application['name']} to {round_['name']}", "flags": ["expired_link"] if session else [],
                               "payload": {"round_id": round_["id"], "earlier": len(messages), "recipient": application["email"],
                                           "subject": subject, "body": body}})
            elif live and KINDS[round_["kind"]] != "booking" and session["expires_at"] - now < REMIND_BEFORE_SECONDS \
                    and now - _epoch(session["created_at"]) > REMIND_AFTER_SECONDS and reminder_message(connection, session["id"]) is None:
                drafts.append({"action": "email.reminder", "application_id": application["id"], "dedupe_key": f"reminder:{session['id']}",
                               "summary": f"Remind {application['name']}: {round_['name']} closes within two days",
                               "payload": {"round_id": round_["id"], "session_id": session["id"], "recipient": application["email"],
                                           "kind": "assessment" if round_["kind"] == "async_voice" else "round",
                                           "subject": REMINDER[0], "body": REMINDER[1]}})
    return plan_replies(database, opening_id) + write_proposals(database, opening_id, "communication", shadow, drafts)


def _epoch(value):
    from datetime import datetime
    return datetime.fromisoformat(value).timestamp()


# ---- work for a model ------------------------------------------------------------------------------------------------------

def queue_agent_tasks(database, wanted):
    """Queue `agent_task` work: (application id, operation id, payload). Each operation runs once; one that was cancelled
    because the application moved on meanwhile may be queued again, up to three times."""
    queued = 0
    for application_id, operation, payload in wanted:
        with database.connect(write=True) as connection:
            application = connection.execute(f"SELECT * FROM applications WHERE id = ?{connection.row_lock}", (application_id,)).fetchone()
            earlier = connection.execute("SELECT status FROM tasks WHERE operation_id LIKE ?", (operation + ":%",)).fetchall()
            if application is None or len(earlier) >= 3 or any(row["status"] != "cancelled" for row in earlier):
                continue
            enqueue_task(connection, application, "agent_task", payload, operation_id=f"{operation}:{len(earlier)}")
            queued += 1
    return queued


def plan_resume_check(database, opening_id, shadow):
    if not agent_model_id("resume_check"):
        return 0
    wanted = []
    with database.connect() as connection:
        if _opening(connection, opening_id) is None:
            return 0
        for application in _applications(connection, opening_id):
            profile = current_profile(connection, application["id"]) if application["stage"] == "parse_review" else None
            # Only what the reader extracted. Once a person has edited the profile, the check would second-guess them.
            if profile and not profile["verified_at"] and profile["created_by"] == "system:resume-worker":
                wanted.append((application["id"], f"resume-check:{application['id']}:{profile['revision']}",
                               {"agent": "resume_check", "switch": "resume_check", "revision": profile["revision"]}))
    return queue_agent_tasks(database, wanted)


def plan_replies(database, opening_id):
    if not agent_model_id("communication"):
        return 0
    with database.connect() as connection:
        if _opening(connection, opening_id) is None:
            return 0
        rows = connection.execute(
            """SELECT r.id, a.id AS application_id FROM email_replies r JOIN applications a ON a.id = r.application_id
               WHERE a.opening_id = ? AND a.linked_application_id IS NULL AND r.handled_at IS NULL
                 AND NOT EXISTS (SELECT 1 FROM email_messages m WHERE m.reply_id = r.id) ORDER BY r.received_at, r.id""", (opening_id,)).fetchall()
        proposed = {row["dedupe_key"] for row in connection.execute(
            "SELECT dedupe_key FROM agent_proposals WHERE opening_id = ? AND action = 'email.reply'", (opening_id,))}
    return queue_agent_tasks(database, [
        (row["application_id"], f"agent-reply:{row['id']}", {"agent": "reply", "switch": "communication", "reply_id": row["id"]})
        for row in rows if f"reply:{row['id']}" not in proposed])


# ---- work about an opening -------------------------------------------------------------------------------------------------

def plan_job_setup(database, opening_id, shadow):
    """Finish the newest generated draft, once. A draft written or edited by a person is theirs."""
    from .openings import queue_opening_run
    if not agent_model_id("job_setup"):
        return 0
    with database.connect(write=True) as connection:
        opening = connection.execute("SELECT * FROM openings WHERE id = ? AND state IN ('draft', 'active')", (opening_id,)).fetchone()
        row = connection.execute("SELECT * FROM criteria_versions WHERE opening_id = ? ORDER BY revision DESC LIMIT 1", (opening_id,)).fetchone()
        if opening is None or row is None or row["approved_at"] or not row["intake"] or row["generation_state"] not in {"generated", "failed"}:
            return 0
        if any(json.loads(event["updated_value"] or "{}").get("id") == row["id"] for event in connection.execute(
                "SELECT updated_value FROM audit_events WHERE opening_id = ? AND action = 'criteria.edited'", (opening_id,))):
            return 0
        return int(queue_opening_run(connection, opening_id, "job_setup", f"job-setup:{row['id']}",
                                     {"criteria_id": row["id"], "edit_version": row["edit_version"]}))


def plan_assessment_design(database, opening_id, shadow):
    from .assessment_design import needs_content
    from .openings import queue_opening_run
    if not agent_model_id("assessment_design"):
        return 0
    with database.connect(write=True) as connection:
        opening = _opening(connection, opening_id)
        if opening is None or opening["active_criteria_id"] is None:
            return 0
        # While a hiring plan waits for a decision its rounds may change, so their content waits too.
        if connection.execute("SELECT 1 FROM agent_proposals WHERE opening_id = ? AND action = 'job.plan' AND status = 'pending' AND shadow = 0",
                              (opening_id,)).fetchone():
            return 0
        return sum(queue_opening_run(connection, opening_id, "assessment_design", f"design:{round_['id']}:{opening['active_criteria_id']}",
                                     {"round_id": round_["id"], "criteria_id": opening["active_criteria_id"]})
                   for round_ in active_rounds(connection, opening) if needs_content(connection, opening, round_))


def plan_clarifications(database, opening_id, shadow):
    """After a shortlist decision, propose up to three approved guide prompts for criteria screening left unknown.

    Rules only, no model. Nothing is proposed when the selection is empty, so a candidate with no unknowns is untouched."""
    from ..clarifications import select, unknowns
    from ..profile_schema import profile_from_record
    drafts, failures = [], []
    with database.connect() as connection:
        opening = _opening(connection, opening_id)
        if opening is None or opening["active_criteria_id"] is None or not opening["active_plan_id"]:
            return 0
        criteria = connection.execute("SELECT content FROM criteria_versions WHERE id = ?", (opening["active_criteria_id"],)).fetchone()
        profile = profile_from_record(criteria["content"])[0] if criteria else None
        if profile is None or not profile.evidence_guide:
            return 0
        round_ = next((row for row in active_rounds(connection, opening) if row["kind"] == "async_voice"), None)
        version = latest_voice_version(connection, opening, round_["id"], published=True) if round_ else None
        if version is None:
            return 0
        core_count = len(json.loads(version["questions"]))
        for application in _applications(connection, opening_id):
            decision = shortlist_decision(connection, opening, application)
            result = latest_result(connection, application["id"]) if decision else None
            if result is None or result["id"] != decision["screening_result_id"] or session_for_round(connection, application["id"], round_):
                continue
            try:
                content = json.loads(result["result"])
                selection = select(unknowns(content, profile), profile, result["id"], core_count)
            except Exception as error:
                # Keep the other candidates going, and leave a record the journey screen can show (clarification_state reads it).
                logger.exception("The clarification agent could not prepare follow-up questions")
                failures.append((application["id"], f"clarify-failed:{application['id']}:{decision['id']}:{result['id']}", type(error).__name__))
                continue
            if not selection.questions:
                continue
            excerpts = {item["id"]: item for item in content.get("evidence", [])}
            cited = {item["criterion_id"]: item.get("evidence_ids", []) for item in content.get("findings", [])}
            evidence = [{"label": question.label, "kind": question.criterion_id.rsplit("-", 1)[0],
                         "outcome": "insufficient_evidence", "rationale": "Screening found no usable evidence for this criterion.",
                         "excerpts": [{"text": excerpts[ref]["excerpt"], "location": excerpts[ref]["location"]}
                                      for ref in cited.get(question.criterion_id, []) if ref in excerpts]}
                        for question in selection.questions]
            drafts.append({
                "action": "voice.clarifications", "approver_role": "recruiter", "application_id": application["id"],
                "dedupe_key": f"clarify:{application['id']}:{decision['id']}:{result['id']}",
                "summary": f"{len(selection.questions)} follow-up question{'s' if len(selection.questions) != 1 else ''} for {application['name']}",
                "payload": {"decision_id": decision["id"], "result_id": result["id"], "not_asked": selection.not_asked,
                            "questions": [question.__dict__ for question in selection.questions]},
                "evidence": evidence})
    for application_id, key, reason in failures:
        record_failed_clarification(database, opening_id, application_id, key, reason, shadow)
    return write_proposals(database, opening_id, "clarification", shadow, drafts)


def record_failed_clarification(database, opening_id, application_id, dedupe_key, reason, shadow):
    """Store a failed `voice.clarifications` proposal, once, so the recruiter sees why no follow-ups were prepared.

    It is not pending, so it blocks nothing and is not in the inbox. The reason is the error type only, never its text."""
    with database.connect(write=True) as connection:
        if connection.execute("SELECT 1 FROM agent_proposals WHERE dedupe_key = ?", (dedupe_key,)).fetchone():
            return
        connection.execute(
            """INSERT INTO agent_proposals (id, opening_id, application_id, agent, action, approver_role, dedupe_key, summary,
                   payload, evidence, flags, shadow, status, last_error, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (identifier(), opening_id, application_id, "clarification", "voice.clarifications", "recruiter", dedupe_key,
             "Follow-up questions could not be prepared", encode({}), encode([]), encode([]), int(shadow), "failed",
             f"The follow-up questions could not be prepared ({reason}). The round uses the core questions only.", timestamp()))


def _lazy(module, name):
    """These planners import this module's helpers, so they load on first use."""
    def planner(database, opening_id, shadow):
        from importlib import import_module
        return getattr(import_module("." + module, __package__), name)(database, opening_id, shadow)
    return planner


plan_answer_review = _lazy("answer_review", "plan_answer_review")
plan_scheduling = _lazy("interviews", "plan_scheduling")
plan_briefs = _lazy("briefs", "plan_briefs")
PLANNERS = {"job_setup": plan_job_setup, "assessment_design": plan_assessment_design, "resume_check": plan_resume_check, "screening": plan_screening, "communication": plan_communication, "answer_review": plan_answer_review, "scheduling": plan_scheduling,
            "decision_brief": plan_briefs, "clarification": plan_clarifications}


# ---- the loop --------------------------------------------------------------------------------------------------------------

def run_pass(database, opening_id, switches):
    """One look at one opening. Returns how much was started or prepared."""
    done = 0
    sweep(database, opening_id)
    for agent, planner in PLANNERS.items():
        if switches[agent] == "off":
            continue
        try:
            done += planner(database, opening_id, switches[agent] == "shadow")
        except Exception:
            # One agent's fault must not stop the others or the loop. Names and text stay out of the log.
            logger.exception("The %s agent could not look at an opening", agent)
    return done


class Orchestrator:
    """A worker loop like the others: `run_once()` looks at openings that changed since the last look."""

    def __init__(self, database, *, clock=time.time, environ=os.environ):
        self.database = database
        self.clock = clock
        self.environ = environ
        self._seen = {}

    def run_once(self) -> bool:
        switches = agent_switches(self.environ)
        with self.database.connect() as connection:
            if agents_paused(connection):
                return False
            latest = {row["opening_id"]: row["latest"] for row in connection.execute(
                """SELECT a.opening_id, MAX(a.id) AS latest FROM audit_events a JOIN openings o ON o.id = a.opening_id
                   WHERE o.state IN ('draft', 'active') GROUP BY a.opening_id""")}
        now = self.clock()
        for opening_id, event in latest.items():
            seen_event, seen_at = self._seen.get(opening_id, (None, 0))
            if event == seen_event and now - seen_at < FULL_PASS_SECONDS:
                continue
            run_pass(self.database, opening_id, switches)
            self._seen[opening_id] = (event, now)
        return False                        # the caller waits before looking again; there is never a queue to drain
