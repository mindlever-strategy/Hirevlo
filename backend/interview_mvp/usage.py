"""Which candidates count towards an opening's offer, and whether one more may be invited.

A candidate counts once per opening, when they first submit a voice round, written test or take-home, or book an
interview. Resume screening and eligibility questions are free. Reaching a limit stops new invitations only: a person
who already holds a link can always finish.

The AI reads every uploaded resume, so a company on a free trial may upload TRIAL_RESUMES of them in all, and have each one
screened SCREENINGS_PER_RESUME times.
"""

import time

from .database import WorkflowError, audit, identifier, one, timestamp
from .offers import OFFERS, SCREENINGS_PER_RESUME, TRIAL_RESUMES


def set_offer(connection, opening_id, key, base_cents=None, extra_cents=None):
    """Copy an offer onto an opening. Free candidates and any hold stay as they are."""
    offer = OFFERS[key]
    values = (key, offer.base_cents if base_cents is None else base_cents, offer.included,
              offer.extra_cents if extra_cents is None else extra_cents, offer.hard_limit)
    connection.execute(
        """INSERT INTO opening_offers (opening_id, offer, base_cents, included, extra_cents, hard_limit) VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(opening_id) DO UPDATE SET offer = excluded.offer, base_cents = excluded.base_cents,
           included = excluded.included, extra_cents = excluded.extra_cents, hard_limit = excluded.hard_limit""",
        (opening_id, *values))


def start_offer(connection, opening_id, customer):
    """A company's first opening is its trial. Later ones wait for the owner to choose. Internal openings have no offer."""
    if customer["internal"]:
        return
    others = connection.execute("SELECT 1 FROM openings WHERE customer_id = ? AND id <> ?", (customer["id"], opening_id)).fetchone()
    if others is None:
        set_offer(connection, opening_id, "trial")


def on_hold(connection, opening_id):
    return connection.execute("SELECT 1 FROM opening_offers WHERE opening_id = ? AND hold IS NOT NULL", (opening_id,)).fetchone() is not None


def record(connection, opening_id, application_id):
    connection.execute("INSERT INTO assessed_candidates VALUES (?, ?, ?) ON CONFLICT DO NOTHING",
                       (opening_id, application_id, timestamp()))


def counted(connection, opening_id):
    return {row[0] for row in connection.execute("SELECT application_id FROM assessed_candidates WHERE opening_id = ?", (opening_id,))}


def invited(connection, opening_id):
    """Candidates holding an unexpired link to a round that would count. An expired, unused link gives its place back."""
    now = time.time()
    return {row[0] for row in connection.execute(
        """SELECT application_id FROM assessment_sessions WHERE opening_id = ? AND submitted_at IS NULL AND expires_at > ?
           UNION SELECT s.application_id FROM round_sessions s JOIN hiring_rounds r ON r.id = s.round_id
               JOIN applications a ON a.id = s.application_id
               WHERE a.opening_id = ? AND r.kind <> 'knockout' AND s.submitted_at IS NULL AND s.expires_at > ?
           UNION SELECT b.application_id FROM interview_bookings b JOIN applications a ON a.id = b.application_id
               WHERE a.opening_id = ? AND b.expires_at > ?""", (opening_id, now) * 3)}


def _terms(connection, opening):
    """The opening's offer row, or None when nothing limits it (internal openings the owner gave no offer)."""
    terms = connection.execute("SELECT * FROM opening_offers WHERE opening_id = ?", (opening["id"],)).fetchone()
    if terms is not None and terms["offer"] is not None:
        return terms, False
    internal = one(connection, "SELECT internal FROM customers WHERE id = ?", (opening["customer_id"],))["internal"]
    return None, not internal


def check_can_invite(connection, opening, application):
    """Refuse a new invitation that the opening's offer does not cover. The caller holds the opening's row lock."""
    terms, needs_offer = _terms(connection, opening)
    if needs_offer:
        raise WorkflowError(409, "This opening has no offer yet. Choose one on its Overview tab before inviting candidates.")
    if terms is None or terms["hard_limit"] is None:
        return
    limit = terms["hard_limit"] + terms["free_candidates"]
    places = counted(connection, opening["id"]) | invited(connection, opening["id"])
    if application["id"] not in places and len(places) >= limit:
        raise WorkflowError(409, f"This opening has used or offered all {limit} of its candidate places. Candidates already "
                                 "invited can finish. Ask for an upgrade on the opening's Overview tab to add more.")


def on_trial(connection, customer_id):
    """The trial ends when any of the company's openings gets a paid offer. The internal company never has one."""
    return not one(connection, "SELECT internal FROM customers WHERE id = ?", (customer_id,))["internal"] and connection.execute(
        """SELECT 1 FROM opening_offers f JOIN openings o ON o.id = f.opening_id
           WHERE o.customer_id = ? AND f.offer IS NOT NULL AND f.offer <> 'trial' LIMIT 1""", (customer_id,)).fetchone() is None


