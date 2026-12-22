"""The approval inbox: agents write proposals, a person decides, and only then does an existing guarded function run.

    propose()  an agent's suggestion, stored once per dedupe key. It changes nothing else.
    approve()  runs the action's guarded function with the approving person as the actor, so its role, version and
               stage checks and its audit entry apply exactly as when they do the step by hand.
    sweep()    retires proposals whose basis changed (a new resume, criteria or ranking), so none can be applied late.

The guarded functions open their own transactions, so a proposal goes pending -> applying -> approved in three steps.
If the process stops in between, `sweep` asks the action whether its effect is already there; the guarded function's own
version check stops a second one.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import json
from typing import Any, Callable

from ..database import WorkflowError, audit, encode, identifier, one, timestamp
from ..workflow import opening_for

INTERRUPTED_AFTER = timedelta(minutes=2)
DEFAULT_REASON = "Approved in the approval inbox after reviewing the agent's proposal"
JSON_COLUMNS = ("payload", "evidence", "flags", "final_payload", "outcome")

# Flags that keep a proposal out of a bulk approval: somebody has to open it.
FLAGS = {
    "manual_review": "The screening could not recommend an outcome. Choose one yourself.",
    "injection": "The candidate's text contains wording addressed to an AI reviewer. Check the original.",
    "incomplete_evidence": "Some mandatory or weighted criteria have no clear evidence.",
    "disagreement": "A second AI check reached a different recommendation.",
    "needs_attention": "The agent was not sure about part of this.",
    "needs_person": "The agent did not draft an answer: this needs your own words, or the approved facts do not cover it.",
    "duplicate_open": "A possible duplicate is still open. Decide that one first.",
    "listen_first": "The recording was hard to transcribe, or more than one voice was heard. Listen before you score it.",
    "file_unread": "The candidate sent a file or a link. The agent does not open those: read it and give the score yourself.",
    "expired_link": "An earlier link expired before the candidate used it.",
}


@dataclass(frozen=True)
class Action:
    """One thing an agent can propose. `current` and `applied` read; `apply` calls the guarded function."""
    name: str
    role: str
    label: str
    current: Callable[..., bool]                       # (connection, opening, application, proposal)
    applied: Callable[..., bool]                       # (connection, opening, application, proposal)
    apply: Callable[..., Any]                          # (services, actor, proposal, payload, reason)
    edit: Callable[..., dict] | None = None            # (payload, changes) -> payload, or None when it cannot be edited
    live_flags: Callable[..., list] = field(default=lambda connection, proposal: [])
    rejects: Callable[..., bool] = field(default=lambda payload: False)       # approving turns a candidate down
    needs_choice: Callable[..., bool] = field(default=lambda payload: False)  # no recommendation: a person must choose
    bulk: bool = True
    decides: bool = True                               # False: something to read. The decision itself is made elsewhere.
    listed: bool = True                                # False: shown where it is used instead of in the inbox


ACTIONS: dict[str, Action] = {}


def register(action):
    ACTIONS[action.name] = action
    return action


def _registry():
    from . import actions  # noqa: F401  (registers the actions; it imports this module)
    return ACTIONS


def parsed(row):
    record = dict(row)
    for name in JSON_COLUMNS:
        if name in record:
            record[name] = json.loads(record[name]) if record[name] else None
    return record


# ---- writing (agents) ------------------------------------------------------------------------------------------------------

def propose(connection, *, opening_id, agent, action, dedupe_key, summary, payload, application_id=None, evidence=(), flags=(),
            shadow=False, approver_role=None):
    """Store a proposal and return its id, or None if this exact proposal was already made. A proposal that went stale
    and is right again (an opening was paused and resumed, say) is offered again; a decided one never is."""
    role = approver_role or _registry()[action].role          # a round names who decides it
    unknown = set(flags) - set(FLAGS)
    if unknown:
        raise ValueError(f"Unknown proposal flags: {sorted(unknown)}")
    proposal_id = identifier()
    row = connection.execute(
        """INSERT INTO agent_proposals (id, opening_id, application_id, agent, action, approver_role, dedupe_key, summary,
               payload, evidence, flags, shadow, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(dedupe_key) DO UPDATE SET status = 'pending', summary = excluded.summary, payload = excluded.payload,
               evidence = excluded.evidence, flags = excluded.flags, shadow = excluded.shadow, created_at = excluded.created_at,
               decided_by = NULL, decided_at = NULL, outcome = NULL, last_error = NULL
               WHERE agent_proposals.status = 'stale' AND agent_proposals.outcome IS NULL RETURNING id""",
        (proposal_id, opening_id, application_id, agent, action, role, dedupe_key, summary[:500], encode(payload),
         encode(list(evidence)), encode(sorted(set(flags))), int(shadow), timestamp()),
    ).fetchone()
    if row is None:
        return None
    if not shadow:
        audit(connection, opening_id, f"system:agent:{agent}", "agent.proposed", "Prepared for approval; nothing has changed yet", None,
              {"proposal_id": row["id"], "action": action}, application_id=application_id)
    return row["id"]


def _context(connection, row):
    # Plain reads: a check never needs the row locks that opening_for and application_for take in a write block.
    opening = one(connection, "SELECT * FROM openings WHERE id = ?", (row["opening_id"],))
    application = (one(connection, "SELECT * FROM applications WHERE id = ?", (row["application_id"],))
                   if row["application_id"] else None)
    return opening, application


def sweep(database, opening_id):
    """Retire proposals that are out of date, and settle any that were interrupted while being applied."""
    cutoff = (datetime.now(timezone.utc) - INTERRUPTED_AFTER).isoformat()
    settled = []
    with database.connect() as connection:
        rows = connection.execute("SELECT * FROM agent_proposals WHERE opening_id = ? AND status IN ('pending', 'applying')",
                                  (opening_id,)).fetchall()
        for row in rows:
            if row["status"] == "applying" and row["decided_at"] > cutoff:
                continue
            settled.append((row["id"], row["status"], *_standing(connection, row)))
    for proposal_id, before, applied, current in settled:
        if before == "pending":
            if applied:
                # A person did this step themselves while the proposal waited.
                _settle(database, proposal_id, before, "stale", {"done_by_person": True})
            elif not current:
                _settle(database, proposal_id, before, "stale")
        elif applied:
            _settle(database, proposal_id, before, "approved")
        elif current:
            _settle(database, proposal_id, before, "pending", error="Applying this was interrupted before anything changed. Approve it again.")
        else:
            _settle(database, proposal_id, before, "failed", error="Applying this was interrupted. Check the record before continuing.")


def _standing(connection, row):
    action = _registry().get(row["action"])
    if action is None:
        return False, False
    proposal = parsed(row)
    opening, application = _context(connection, row)
    return (action.applied(connection, opening, application, proposal), action.current(connection, opening, application, proposal))


def _settle(database, proposal_id, before, status, outcome=None, error=None):
    with database.connect(write=True) as connection:
        connection.execute(
            """UPDATE agent_proposals SET status = ?, outcome = COALESCE(?, outcome), last_error = ?
               WHERE id = ? AND status = ?""", (status, encode(outcome) if outcome else None, error, proposal_id, before))


# ---- deciding (people) -----------------------------------------------------------------------------------------------------

class Approvals:
    def __init__(self, database, services):
        self.database = database
        self.services = services

    def inbox(self, actor, opening_id=None):
        """What waits for a decision on the actor's openings, oldest first."""
        with self.database.connect() as connection:
            if opening_id is not None:
                opening_for(connection, opening_id, actor)
            rows = connection.execute(
                f"""SELECT p.*, o.title AS opening_title, a.name AS candidate_name FROM agent_proposals p
                    JOIN openings o ON o.id = p.opening_id LEFT JOIN applications a ON a.id = p.application_id
                    WHERE p.status = 'pending' AND p.shadow = 0 AND EXISTS (
                        SELECT 1 FROM opening_staff s WHERE s.opening_id = p.opening_id AND s.staff_id = ?)
                    {"" if opening_id is None else "AND p.opening_id = ?"} ORDER BY p.created_at, p.id""",
                (actor,) if opening_id is None else (actor, opening_id)).fetchall()
            roles = {}
            for row in connection.execute("SELECT opening_id, role FROM opening_staff WHERE staff_id = ?", (actor,)):
                roles.setdefault(row["opening_id"], set()).add(row["role"])
            items = []
            for row in rows:
                proposal = parsed(row)
                if not _registry()[row["action"]].listed:
                    continue
                standing = _standing(connection, row)
                if standing[0] or not standing[1]:
                    continue                    # out of date; the next sweep retires it
                items.append(self._public(connection, proposal, roles.get(row["opening_id"], set())))
            return items

    @staticmethod
    def _public(connection, proposal, roles):
        action = _registry()[proposal["action"]]
        flags = sorted(set(proposal["flags"]) | set(action.live_flags(connection, proposal)))
        choice = action.needs_choice(proposal["payload"])
        return {key: proposal[key] for key in ("id", "opening_id", "opening_title", "application_id", "candidate_name", "agent",
                                               "action", "approver_role", "summary", "payload", "evidence", "created_at", "last_error")} | {
            "label": action.label, "flags": [{"id": name, "text": FLAGS[name]} for name in flags],
            "can_decide": roles == {proposal["approver_role"]}, "editable": action.edit is not None, "decides": action.decides,
            "needs_choice": choice, "rejects": action.rejects(proposal["payload"]),
            "bulk": action.bulk and action.decides and not flags and not choice,
        }

    def _claim(self, actor, proposal_id, changes, reason, bulk, evidence_reviewed):
        """Check everything that can be checked before the guarded function runs, then mark the proposal as applying."""
        with self.database.connect(write=True) as connection:
            row = connection.execute(
                f"""SELECT p.* FROM agent_proposals p WHERE p.id = ? AND p.shadow = 0 AND EXISTS (
                        SELECT 1 FROM opening_staff s WHERE s.opening_id = p.opening_id AND s.staff_id = ?){connection.row_lock}""",
                (proposal_id, actor)).fetchone()
            if row is None:
                raise WorkflowError(404, "Record not found")
            self._require_role(connection, row, actor)
            if row["status"] != "pending":
                raise WorkflowError(409, "This proposal is being applied." if row["status"] == "applying" else
                                    "This proposal was already handled or is out of date. Refresh the inbox.")
            proposal = parsed(row)
            action = _registry()[row["action"]]
            if not action.decides:
                raise WorkflowError(409, "This is a briefing. Record the decision on the candidate's page.")
            applied, current = _standing(connection, row)
            if applied or not current:
                connection.execute("UPDATE agent_proposals SET status = 'stale', outcome = ? WHERE id = ?",
                                   (encode({"done_by_person": True}) if applied else None, proposal_id))
                return None, None, None
            payload = proposal["payload"]
            if changes:
                if action.edit is None:
                    raise WorkflowError(422, "This proposal can be approved or rejected, not edited.")
                payload = action.edit(payload, changes)
            edited = payload != proposal["payload"]
            if action.needs_choice(payload):
                raise WorkflowError(422, "Choose an outcome. The agent has no recommendation for this one.")
            if edited and not (reason or "").strip():
                raise WorkflowError(422, "Give a reason when you change what the agent prepared.")
            if bulk:
                if not action.bulk or set(proposal["flags"]) | set(action.live_flags(connection, proposal)):
                    raise WorkflowError(409, "Open this one and decide it on its own.")
                if action.rejects(payload) and not evidence_reviewed:
                    raise WorkflowError(409, "Confirm you reviewed the evidence before turning candidates down together.")
            connection.execute(
                """UPDATE agent_proposals SET status = 'applying', decided_by = ?, decided_at = ?, reason = ?, final_payload = ?,
                       last_error = NULL WHERE id = ?""",
                (actor, timestamp(), (reason or "").strip() or None, encode(payload), proposal_id))
            return proposal, payload, edited

    @staticmethod
    def _require_role(connection, row, actor):
        try:
            opening_for(connection, row["opening_id"], actor, row["approver_role"])     # also refuses an account with both roles
        except WorkflowError as error:
            if error.status != 404:
                raise
            raise WorkflowError(403, f"Only this opening's {row['approver_role'].replace('_', ' ')} can decide this.") from error

    def approve(self, actor, proposal_id, *, changes=None, reason=None, bulk=False, evidence_reviewed=False, base_url=None):
        proposal, payload, edited = self._claim(actor, proposal_id, changes, reason, bulk, evidence_reviewed)
        if proposal is None:
            raise WorkflowError(409, "This proposal is out of date: the record changed since it was prepared. Refresh the inbox.")
        action = _registry()[proposal["action"]]
        try:
            result = action.apply(self.services, actor, proposal | {"base_url": base_url}, payload, (reason or "").strip() or DEFAULT_REASON)
        except WorkflowError as error:
            self._not_applied(proposal_id, str(error))
            raise
        except Exception:
            self._not_applied(proposal_id, "Something went wrong while applying this. Check the record, then try again.")
            raise
        with self.database.connect(write=True) as connection:
            connection.execute("UPDATE agent_proposals SET status = 'approved', outcome = ? WHERE id = ?",
                               (encode({"edited": edited} | (result if isinstance(result, dict) else {})), proposal_id))
            audit(connection, proposal["opening_id"], actor, "agent.proposal_approved", (reason or "").strip() or DEFAULT_REASON, None,
                  {"proposal_id": proposal_id, "action": proposal["action"], "agent": proposal["agent"], "edited": edited},
                  application_id=proposal["application_id"])
        return {"id": proposal_id, "status": "approved", "edited": edited}

    def _not_applied(self, proposal_id, message):
        with self.database.connect() as connection:
            row = one(connection, "SELECT * FROM agent_proposals WHERE id = ?", (proposal_id,))
            applied, current = _standing(connection, row)
        _settle(self.database, proposal_id, "applying", "approved" if applied else "pending" if current else "failed", error=message)

    def reject(self, actor, proposal_id, reason):
        """Turn the agent's suggestion down. The step stays open for a person to do by hand."""
        with self.database.connect(write=True) as connection:
            row = connection.execute(
                f"""SELECT p.* FROM agent_proposals p WHERE p.id = ? AND p.shadow = 0 AND EXISTS (
                        SELECT 1 FROM opening_staff s WHERE s.opening_id = p.opening_id AND s.staff_id = ?){connection.row_lock}""",
                (proposal_id, actor)).fetchone()
            if row is None:
                raise WorkflowError(404, "Record not found")
            self._require_role(connection, row, actor)
            if row["status"] != "pending":
                raise WorkflowError(409, "This proposal was already handled or is out of date. Refresh the inbox.")
            connection.execute("UPDATE agent_proposals SET status = 'rejected', decided_by = ?, decided_at = ?, reason = ? WHERE id = ?",
                               (actor, timestamp(), reason, proposal_id))
            audit(connection, row["opening_id"], actor, "agent.proposal_rejected", reason, None,
                  {"proposal_id": proposal_id, "action": row["action"], "agent": row["agent"]}, application_id=row["application_id"])
        return {"id": proposal_id, "status": "rejected"}

    def approve_many(self, actor, proposal_ids, *, reason=None, evidence_reviewed=False, base_url=None):
        """Approve several, each on its own: one that is refused does not stop the others."""
        results = []
        for proposal_id in dict.fromkeys(proposal_ids):
            try:
                results.append(self.approve(actor, proposal_id, reason=reason, bulk=True, evidence_reviewed=evidence_reviewed, base_url=base_url))
            except WorkflowError as error:
                results.append({"id": proposal_id, "status": "refused", "detail": str(error)})
        return results


def erase_proposals(connection, application_ids):
    """Remove an erased candidate's proposals, and any group proposal (a shortlist, say) that names them."""
    for application_id in application_ids:
        connection.execute("DELETE FROM agent_proposals WHERE application_id = ? OR payload LIKE ? OR evidence LIKE ?",
                           (application_id, f"%{application_id}%", f"%{application_id}%"))


def interview_brief(connection, round_id, application_id):
    """The current interview brief for an assigned interviewer, or None."""
    for row in connection.execute("""SELECT payload FROM agent_proposals WHERE application_id = ? AND action = 'interview.brief' AND status = 'pending' AND shadow = 0
                                     ORDER BY created_at DESC, id""", (application_id,)):
        payload = json.loads(row["payload"])
        if payload["round_id"] == round_id:
            return payload["brief"]
    return None
