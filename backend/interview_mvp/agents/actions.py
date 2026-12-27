"""What each proposal does when a person approves it. Every `apply` calls the function the manual screen calls."""

import json

from ..candidate_email import active_subject
from ..database import WorkflowError
from ..email_records import decision_for, decision_is_current
from ..assessment import AssessmentQuestion, AssessmentSettings
from ..identity import template_approved
from ..profile_schema import JobProfile
from ..rounds import published_content
from ..resume_intake import current_profile
from ..resume_profile import ResumeValues
from ..injection import INJECTION_REASON
from ..invitations import KINDS, LINK, SESSION_TABLES, invitation_is_current
from ..plans import _later_round_activity, active_rounds, is_current, latest_voice_version, progress
from ..screening import is_reviewable, latest_result
from .proposals import Action, register


# ---- screening decisions ---------------------------------------------------------------------------------------------------

DISPOSITIONS = {"shortlist", "reject", "clarification"}


def _screening_current(connection, opening, application, proposal):
    result = latest_result(connection, application["id"])
    return (result is not None and result["id"] == proposal["payload"]["result_id"]
            and application["version"] == proposal["payload"]["version"] and is_reviewable(connection, opening, application, result))


def _screening_applied(connection, opening, application, proposal):
    return connection.execute("SELECT 1 FROM decisions WHERE application_id = ? AND screening_result_id = ?",
                              (application["id"], proposal["payload"]["result_id"])).fetchone() is not None


def _screening_edit(payload, changes):
    if set(changes) != {"disposition"} or changes["disposition"] not in DISPOSITIONS:
        raise WorkflowError(422, "Choose shortlist, reject or ask for clarification.")
    return payload | {"disposition": changes["disposition"]}


def _screening_apply(services, actor, proposal, payload, reason):
    chosen = payload["disposition"]
    action, disposition = (("clarify", None) if chosen == "clarification" else
                           ("approve", None) if chosen == payload["recommendation"] else ("override", chosen))
    services.screening.decide(actor, proposal["opening_id"], proposal["application_id"], payload["result_id"], payload["version"],
                              action, disposition, reason)


def screening_flags(result):
    """Reasons somebody has to open this one, from the stored result."""
    content = json.loads(result["result"])
    kinds = {item["id"]: item["kind"] for item in content["criteria"]}
    flags = []
    if result["recommendation"] == "manual_review":
        flags.append("manual_review")
    if INJECTION_REASON in content["reasons"]:
        flags.append("injection")
    if any(item["outcome"] == "insufficient_evidence" and kinds[item["criterion_id"]] != "preferred" for item in content["findings"]):
        flags.append("incomplete_evidence")
    return flags


def _screening_live_flags(connection, proposal):
    """The screening agent often finishes after the recommendation, so its view is looked up when somebody reads this."""
    other = connection.execute(
        """SELECT 1 FROM agent_results a JOIN screening_results r ON r.application_id = a.application_id
               AND r.criteria_id = a.criteria_id AND r.profile_revision = a.profile_revision
           WHERE r.id = ? AND a.binding = 0 AND a.status = 'completed' AND a.recommendation <> r.recommendation""",
        (proposal["payload"]["result_id"],)).fetchone()
    return ["disagreement"] if other else []


register(Action("screening.decide", "recruiter", "Screening decision", _screening_current, _screening_applied, _screening_apply,
                edit=_screening_edit, live_flags=_screening_live_flags, rejects=lambda payload: payload["disposition"] == "reject",
                needs_choice=lambda payload: payload["disposition"] is None))


# ---- candidate email -------------------------------------------------------------------------------------------------------

def _email_edit(payload, changes):
    if not changes or set(changes) - {"subject", "body"}:
        raise WorkflowError(422, "Only the subject and the message can be changed here.")
    subject, body = active_subject(str(changes.get("subject", payload["subject"]))), str(changes.get("body", payload["body"])).strip()
    if not 1 <= len(subject) <= 200 or not 1 <= len(body) <= 20_000:
        raise WorkflowError(422, "Enter a subject of up to 200 characters and a message.")
    if LINK in payload["body"] and body.count(LINK) != 1:
        raise WorkflowError(422, f"Keep {LINK} in the message once. The candidate's link goes there when this is approved.")
    return payload | {"subject": subject, "body": body}


