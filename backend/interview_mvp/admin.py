"""The product owner's side: which companies use the product, how much, and what each may use.

The owner sees counts, charges and staff accounts, never a candidate's name, answers or resume. Every change needs a
reason and is written to the append-only customer_events in the same transaction. Changes to an opening are also added
to that opening's own history, without prices, so the hiring team can see why their work stopped or started.
"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
import secrets
import time

from . import usage
from .assessment import InvalidAssessmentLink
from .database import INTEGRITY_ERRORS, WorkflowError, audit, encode, identifier, one, timestamp
from .email_provider import mailbox
from .mfa import matching_step, new_secret, provisioning_uri
from .offers import OFFERS
from .security import ACCESS_PAUSED, DUMMY_PASSWORD, StaffAuth, password_digest, token_digest
from .workflow import Workflow, lock_company, opening_for

WEEKS = 8
SETUP_HOURS = 72
ENDED = {"terminated", "closed"}
REQUEST_CLOSED = "This request was already answered or cancelled. Reload the page to see where it stands."
EMAIL_TAKEN = "That email address already has an account."


def money(cents):
    return "${:,.2f}".format(cents / 100).removesuffix(".00")


def charge_cents(terms, used):
    if terms is None or terms["offer"] is None:
        return 0
    return terms["base_cents"] + max(0, used - terms["included"] - terms["free_candidates"]) * terms["extra_cents"]


def week_starts(now=None):
    """The Mondays (UTC) that start the last eight weeks, this week included."""
    today = (now or datetime.now(timezone.utc)).date()
    monday = today - timedelta(days=today.weekday())
    return [(monday - timedelta(weeks=back)).isoformat() for back in range(WEEKS - 1, -1, -1)]


class Admin:
    def __init__(self, database):
        self.database = database
        self.workflow = Workflow(database)

    # ---- Reading ----

    def customers(self):
        weeks = week_starts()
        with self.database.connect() as connection:
            openings, people = self._openings(connection, weeks), self._people(connection)
            return {"weeks": weeks, "customers": [
                {"id": row["id"], "name": row["name"], "internal": bool(row["internal"]), "created_at": row["created_at"],
                 "signed_up": row["signup_domain"] is not None, "suspended": row["suspended_at"] is not None,
                 "trial_resumes": usage.trial_resumes(connection, row["id"]) if openings[row["id"]] else None, "openings": openings[row["id"]], "people": people[row["id"]]}
                for row in connection.execute("SELECT * FROM customers ORDER BY name, id").fetchall()]}

    @staticmethod
    def _openings(connection, weeks):
        by_week = defaultdict(lambda: [0] * WEEKS)
        for row in connection.execute("SELECT opening_id, first_at FROM assessed_candidates"):
            place = sum(row["first_at"][:10] >= start for start in weeks) - 1
            if place >= 0:
                by_week[row["opening_id"]][place] += 1
        terms = {row["opening_id"]: row for row in connection.execute("SELECT * FROM opening_offers")}
        cost = {row["opening_id"]: row["usd"] for row in connection.execute(
            "SELECT opening_id, SUM(estimated_usd) AS usd FROM model_calls GROUP BY opening_id")}
        asked = {row["opening_id"]: {"id": row["id"], "offer": row["offer"], "base": row["base_cents"] / 100, "extra": row["extra_cents"] / 100,
                                     "by": row["name"] or row["username"], "asked_at": row["created_at"]}
                 for row in connection.execute("""SELECT r.*, s.name, s.username FROM offer_requests r JOIN staff s ON s.id = r.staff_id
                                                  WHERE r.status = 'open'""")}
        team = defaultdict(list)
        for row in connection.execute("""SELECT t.opening_id, t.role, s.id, s.username, s.name FROM opening_staff t
                                         JOIN staff s ON s.id = t.staff_id ORDER BY t.role DESC, s.username"""):
            team[row["opening_id"]].append({"id": row["id"], "name": row["name"] or row["username"], "role": row["role"]})
        result = defaultdict(list)
        for row in connection.execute("SELECT id, title, state, customer_id FROM openings ORDER BY title, id").fetchall():
            offer, used = terms.get(row["id"]), usage.counted(connection, row["id"])
            chosen = offer is not None and offer["offer"] is not None
            result[row["customer_id"]].append({
                "id": row["id"], "title": row["title"], "state": row["state"], "ended": row["state"] in ENDED,
                "hold": offer["hold"] if offer else None, "free": offer["free_candidates"] if offer else 0,
                "offer": {"key": offer["offer"], "base": offer["base_cents"] / 100, "included": offer["included"],
                          "extra": offer["extra_cents"] / 100, "max": offer["hard_limit"]} if chosen else None,
                "used": len(used), "invited": len(usage.invited(connection, row["id"]) - used), "weeks": by_week[row["id"]],
                "charge": charge_cents(offer, len(used)) / 100, "ai_cost": cost.get(row["id"]),
                "request": asked.get(row["id"]), "team": team[row["id"]]})
        return result

    @staticmethod
    def _people(connection):
        roles, result = defaultdict(set), defaultdict(list)
        for row in connection.execute("SELECT staff_id, role FROM opening_staff"):
            roles[row["staff_id"]].add(row["role"])
        links = {row["staff_id"]: row["expires_at"] for row in connection.execute("SELECT staff_id, expires_at FROM staff_setup_links")}
        for row in connection.execute("""SELECT id, username, name, email, customer_id, disabled_at, last_sign_in_at,
                                                totp_secret IS NOT NULL AS two_step FROM staff WHERE customer_id IS NOT NULL
                                         ORDER BY COALESCE(name, username), id"""):
            expires = links.get(row["id"])
            result[row["customer_id"]].append({
                "id": row["id"], "name": row["name"] or row["username"], "username": row["username"], "email": row["email"],
                "roles": sorted(roles[row["id"]], reverse=True), "last_sign_in_at": row["last_sign_in_at"],
                "two_step": bool(row["two_step"]), "enabled": row["disabled_at"] is None,
                "setup": None if expires is None else "waiting" if expires > time.time() else "expired"})
        return result

    def log(self, customer_id=None, before=None):
        """The newest 100 changes, or the 100 just before change ``before``."""
        where, values = ["1 = 1"], []
        for clause, value in (("e.customer_id = ?", customer_id), ("e.id < ?", before)):
            if value is not None:
                where.append(clause)
                values.append(value)
        with self.database.connect() as connection:
            return [dict(row) for row in connection.execute(
                f"""SELECT e.id, e.customer_id, c.name AS customer, e.summary, e.justification, e.occurred_at, s.username AS changed_by
                    FROM customer_events e JOIN customers c ON c.id = e.customer_id JOIN staff s ON s.id = e.actor
                    WHERE {' AND '.join(where)} ORDER BY e.id DESC LIMIT 100""", values)]

    # ---- Changing ----

    @staticmethod
    def _event(connection, actor, customer_id, action, summary, reason, previous=None, updated=None, opening_id=None):
        connection.execute(
            """INSERT INTO customer_events (customer_id, opening_id, actor, action, summary, justification, previous_value,
               updated_value, occurred_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (customer_id, opening_id, actor, action, summary, reason, encode(previous), encode(updated), timestamp()))
        return {"summary": summary}

    @staticmethod
    def _customer(connection, customer_id):
        return one(connection, f"SELECT * FROM customers WHERE id = ?{connection.row_lock}", (customer_id,))

    @staticmethod
    def _opening(connection, opening_id):
        # Company first, then opening: the same order as suspend(), so the two cannot deadlock on PostgreSQL.
        customer = one(connection, f"""SELECT * FROM customers WHERE id = (SELECT customer_id FROM openings WHERE id = ?)
                                       {connection.row_lock}""", (opening_id,))
        opening = one(connection, f"SELECT * FROM openings WHERE id = ?{connection.row_lock}", (opening_id,))
        if opening["state"] in ENDED:
            raise WorkflowError(409, "This opening has ended, so its offer and access can't be changed.")
        connection.execute("INSERT INTO opening_offers (opening_id) VALUES (?) ON CONFLICT DO NOTHING", (opening_id,))
        return customer, opening, one(connection, "SELECT * FROM opening_offers WHERE opening_id = ?", (opening_id,))

    @staticmethod
    def _person(connection, staff_id):
        # An owner account has no company, so it can never be changed from here.
        return one(connection, f"SELECT * FROM staff WHERE id = ? AND customer_id IS NOT NULL{connection.row_lock}", (staff_id,))

    def _add_person(self, connection, customer_id, name, email):
        address = mailbox(email)
        if not address:
            raise WorkflowError(422, "Enter a valid email address.")
        staff_id = identifier()
        # They sign in with their email. No password matches this digest until they finish the setup link.
        connection.execute("INSERT INTO staff (id, username, password_digest, customer_id, name, email) VALUES (?, ?, ?, ?, ?, ?)",
                           (staff_id, address, DUMMY_PASSWORD, customer_id, name, address))
        return self._setup_link(connection, staff_id) | {"email": address, "name": name}

    @staticmethod
    def _setup_link(connection, staff_id):
        token, expires = secrets.token_urlsafe(32), time.time() + SETUP_HOURS * 3600
        connection.execute("DELETE FROM staff_setup_links WHERE staff_id = ?", (staff_id,))
        connection.execute("INSERT INTO staff_setup_links VALUES (?, ?, ?, ?)", (token_digest(token), staff_id, new_secret(), expires))
        return {"path": "/setup/" + token, "expires_at": expires}

    def add_customer(self, actor, company, name, email, reason):
        try:
            with self.database.connect(write=True) as connection:
                customer_id = identifier()
                connection.execute("INSERT INTO customers (id, name, created_at) VALUES (?, ?, ?)", (customer_id, company, timestamp()))
                link = self._add_person(connection, customer_id, name, email)
                event = self._event(connection, actor, customer_id, "customer.added", f"Company added with {name}", reason)
                return event | {"customer_id": customer_id, "link": link}
        except INTEGRITY_ERRORS as error:
            raise WorkflowError(409, EMAIL_TAKEN) from error

    def add_person(self, actor, customer_id, name, email, reason):
        try:
            with self.database.connect(write=True) as connection:
                self._customer(connection, customer_id)
                link = self._add_person(connection, customer_id, name, email)
                return self._event(connection, actor, customer_id, "person.added", f"{name} added", reason) | {"link": link}
        except INTEGRITY_ERRORS as error:
            raise WorkflowError(409, EMAIL_TAKEN) from error

    def new_setup_link(self, actor, staff_id, reason):
        with self.database.connect(write=True) as connection:
            person = self._person(connection, staff_id)
            if person["disabled_at"]:
                raise WorkflowError(409, "Turn this person's sign-in on before making a setup link.")
            name = person["name"] or person["username"]
            link = self._setup_link(connection, staff_id) | {"email": person["email"], "name": name}
            event = self._event(connection, actor, person["customer_id"], "person.setup_link", f"New setup link made for {name}", reason)
            return event | {"link": link}

    def set_sign_in(self, actor, staff_id, enabled, reason):
        with self.database.connect(write=True) as connection:
            person = self._person(connection, staff_id)
            if (person["disabled_at"] is None) == enabled:
                raise WorkflowError(409, f"Sign-in is already {'on' if enabled else 'off'} for this person.")
            connection.execute("UPDATE staff SET disabled_at = ? WHERE id = ?", (None if enabled else timestamp(), staff_id))
            if not enabled:
                connection.execute("DELETE FROM staff_sessions WHERE staff_id = ?", (staff_id,))
                connection.execute("DELETE FROM staff_setup_links WHERE staff_id = ?", (staff_id,))
            return self._event(connection, actor, person["customer_id"], "person.sign_in",
                               f"Sign-in turned {'on' if enabled else 'off'} for {person['name'] or person['username']}", reason,
                               {"enabled": not enabled}, {"enabled": enabled, "staff_id": staff_id})

    def rename(self, actor, customer_id, name, reason):
        with self.database.connect(write=True) as connection:
            before = self._customer(connection, customer_id)["name"]
            connection.execute("UPDATE customers SET name = ? WHERE id = ?", (name, customer_id))
            return self._event(connection, actor, customer_id, "customer.renamed", f"Renamed from {before} to {name}", reason,
                               {"name": before}, {"name": name})

    def suspend(self, actor, customer_id, reason):
        with self.database.connect(write=True) as connection:
            if self._customer(connection, customer_id)["suspended_at"]:
                raise WorkflowError(409, "This company is already suspended.")
            connection.execute("UPDATE customers SET suspended_at = ? WHERE id = ?", (timestamp(), customer_id))
            connection.execute("DELETE FROM staff_sessions WHERE staff_id IN (SELECT id FROM staff WHERE customer_id = ?)", (customer_id,))
            for opening in connection.execute(
                    f"SELECT * FROM openings WHERE customer_id = ? AND state = 'active' ORDER BY id{connection.row_lock}", (customer_id,)).fetchall():
                self._pause(connection, actor, opening, "customer", reason)
            return self._event(connection, actor, customer_id, "customer.suspended", "Access suspended", reason)

    def restore(self, actor, customer_id, reason):
        with self.database.connect(write=True) as connection:
            if not self._customer(connection, customer_id)["suspended_at"]:
                raise WorkflowError(409, "This company is not suspended.")
            connection.execute("UPDATE customers SET suspended_at = NULL WHERE id = ?", (customer_id,))
            # Only what the suspension paused. An opening the team or the owner paused earlier stays paused.
            for opening in connection.execute(
                    f"""SELECT * FROM openings WHERE customer_id = ? AND id IN (SELECT opening_id FROM opening_offers WHERE hold = 'customer')
                        ORDER BY id{connection.row_lock}""", (customer_id,)).fetchall():
                self._resume(connection, actor, opening, reason)
            return self._event(connection, actor, customer_id, "customer.restored", "Access restored", reason)

    @staticmethod
    def _change_state(connection, actor, opening, state, reason):
        connection.execute("UPDATE openings SET state = ?, version = version + 1 WHERE id = ?", (state, opening["id"]))
        audit(connection, opening["id"], actor, "opening.pause" if state == "paused" else "opening.resume", reason,
              {"state": opening["state"], "version": opening["version"]}, {"state": state, "version": opening["version"] + 1})

    def _pause(self, connection, actor, opening, hold, reason):
        connection.execute("""INSERT INTO opening_offers (opening_id, hold) VALUES (?, ?)
                              ON CONFLICT(opening_id) DO UPDATE SET hold = excluded.hold""", (opening["id"], hold))
        self._change_state(connection, actor, opening, "paused", reason)

    def _resume(self, connection, actor, opening, reason):
        connection.execute("UPDATE opening_offers SET hold = NULL WHERE opening_id = ?", (opening["id"],))
        if opening["state"] == "paused":
            self._change_state(connection, actor, opening, "active", reason)

    def pause_opening(self, actor, opening_id, reason):
        with self.database.connect(write=True) as connection:
            customer, opening, _ = self._opening(connection, opening_id)
            if opening["state"] != "active":
                raise WorkflowError(409, "Only an active opening can be paused.")
            self._pause(connection, actor, opening, "opening", reason)
            return self._event(connection, actor, customer["id"], "opening.paused", f"{opening['title']} paused", reason, opening_id=opening_id)

    def resume_opening(self, actor, opening_id, reason):
        with self.database.connect(write=True) as connection:
            customer, opening, terms = self._opening(connection, opening_id)
            if customer["suspended_at"]:
                raise WorkflowError(409, "Restore the company's access first.")
            if not terms["hold"]:
                raise WorkflowError(409, "You haven't paused this opening. If the hiring team paused it, they can resume it.")
            self._resume(connection, actor, opening, reason)
            return self._event(connection, actor, customer["id"], "opening.resumed", f"{opening['title']} resumed", reason, opening_id=opening_id)

    def set_offer(self, actor, opening_id, key, base_cents, extra_cents, reason, request_id=None):
        """Any open upgrade request is answered by this. ``request_id``: the request being approved, which must still be open."""
        offer = OFFERS[key]
        if not (0 <= base_cents <= offer.base_cents and 0 <= extra_cents <= offer.extra_cents):
            raise WorkflowError(422, f"The price can be from $0 up to {money(offer.base_cents)}, and up to {money(offer.extra_cents)} for each extra candidate.")
        with self.database.connect(write=True) as connection:
            customer, opening, terms = self._opening(connection, opening_id)
            used = len(usage.counted(connection, opening_id))
            asked = connection.execute("SELECT * FROM offer_requests WHERE opening_id = ? AND status = 'open'", (opening_id,)).fetchone()
            if request_id is not None and (asked is None or asked["id"] != request_id):
                raise WorkflowError(409, REQUEST_CLOSED)
            if asked and asked["offer"] == key and (base_cents > asked["base_cents"] or extra_cents > asked["extra_cents"]):
                raise WorkflowError(409, "The price can't be higher than the one the team was shown when they asked.")
            if offer.hard_limit is not None and used > offer.hard_limit + terms["free_candidates"]:
                raise WorkflowError(409, f"{used} candidates are already assessed, which is past the limit of this offer.")
            usage.set_offer(connection, opening_id, key, base_cents, extra_cents)
            if asked:
                usage.close_request(connection, asked, "approved" if asked["offer"] == key else "changed", actor)
            fields = ("offer", "base_cents", "included", "extra_cents", "hard_limit")
            updated = one(connection, "SELECT * FROM opening_offers WHERE opening_id = ?", (opening_id,))
            before = OFFERS[terms["offer"]].name if terms["offer"] else "no offer"
            extras = offer.hard_limit is None or offer.hard_limit > offer.included
            price = money(base_cents) + (f" plus {money(extra_cents)} for each extra candidate" if extras else "")
            # The hiring team's history says that the offer changed, not the price or the owner's reason.
            audit(connection, opening_id, actor, "opening.offer_changed", "Your account manager changed this opening's offer", None,
                  {"offer": offer.name, "included": offer.included, "limit": offer.hard_limit})
            return self._event(connection, actor, customer["id"], "opening.offer",
                               f"{opening['title']} changed from {before} to {offer.name} at {price}", reason,
                               {name: terms[name] for name in fields}, {name: updated[name] for name in fields}, opening_id)

    def request_upgrade(self, staff_id, opening_id, key):
        """The hiring team's own request, made by the opening's recruiter."""
        with self.database.connect(write=True) as connection:
            customer, opening = self._asking(connection, staff_id, opening_id)
            offer = usage.request_upgrade(connection, opening, staff_id, key)
            return self._event(connection, staff_id, customer["id"], "opening.upgrade_requested",
                               f"Upgrade of {opening['title']} to {offer.name} at {money(offer.base_cents)} asked for",
                               "Asked for by the hiring team", opening_id=opening_id)

    def cancel_upgrade(self, staff_id, opening_id):
        with self.database.connect(write=True) as connection:
            customer, opening = self._asking(connection, staff_id, opening_id)
            asked = connection.execute("SELECT * FROM offer_requests WHERE opening_id = ? AND status = 'open'", (opening_id,)).fetchone()
            if asked is None:
                raise WorkflowError(409, REQUEST_CLOSED)
            usage.close_request(connection, asked, "cancelled", staff_id)
            return self._event(connection, staff_id, customer["id"], "opening.upgrade_cancelled",
                               f"Upgrade request for {opening['title']} cancelled", "Cancelled by the hiring team", opening_id=opening_id)

    def _asking(self, connection, staff_id, opening_id):
        lock_company(connection, opening_id, staff_id)           # someone else's opening is not found
        opening = opening_for(connection, opening_id, staff_id, "recruiter")
        customer = one(connection, "SELECT * FROM customers WHERE id = ?", (opening["customer_id"],))
        if opening["state"] in ENDED:
            raise WorkflowError(409, "This opening has ended, so its offer can't be changed.")
        return customer, opening

    def decline_upgrade(self, actor, request_id, reason):
        with self.database.connect(write=True) as connection:
            opening_id = one(connection, "SELECT opening_id FROM offer_requests WHERE id = ?", (request_id,))["opening_id"]
            customer, opening, _ = self._opening(connection, opening_id)
            asked = connection.execute("SELECT * FROM offer_requests WHERE id = ? AND status = 'open'", (request_id,)).fetchone()
            if asked is None:
                raise WorkflowError(409, REQUEST_CLOSED)
            usage.close_request(connection, asked, "declined", actor, reason)
            return self._event(connection, actor, customer["id"], "opening.upgrade_declined",
                               f"Upgrade of {opening['title']} to {OFFERS[asked['offer']].name} declined", reason, opening_id=opening_id)

    def add_free(self, actor, opening_id, count, reason):
        with self.database.connect(write=True) as connection:
            customer, opening, terms = self._opening(connection, opening_id)
            if terms["offer"] is None:
                raise WorkflowError(409, "Choose an offer for this opening first.")
            before, after = {"free_candidates": terms["free_candidates"]}, {"free_candidates": terms["free_candidates"] + count}
            connection.execute("UPDATE opening_offers SET free_candidates = ? WHERE opening_id = ?", (after["free_candidates"], opening_id))
            audit(connection, opening_id, actor, "opening.free_candidates", "Your account manager added free candidates", before, after)
            return self._event(connection, actor, customer["id"], "opening.free_candidates",
                               f"{opening['title']} given {count} free candidate{'' if count == 1 else 's'}", reason, before, after, opening_id)

    def change_role(self, actor, opening_id, staff_id, role, remove, reason):
        with self.database.connect() as connection:
            username = one(connection, "SELECT username FROM staff WHERE id = ? AND customer_id IS NOT NULL", (staff_id,))["username"]
        done = {}

        def record(connection, opening, person):
            name, label = person["name"] or person["username"], role.replace("_", " ")
            summary = f"{name} removed as {label} on {opening['title']}" if remove else f"{name} made {label} on {opening['title']}"
            done.update(self._event(connection, actor, opening["customer_id"], "opening.role", summary, reason,
                                    updated={"staff_id": staff_id, "role": role, "removed": remove}, opening_id=opening_id))

        change = self.workflow.revoke_role if remove else self.workflow.grant_role
        change(opening_id, username, role, reason, actor=actor, record=record)
        if not done:
            raise WorkflowError(409, "This person already has that role on the opening.")
        return done

    # ---- The new person's side of a setup link ----

    @staticmethod
    def _link(connection, token):
        row = connection.execute(
            """SELECT l.totp_secret, s.id, s.username, s.name, s.disabled_at, c.name AS company, c.suspended_at
               FROM staff_setup_links l JOIN staff s ON s.id = l.staff_id JOIN customers c ON c.id = s.customer_id
               WHERE l.token_digest = ? AND l.expires_at > ?""", (token_digest(token), time.time())).fetchone()
        if row is None or row["disabled_at"]:
            raise InvalidSetupLink()
        if row["suspended_at"]:
            raise WorkflowError(403, ACCESS_PAUSED)
        return row

    def setup(self, token):
        with self.database.connect() as connection:
            link = self._link(connection, token)
            return {"name": link["name"] or link["username"], "username": link["username"], "company": link["company"],
                    "key": link["totp_secret"], "uri": provisioning_uri(link["totp_secret"], link["username"])}

    def finish_setup(self, token, password, code):
        """Set the password and authenticator, end older sessions, and sign the person in."""
        with self.database.connect() as connection:
            secret = self._link(connection, token)["totp_secret"]
        step = matching_step(secret, code)
        if step is None:
            raise WorkflowError(422, "That code doesn't match. Check the phone's clock and try the next code.")
        digest = password_digest(password, secrets.token_bytes(16))          # slow on purpose, so outside the write lock
        with self.database.connect(write=True) as connection:
            link = self._link(connection, token)
            if connection.execute("DELETE FROM staff_setup_links WHERE token_digest = ?", (token_digest(token),)).rowcount != 1:
                raise InvalidSetupLink()
            connection.execute("UPDATE staff SET password_digest = ?, totp_secret = ?, totp_last_step = ? WHERE id = ?",
                               (digest, secret, step, link["id"]))
            connection.execute("DELETE FROM staff_sessions WHERE staff_id = ?", (link["id"],))
            return StaffAuth.open_session(connection, link["id"])


class InvalidSetupLink(InvalidAssessmentLink):
    """Counts towards the same limit on guessing links as the candidate pages."""

    def __init__(self, message="This setup link has expired or was already used. Ask your account manager for a new one."):
        WorkflowError.__init__(self, 404, message)