def trial_resumes(connection, customer_id):
    """How many resumes a company has uploaded on its free trial, or None once it isn't on one.

    Uploads are counted from the change history, which outlives candidate
    erasure and includes replaced files, because each of those was read too.
    """
    if not on_trial(connection, customer_id):
        return None
    return {"limit": TRIAL_RESUMES, "used": connection.execute(
        """SELECT COUNT(*) FROM audit_events e JOIN openings o ON o.id = e.opening_id
           WHERE o.customer_id = ? AND e.action = 'document.attached'""", (customer_id,)).fetchone()[0]}


def resumes_left(connection, opening):
    """Resumes this opening's company may still upload; None is no limit. Refuses when none are left.
    The caller holds the company's row lock, so uploads to two openings at once can't both take the last place."""
    trial = trial_resumes(connection, opening["customer_id"])
    if trial is None:
        return None
    if trial["used"] >= trial["limit"]:
        raise WorkflowError(409, f"Your free trial covers {trial['limit']} resumes, and all of them are used. "
                                 "Ask for an upgrade on the opening's Overview tab to add more.")
    return trial["limit"] - trial["used"]


def check_can_screen(connection, opening, application_id):
    """Refuse to screen the same resume again and again on a free trial. A new file brings its own screenings, and counts
    towards TRIAL_RESUMES. Running a failed screening again is not a new one. The caller holds the application's row lock."""
    if not on_trial(connection, opening["customer_id"]):
        return
    done = {row["action"]: row["times"] for row in connection.execute(
        """SELECT action, COUNT(*) AS times FROM audit_events WHERE application_id = ?
           AND action IN ('screening.queued', 'document.attached') GROUP BY action""", (application_id,))}
    if done.get("screening.queued", 0) >= SCREENINGS_PER_RESUME * max(1, done.get("document.attached", 0)):
        raise WorkflowError(409, f"Your free trial screens each resume up to {SCREENINGS_PER_RESUME} times, and this one has used them. "
                                 "Ask for an upgrade on the opening's Overview tab to screen it again.")


def for_customer(connection, opening):
    """What the hiring team sees on the opening. Never the price agreed with the owner; a request shows list prices."""
    terms, needs_offer = _terms(connection, opening)
    if terms is None and not needs_offer:
        return None
    used = counted(connection, opening["id"])
    asked = latest_request(connection, opening["id"])
    return {"offer": terms["offer"] if terms else None, "upgrades": upgrades(terms),
            "request": {"id": asked["id"], "offer": asked["offer"], "status": asked["status"], "answer": asked["answer"]}
                       if asked and (asked["status"] == "open" or asked["status"] == "declined" and asked["offer"] in upgrades(terms)) else None,
            "resumes": trial_resumes(connection, opening["customer_id"]),
            "used": len(used), "invited": len(invited(connection, opening["id"]) - used), "needs_offer": needs_offer,
            "included": terms["included"] + terms["free_candidates"] if terms else 0,
            "limit": terms["hard_limit"] + terms["free_candidates"] if terms and terms["hard_limit"] is not None else None}


# ---- Upgrades the hiring team asks for ----

def upgrades(terms):
    """Offers with more included candidates than the opening has now."""
    included = terms["included"] if terms else 0
    return [key for key, offer in OFFERS.items() if offer.base_cents and offer.included > included]


def latest_request(connection, opening_id):
    return connection.execute("SELECT * FROM offer_requests WHERE opening_id = ? ORDER BY created_at DESC, status = 'open' DESC LIMIT 1",
                              (opening_id,)).fetchone()


def request_upgrade(connection, opening, staff_id, key):
    """Record what the team wants, at today's list price. Nothing changes until the owner approves it."""
    terms, needs_offer = _terms(connection, opening)
    if (terms is None and not needs_offer) or key not in upgrades(terms):
        raise WorkflowError(409, "Choose an offer that includes more candidates than this opening has now.")
    if connection.execute("SELECT 1 FROM offer_requests WHERE opening_id = ? AND status = 'open'", (opening["id"],)).fetchone():
        raise WorkflowError(409, "An upgrade was already asked for. Cancel that request to choose another.")
    offer = OFFERS[key]
    connection.execute("""INSERT INTO offer_requests (id, opening_id, staff_id, offer, base_cents, extra_cents, created_at)
                          VALUES (?, ?, ?, ?, ?, ?, ?)""",
                       (identifier(), opening["id"], staff_id, key, offer.base_cents, offer.extra_cents, timestamp()))
    audit(connection, opening["id"], staff_id, "opening.upgrade_requested", "Asked for on the opening's Overview tab", None, {"offer": offer.name})
    return offer


def close_request(connection, request, status, actor, answer=None):
    connection.execute("UPDATE offer_requests SET status = ?, answer = ?, closed_at = ? WHERE id = ?",
                       (status, answer, timestamp(), request["id"]))
    if status in {"declined", "cancelled"}:
        audit(connection, request["opening_id"], actor, "opening.upgrade_" + status, answer or "Cancelled by the team",
              {"offer": OFFERS[request["offer"]].name}, None)