def _send(services, actor, proposal, message_id, payload, reason):
    """Put the approved text on the draft if it differs, then approve exactly that version."""
    opening_id, application_id = proposal["opening_id"], proposal["application_id"]
    details = services.email.details(actor, opening_id, application_id)
    version = next(item for item in details["messages"] if item["id"] == message_id)["current"]
    if payload is not None and (version["subject"], version["body"]) != (payload["subject"], payload["body"]):
        details = services.email.edit(actor, opening_id, application_id, message_id, version["id"], version["recipient"],
                                      payload["subject"], payload["body"], reason)
        version = next(item for item in details["messages"] if item["id"] == message_id)["current"]
    services.email.approve(actor, opening_id, application_id, message_id, version["id"], reason)
    return {"message_id": message_id}


def outcome_message(connection, decision_id):
    return connection.execute("""SELECT * FROM email_messages WHERE decision_id = ? AND reply_id IS NULL AND invite_kind IS NULL
                                 AND notice_key IS NULL""", (decision_id,)).fetchone()


def sent(connection, message_id):
    return connection.execute("SELECT 1 FROM email_sends s JOIN email_versions v ON v.id = s.version_id WHERE v.message_id = ?",
                              (message_id,)).fetchone() is not None


def _outcome_current(connection, opening, application, proposal):
    decision = decision_for(connection, application["id"])
    return (decision_is_current(decision, opening, application) and decision["id"] == proposal["payload"]["decision_id"]
            and outcome_message(connection, decision["id"]) is None)


def _outcome_applied(connection, opening, application, proposal):
    message = outcome_message(connection, proposal["payload"]["decision_id"])
    return message is not None and sent(connection, message["id"])


def _outcome_apply(services, actor, proposal, payload, reason):
    drafted = services.email.draft(actor, proposal["opening_id"], proposal["application_id"], reason)
    message = next(item for item in drafted["messages"] if item["decision_id"] == payload["decision_id"] and not item["reply_id"]
                   and not item["invite_kind"] and not item["notice_key"])
    return _send(services, actor, proposal, message["id"], payload, reason)


def _message_state(connection, opening, application, proposal):
    from ..candidate_email import CandidateEmail
    details = CandidateEmail(None)._details(connection, application["id"], opening)
    return next((item for item in details["messages"] if item["id"] == proposal["payload"]["message_id"]), None)


def _message_current(connection, opening, application, proposal):
    message = _message_state(connection, opening, application, proposal)
    return bool(message and message["decision_current"] and not message["locked"]
                and message["current"]["id"] == proposal["payload"]["version_id"])


def _message_applied(connection, opening, application, proposal):
    return connection.execute("SELECT 1 FROM email_sends WHERE version_id = ?", (proposal["payload"]["version_id"],)).fetchone() is not None


def session_for_round(connection, application_id, round_):
    kind = KINDS[round_["kind"]]
    if kind == "voice":
        return connection.execute("""SELECT s.* FROM assessment_sessions s JOIN assessment_versions v ON v.id = s.assessment_id
                                     WHERE s.application_id = ? AND v.round_id = ? ORDER BY s.created_at DESC LIMIT 1""",
                                  (application_id, round_["id"])).fetchone()
    return connection.execute(f"SELECT * FROM {SESSION_TABLES[kind]} WHERE application_id = ? AND round_id = ?",
                              (application_id, round_["id"])).fetchone()


def round_messages(connection, application_id, round_id):
    return connection.execute("""SELECT * FROM email_messages WHERE application_id = ? AND invite_round_id = ?
                                 AND template <> 'booking_cancelled' ORDER BY created_at""", (application_id, round_id)).fetchall()


def _invite_current(connection, opening, application, proposal):
    round_id = proposal["payload"]["round_id"]
    if not is_current(progress(connection, opening, application), round_id):
        return False
    messages = round_messages(connection, application["id"], round_id)
    return len(messages) == proposal["payload"]["earlier"] and not any(
        invitation_is_current(connection, opening, application, message) for message in messages)


def _invite_applied(connection, opening, application, proposal):
    messages = round_messages(connection, application["id"], proposal["payload"]["round_id"])
    return any(sent(connection, message["id"]) for message in messages[proposal["payload"]["earlier"]:])


def _invite_apply(services, actor, proposal, payload, reason):
    drafted = services.invitations.draft(actor, proposal["opening_id"], proposal["application_id"], payload["round_id"],
                                         proposal["base_url"], reason, content=(payload["subject"], payload["body"]))
    return _send(services, actor, proposal, drafted["message_id"], None, reason)


def reminder_message(connection, session_id):
    return connection.execute("SELECT * FROM email_messages WHERE notice_ref = ? AND notice_kind IN ('assessment_reminder', 'round_reminder')",
                              (session_id,)).fetchone()


def _reminder_current(connection, opening, application, proposal):
    import time
    payload = proposal["payload"]
    round_ = next((row for row in active_rounds(connection, opening) if row["id"] == payload["round_id"]), None)
    session = round_ and session_for_round(connection, application["id"], round_)
    return bool(session and session["id"] == payload["session_id"] and not session["submitted_at"] and session["expires_at"] > time.time()
                and reminder_message(connection, session["id"]) is None
                and is_current(progress(connection, opening, application), round_["id"]))


def _reminder_applied(connection, opening, application, proposal):
    message = reminder_message(connection, proposal["payload"]["session_id"])
    return message is not None and sent(connection, message["id"])


def _reminder_apply(services, actor, proposal, payload, reason):
    drafted = services.reminder(services.database, actor, proposal["opening_id"], proposal["application_id"], payload["kind"],
                                payload["session_id"], reason)
    return _send(services, actor, proposal, drafted["message_id"], payload, reason)


def _reply(connection, reply_id):
    return connection.execute("SELECT * FROM email_replies WHERE id = ?", (reply_id,)).fetchone()


def _reply_message(connection, reply_id):
    return connection.execute("SELECT * FROM email_messages WHERE reply_id = ?", (reply_id,)).fetchone()


def _reply_current(connection, opening, application, proposal):
    reply = _reply(connection, proposal["payload"]["reply_id"])
    return (reply is not None and not reply["handled_at"] and _reply_message(connection, reply["id"]) is None
            and decision_is_current(decision_for(connection, application["id"]), opening, application))


def _reply_applied(connection, opening, application, proposal):
    message = _reply_message(connection, proposal["payload"]["reply_id"])
    return message is not None and sent(connection, message["id"])


def _reply_apply(services, actor, proposal, payload, reason):
    opening_id, application_id = proposal["opening_id"], proposal["application_id"]
    drafted = services.email.draft(actor, opening_id, application_id, reason, reply_id=payload["reply_id"])
    message = next(item for item in drafted["messages"] if item["reply_id"] == payload["reply_id"])
    result = _send(services, actor, proposal, message["id"], payload, reason)
    services.email.handle_reply(actor, opening_id, application_id, payload["reply_id"], "Answered from the approval inbox")
    return result


# ---- resumes ---------------------------------------------------------------------------------------------------------------

def _version(services, application_id):
    # The proposal is tied to the resume revision or the duplicate flag, both checked again by the guarded function. The
    # application's version also moves for unrelated reasons (another flag was resolved), so it is read at approval.
    with services.database.connect() as connection:
        return connection.execute("SELECT version FROM applications WHERE id = ?", (application_id,)).fetchone()["version"]


def _open_duplicate(connection, application_id):
    return connection.execute("SELECT 1 FROM resume_duplicates WHERE application_id = ? AND resolution IS NULL",
                              (application_id,)).fetchone() is not None


def _verify_current(connection, opening, application, proposal):
    latest = current_profile(connection, application["id"])
    return (application["stage"] == "parse_review" and not application["linked_application_id"]
            and latest is not None and latest["revision"] == proposal["payload"]["revision"])


def _verify_applied(connection, opening, application, proposal):
    latest = current_profile(connection, application["id"])
    return latest is not None and latest["revision"] > proposal["payload"]["revision"] and latest["verified_at"] is not None


def _verify_apply(services, actor, proposal, payload, reason):
    with services.database.connect() as connection:
        if _open_duplicate(connection, proposal["application_id"]):
            raise WorkflowError(409, "Decide the possible duplicate first, then verify this resume.")
    result = services.intake.update_profile(
        actor, proposal["opening_id"], proposal["application_id"], _version(services, proposal["application_id"]), payload["revision"],
        ResumeValues.model_validate(payload["values"]), reason, verify=True, acknowledge_unknowns=True)
    return {"verification_held": result["verification_held"]}


def _flag(connection, flag_id):
    return connection.execute("SELECT * FROM resume_duplicates WHERE id = ?", (flag_id,)).fetchone()


def _duplicate_current(connection, opening, application, proposal):
    flag = _flag(connection, proposal["payload"]["flag_id"])
    return flag is not None and flag["resolution"] is None


def _duplicate_edit(payload, changes):
    if set(changes) != {"resolution"} or changes["resolution"] not in {"link", "keep_separate", "dismiss"}:
        raise WorkflowError(422, "Choose whether to link the applications, keep them separate or dismiss the match.")
    return payload | {"resolution": changes["resolution"]}


# ---- job setup and round content -------------------------------------------------------------------------------------------

def _as_draft(payload, changes):
    if changes != {"as_draft": True}:
        raise WorkflowError(422, "Approve this as it is, or keep it as a draft and edit it there.")
    return payload | {"as_draft": True}


def _criteria(connection, opening, criteria_id):
    return connection.execute("SELECT * FROM criteria_versions WHERE id = ? AND opening_id = ?", (criteria_id, opening["id"])).fetchone()


def _criteria_current(connection, opening, application, proposal):
    row = _criteria(connection, opening, proposal["payload"]["criteria_id"])
    return (opening["state"] in {"draft", "active"} and row is not None and row["approved_at"] is None
            and row["edit_version"] == proposal["payload"]["edit_version"])


def _criteria_apply(services, actor, proposal, payload, reason):
    opening_id, criteria_id = proposal["opening_id"], payload["criteria_id"]
    row = services.job_intake.edit(actor, opening_id, criteria_id, JobProfile.model_validate(payload["profile"]), payload["edit_version"], reason)
    if payload.get("as_draft"):
        return {"as_draft": True}
    with services.database.connect() as connection:
        version = connection.execute("SELECT version FROM openings WHERE id = ?", (opening_id,)).fetchone()["version"]
    services.job_intake.approve(actor, opening_id, criteria_id, version, row["edit_version"], reason)
    return None


def _newest_plan(connection, opening):
    return connection.execute("SELECT * FROM hiring_plans WHERE opening_id = ? ORDER BY revision DESC LIMIT 1", (opening["id"],)).fetchone()


def _plan_current(connection, opening, application, proposal):
    # A newer draft means a person is already working on the plan.
    return (opening["state"] in {"draft", "active"} and opening["active_plan_id"] == proposal["payload"]["plan_id"]
            and _newest_plan(connection, opening)["id"] == opening["active_plan_id"] and not _later_round_activity(connection, opening["id"]))


def _plan_applied(connection, opening, application, proposal):
    active = connection.execute("SELECT template_key FROM hiring_plans WHERE id = ?", (opening["active_plan_id"],)).fetchone()
    return opening["active_plan_id"] != proposal["payload"]["plan_id"] and active["template_key"] == proposal["payload"]["template"]


def _plan_edit(payload, changes):
    if set(changes) != {"template"} or changes["template"] not in payload["templates"]:
        raise WorkflowError(422, "Choose one of the listed plans.")
    return payload | {"template": changes["template"]}


def _plan_apply(services, actor, proposal, payload, reason):
    drafted = services.plans.draft(actor, proposal["opening_id"], payload["template"], None, reason)
    services.plans.approve(actor, proposal["opening_id"], drafted["draft"]["id"], reason)


def _content_round(connection, opening, proposal):
    return next((item for item in active_rounds(connection, opening) if item["id"] == proposal["payload"]["round_id"]), None)


def _content_current(connection, opening, application, proposal):
    from .assessment_design import needs_content
    round_ = _content_round(connection, opening, proposal)
    return (opening["state"] == "active" and round_ is not None and opening["active_criteria_id"] == proposal["payload"]["criteria_id"]
            and needs_content(connection, opening, round_))


def _content_applied(connection, opening, application, proposal):
    round_ = _content_round(connection, opening, proposal)
    if round_ is None:
        return False
    if round_["kind"] == "async_voice":
        return latest_voice_version(connection, opening, round_["id"], published=True) is not None
    return published_content(connection, round_["id"]) is not None


def _content_apply(services, actor, proposal, payload, reason):
    opening_id, round_id, content = proposal["opening_id"], payload["round_id"], payload["content"]
    if payload["kind"] == "async_voice":
        version = services.assessments.save_draft(actor, opening_id, [AssessmentQuestion.model_validate(item) for item in content["questions"]], None,
                                                  reason, AssessmentSettings.model_validate(payload["settings"]), round_id)
        if not payload.get("as_draft"):
            services.assessments.publish(actor, opening_id, version["id"], reason)
    else:
        state = services.round_work.save_draft(actor, opening_id, round_id, content, None, reason)
        if not payload.get("as_draft"):
            services.round_work.publish(actor, opening_id, round_id, state["latest"]["id"], reason)
    return {"as_draft": bool(payload.get("as_draft"))}


# ---- clarification questions -----------------------------------------------------------------------------------------------

def _clarifications_current(connection, opening, application, proposal):
    from ..plans import shortlist_decision
    payload = proposal["payload"]
    decision = shortlist_decision(connection, opening, application)
    result = latest_result(connection, application["id"])
    return (decision is not None and decision["id"] == payload["decision_id"] and result is not None and result["id"] == payload["result_id"]
            and decision["screening_result_id"] == result["id"]
            and connection.execute("SELECT 1 FROM assessment_sessions WHERE application_id = ?", (application["id"],)).fetchone() is None)


def _clarifications_edit(payload, changes):
    """Recruiters may only take questions out. The approved wording is never changed."""
    remove = changes.get("remove") if set(changes) == {"remove"} else None
    if not isinstance(remove, list) or not all(isinstance(item, str) for item in remove):
        raise WorkflowError(422, "You can only remove questions. The wording cannot be changed.")
    known = {item["criterion_id"] for item in payload["questions"]}
    if set(remove) - known:
        raise WorkflowError(422, "One of the questions to remove is not in this set.")
    kept = [item for item in payload["questions"] if item["criterion_id"] not in remove]
    if not kept:
        raise WorkflowError(422, "Keep at least one question, or discard this proposal instead.")
    return payload | {"questions": kept}


register(Action("voice.clarifications", "recruiter", "Follow-up questions", _clarifications_current,
                lambda connection, opening, application, proposal: proposal.get("status") == "approved",
                # The approved final_payload on the proposal is the record. The session copies it when it is created.
                lambda services, actor, proposal, payload, reason: None, edit=_clarifications_edit))
register(Action("job.criteria", "hiring_manager", "Role criteria", _criteria_current,
                lambda connection, opening, application, proposal: (row := _criteria(connection, opening, proposal["payload"]["criteria_id"]))
                is not None and row["approved_at"] is not None, _criteria_apply, edit=_as_draft, bulk=False))
register(Action("job.plan", "hiring_manager", "Hiring plan", _plan_current, _plan_applied, _plan_apply, edit=_plan_edit, bulk=False))
register(Action("round.content", "hiring_manager", "Round content", _content_current, _content_applied, _content_apply, edit=_as_draft, bulk=False))
# ---- evaluation and round outcomes -----------------------------------------------------------------------------------------

def _score(value, most=100):
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = -1
    if isinstance(value, bool) or not 0 <= number <= most or str(value).strip() != str(number):
        raise WorkflowError(422, f"Give a whole number from 0 to {most}.")
    return number


def _answer_reviewed(connection, payload):
    keys = (payload["session_id"], payload["question_index"])
    written = connection.execute("SELECT reviewed_at FROM assessment_text_answers WHERE session_id = ? AND question_index = ?", keys).fetchone()
    if written is not None:
        return written["reviewed_at"] is not None
    return connection.execute("SELECT 1 FROM assessment_answer_reviews WHERE session_id = ? AND question_index = ?", keys).fetchone() is not None


def _answer_edit(payload, changes):
    if set(changes) != {"score"}:
        raise WorkflowError(422, "Give a score from 0 to 100.")
    return payload | {"score": _score(changes["score"])}


def _marked(connection, payload):
    return connection.execute("SELECT 1 FROM round_reviews WHERE session_id = ?", (payload["session_id"],)).fetchone() is not None


def _marks_edit(payload, changes):
    if set(changes) != {"marks"} or not isinstance(changes["marks"], dict) or set(changes["marks"]) != set(payload["marks"]):
        raise WorkflowError(422, "Give points for every item.")
    return payload | {"marks": {key: _score(value, payload["maximum"][key]) for key, value in changes["marks"].items()}}


def _marks_apply(services, actor, proposal, payload, reason):
    marks, score = (None, payload["marks"]["assignment"]) if payload["single_score"] else (payload["marks"], None)
    services.round_work.review(actor, proposal["opening_id"], payload["session_id"], marks, score, reason)


def _shortlist_state(connection, opening, proposal):
    from ..assessment_analysis import _comparison
    payload = proposal["payload"]
    if not any(item["id"] == payload["round_id"] for item in active_rounds(connection, opening)):
        return False, False
    comparison = _comparison(connection, opening, payload["round_id"])
    approved = comparison["approved"]
    if approved and approved["snapshot_current"]:
        return {item["session_id"] for item in approved["members"]} == set(payload["session_ids"]), False
    return False, comparison["snapshot"] == payload["snapshot"] and opening["state"] == "active"


def _round_decided(connection, application, payload):
    return connection.execute("SELECT 1 FROM round_decisions WHERE application_id = ? AND round_id = ?", (application["id"], payload["round_id"])).fetchone() is not None


def _round_current(connection, opening, application, proposal):
    payload = proposal["payload"]
    if payload["session_id"] is None:                   # a live interview: the same feedback is still the latest
        from .answer_review import latest_feedback
        return (" ".join(row["id"] for row in latest_feedback(connection, application["id"], payload["round_id"])) == payload["marked"]
                and not _round_decided(connection, application, payload) and is_current(progress(connection, opening, application), payload["round_id"]))
    review = connection.execute("SELECT reviewed_at FROM round_reviews WHERE session_id = ?", (payload["session_id"],)).fetchone()
    return ((review is None or review["reviewed_at"] == payload["marked"]) and not _round_decided(connection, application, payload)
            and is_current(progress(connection, opening, application), payload["round_id"]))


def _choice(name, allowed, message):
    def edit(payload, changes):
        if set(changes) != {name} or changes[name] not in allowed:
            raise WorkflowError(422, message)
        return payload | {name: changes[name]}
    return edit


def _outcome_edit(payload, changes):
    """The outcome, and for an interview the final ratings if the person changes the average."""
    scorecard, known = changes.get("scorecard"), payload.get("scorecard") or {}
    if changes.get("outcome") not in {"advance", "reject"} or set(changes) - {"outcome", "scorecard"}:
        raise WorkflowError(422, "Choose whether the candidate moves on.")
    if scorecard is None:
        return payload | {"outcome": changes["outcome"]}
    if not isinstance(scorecard, dict) or set(scorecard) != set(known) or any(str(value) not in "12345" or len(str(value)) != 1 for value in scorecard.values()):
        raise WorkflowError(422, "Rate every scorecard area from 1 to 5.")
    return payload | {"outcome": changes["outcome"], "scorecard": {area: int(value) for area, value in scorecard.items()}}


register(Action("answer.score", "hiring_manager", "Answers to score",
                lambda connection, opening, application, proposal: opening["state"] == "active" and not _answer_reviewed(connection, proposal["payload"]),
                lambda connection, opening, application, proposal: _answer_reviewed(connection, proposal["payload"]),
                lambda services, actor, proposal, payload, reason: services.analysis.review(
                    actor, proposal["opening_id"], payload["session_id"], payload["question_index"], payload["score"], reason) and None,
                edit=_answer_edit, needs_choice=lambda payload: payload["score"] is None))
register(Action("work.marks", "hiring_manager", "Work to mark",
                lambda connection, opening, application, proposal: opening["state"] == "active" and not _marked(connection, proposal["payload"]),
                lambda connection, opening, application, proposal: _marked(connection, proposal["payload"]), _marks_apply, edit=_marks_edit,
                needs_choice=lambda payload: any(value is None for value in payload["marks"].values())))
register(Action("voice.shortlist", "hiring_manager", "Shortlist",
                lambda connection, opening, application, proposal: _shortlist_state(connection, opening, proposal)[1],
                lambda connection, opening, application, proposal: _shortlist_state(connection, opening, proposal)[0],
                lambda services, actor, proposal, payload, reason: services.analysis.approve(
                    actor, proposal["opening_id"], payload["snapshot"], payload["session_ids"], reason, payload["round_id"]) and None, bulk=False))
register(Action("round.decide", "hiring_manager", "Round outcome", _round_current,
                lambda connection, opening, application, proposal: _round_decided(connection, application, proposal["payload"]),
                lambda services, actor, proposal, payload, reason: services.plans.decide(
                    actor, proposal["opening_id"], proposal["application_id"], payload["round_id"], payload["outcome"], reason, payload.get("scorecard")) and None,
                edit=_outcome_edit,
                rejects=lambda payload: payload["outcome"] == "reject", needs_choice=lambda payload: payload["outcome"] is None))


# ---- interviews ------------------------------------------------------------------------------------------------------------

def _booking(connection, payload):
    return connection.execute("SELECT * FROM interview_bookings WHERE id = ?", (payload["booking_id"],)).fetchone()


def _same_booking(connection, payload):
    booking = _booking(connection, payload)
    return booking is not None and booking["revision"] == payload["revision"] and booking["slot_id"] is not None


def _offered(connection, payload):
    from datetime import datetime, timezone
    from .interviews import future_slots
    return future_slots(connection, payload["round_id"], datetime.now(timezone.utc))


def _slots_current(connection, opening, application, proposal):
    from datetime import datetime, timezone
    from ..scheduling import parse_start
    payload = proposal["payload"]
    # Times that were added since, by hand or by an approval that stopped half way, are fine if they are among these.
    return (opening["state"] == "active" and any(item["id"] == payload["round_id"] for item in active_rounds(connection, opening))
            and all(parse_start(start) > datetime.now(timezone.utc) for start in payload["starts"])
            and all(slot["id"] in payload["known"] or slot["starts_at"] in payload["starts"] for slot in _offered(connection, payload)))


def _slots_applied(connection, opening, application, proposal):
    return set(proposal["payload"]["starts"]) <= {slot["starts_at"] for slot in _offered(connection, proposal["payload"])}


def _slots_apply(services, actor, proposal, payload, reason):
    with services.database.connect() as connection:
        present = {slot["starts_at"] for slot in _offered(connection, payload)}
    for start in payload["starts"]:
        if start not in present:
            services.scheduling.add_slot(actor, proposal["opening_id"], payload["round_id"], start, payload["minutes"], payload["location"], reason)


def _slots_edit(payload, changes):
    location = changes.get("location")
    if set(changes) != {"location"} or not isinstance(location, str) or not 0 < len(location.strip()) <= 500:
        raise WorkflowError(422, "Say where the interview takes place: a meeting link or an address.")
    return payload | {"location": location.strip()}


def _attendance_apply(services, actor, proposal, payload, reason):
    if payload["attended"] == "no":
        services.scheduling.no_show(actor, proposal["opening_id"], proposal["application_id"], payload["round_id"], reason)


def _attendance_current(connection, opening, application, proposal):
    payload = proposal["payload"]
    return opening["state"] == "active" and _same_booking(connection, payload) and connection.execute(
        "SELECT 1 FROM interview_feedback WHERE application_id = ? AND round_id = ?", (application["id"], payload["round_id"])).fetchone() is None


register(Action("schedule.slots", "recruiter", "Interview times", _slots_current, _slots_applied, _slots_apply, edit=_slots_edit,
                needs_choice=lambda payload: not payload["location"], bulk=False))
register(Action("schedule.chase", "recruiter", "Interview to chase",
                lambda connection, opening, application, proposal: _same_booking(connection, proposal["payload"])
                and _booking(connection, proposal["payload"])["hold_until"] is not None,
                lambda connection, opening, application, proposal: False, lambda services, actor, proposal, payload, reason: {"acknowledged": True}, bulk=False))
register(Action("schedule.attendance", "recruiter", "Interview attendance", _attendance_current, lambda connection, opening, application, proposal: False,
                _attendance_apply, edit=_choice("attended", {"yes", "no"}, "Say whether the candidate attended."),
                needs_choice=lambda payload: payload["attended"] is None, bulk=False))


# ---- briefs ----------------------------------------------------------------------------------------------------------------

def _final_brief_current(connection, opening, application, proposal):
    from ..final_review import latest_decision, review_evidence
    return latest_decision(connection, application["id"]) is None and \
        review_evidence(connection, opening, application)["snapshot"] == proposal["payload"]["snapshot"]


def _interview_brief_current(connection, opening, application, proposal):
    booking = _booking(connection, proposal["payload"])
    return booking is not None and booking["slot_id"] == proposal["payload"]["slot_id"] and is_current(
        progress(connection, opening, application), proposal["payload"]["round_id"])


register(Action("final.brief", "hiring_manager", "Final decisions", _final_brief_current, lambda connection, opening, application, proposal: False,
                lambda *_: None, bulk=False, decides=False))
register(Action("interview.brief", "hiring_manager", "Interview brief", _interview_brief_current, lambda connection, opening, application, proposal: False,
                lambda *_: None, bulk=False, decides=False, listed=False))
register(Action("resume.verify", "recruiter", "Resume to verify", _verify_current, _verify_applied, _verify_apply,
                live_flags=lambda connection, proposal: ["duplicate_open"] if _open_duplicate(connection, proposal["application_id"]) else []))
register(Action("resume.duplicate", "recruiter", "Possible duplicate", _duplicate_current,
                lambda connection, opening, application, proposal: (flag := _flag(connection, proposal["payload"]["flag_id"])) is not None
                and flag["resolution"] is not None,
                lambda services, actor, proposal, payload, reason: services.intake.resolve_duplicate(
                    actor, proposal["opening_id"], proposal["application_id"], payload["flag_id"],
                    _version(services, proposal["application_id"]), payload["resolution"], reason) and None,
                edit=_duplicate_edit, needs_choice=lambda payload: payload["resolution"] is None, bulk=False))
register(Action("email.reply", "recruiter", "Candidate reply", _reply_current, _reply_applied, _reply_apply, edit=_email_edit,
                needs_choice=lambda payload: not payload["body"]))
register(Action("email.outcome", "recruiter", "Outcome email", _outcome_current, _outcome_applied, _outcome_apply, edit=_email_edit))
register(Action("email.send", "recruiter", "Email draft", _message_current, _message_applied,
                lambda services, actor, proposal, payload, reason: _send(services, actor, proposal, payload["message_id"], payload, reason),
                edit=_email_edit))
register(Action("email.invite", "recruiter", "Invitation", _invite_current, _invite_applied, _invite_apply, edit=_email_edit))
register(Action("email.reminder", "recruiter", "Reminder", _reminder_current, _reminder_applied, _reminder_apply, edit=_email_edit))
register(Action("email.code_template", "recruiter", "Verification-code email",
                lambda connection, opening, application, proposal: template_approved(connection, opening["id"]) is None,
                lambda connection, opening, application, proposal: template_approved(connection, opening["id"]) is not None,
                lambda services, actor, proposal, payload, reason: services.identity.approve_code_email(actor, proposal["opening_id"], reason) and None,
                bulk=False))
