"""Teammates a hiring team invites itself.

The setup link goes only to the invited person's own inbox. The recruiter never sees it: whoever holds the link sets the
password, and a recruiter who could finish a hiring manager's account could approve their own work.
"""

from datetime import datetime, timedelta, timezone
import secrets

from .admin import SETUP_HOURS, Admin
from .database import INTEGRITY_ERRORS, WorkflowError
from .email_provider import mailbox
from .identity import deliver_code
from .operations import dispatch_paused
from .trials import PERSONAL_DOMAINS

EMAILS_PER_DAY = 20                 # per company
ROLES = {"hiring_manager": "hiring manager", "recruiter": "recruiter"}
CANNOT_ADD = "That address can't be added here. Check it, or ask your account manager to add this person."
# Nothing the inviter typed is repeated in the email.
INVITE = ("You're invited to HireVlo", """Hello,

A colleague at {domain} added you to their hiring team on HireVlo.

Use this link to choose a password and set up your sign-in:
{link}

It works once and expires in {hours} hours. If you weren't expecting this, ignore this email.

HireVlo""")
ADDED = ("You're on a new hiring team in HireVlo", """Hello,

A colleague at {domain} added you to an opening on HireVlo. Sign in to see it:
{sign_in}

HireVlo""")


def domain_of(address):
    return address.rsplit("@", 1)[1]


class Teams:
    def __init__(self, admin, mail):
        self.admin = admin
        self.database = admin.database
        self.mail = mail

    def _check_mail(self, connection, customer_id):
        if self.mail is None or (dispatch_paused(connection) and not getattr(self.mail, "local", False)):
            raise WorkflowError(503, "Invitations can't be emailed right now. Ask your account manager to add this person.")
        since = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat(timespec="milliseconds")
        sent = connection.execute("""SELECT COUNT(*) FROM customer_events WHERE customer_id = ? AND occurred_at > ?
                                     AND action IN ('person.invited', 'person.invited_again')""", (customer_id, since)).fetchone()[0]
        if sent >= EMAILS_PER_DAY:
            raise WorkflowError(429, "Your company has sent many invitations today. Try again tomorrow, or ask your account manager.")

    @staticmethod
    def _domains(connection, customer):
        """The company's own email domains. A shared one such as gmail.com says nothing about who someone works for."""
        found = {domain_of(row[0]) for row in connection.execute(
            "SELECT email FROM staff WHERE customer_id = ? AND email IS NOT NULL", (customer["id"],)) if "@" in row[0]}
        return (found | {customer["signup_domain"]}) - {None} - PERSONAL_DOMAINS

    def invite(self, actor, opening_id, name, email, role, origin):
        address = mailbox(email)
        if not address:
            raise WorkflowError(422, "Enter a valid email address.")
        reason = "Invited by the hiring team"
        try:
            with self.database.connect(write=True) as connection:
                customer, opening = self.admin._asking(connection, actor, opening_id)
                self._check_mail(connection, customer["id"])
                person = connection.execute(f"SELECT * FROM staff WHERE username = ?{connection.row_lock}", (address,)).fetchone()
                if person is not None and (person["customer_id"] != customer["id"] or person["disabled_at"]):
                    raise WorkflowError(409, CANNOT_ADD)
                path = None
                if person is None:
                    domains = self._domains(connection, customer)
                    if domain_of(address) not in domains:
                        raise WorkflowError(409, "Use an email address at " + " or ".join(sorted(domains)) + ". For anyone else, ask your account manager."
                                            if domains else CANNOT_ADD)
                    path = self.admin._add_person(connection, customer["id"], name, address)["path"]
                    person = connection.execute("SELECT * FROM staff WHERE username = ?", (address,)).fetchone()
                elif self._waiting(connection, person):
                    path = self.admin._setup_link(connection, person["id"])["path"]          # invited before, never signed in
                if not self.admin.workflow.give_role(connection, opening, person, role, reason, actor):
                    raise WorkflowError(409, "This person already has that role on the opening.")
                shown = person["name"] or address
                Admin._event(connection, actor, customer["id"], "person.invited", f"{shown} invited as {ROLES[role]} on {opening['title']}", reason,
                             updated={"staff_id": person["id"], "role": role}, opening_id=opening_id)
        except INTEGRITY_ERRORS as error:
            raise WorkflowError(409, CANNOT_ADD) from error
        return {"name": shown, "email": address, "sent": self._send(address, path, origin)}

    def invite_again(self, actor, opening_id, staff_id, origin):
        """A fresh link for someone on this opening who hasn't signed in yet. The earlier link stops working."""
        with self.database.connect(write=True) as connection:
            customer, opening = self.admin._asking(connection, actor, opening_id)
            person = connection.execute(f"""SELECT * FROM staff WHERE id = ? AND customer_id = ? AND disabled_at IS NULL AND id IN
                                            (SELECT staff_id FROM opening_staff WHERE opening_id = ?){connection.row_lock}""",
                                        (staff_id, customer["id"], opening_id)).fetchone()
            if person is None:
                raise WorkflowError(404, "Record not found")
            if not person["email"] or not self._waiting(connection, person):
                raise WorkflowError(409, "This person has already set up their sign-in.")
            self._check_mail(connection, customer["id"])
            path = self.admin._setup_link(connection, person["id"])["path"]
            shown = person["name"] or person["email"]
            Admin._event(connection, actor, customer["id"], "person.invited_again", f"{shown} sent a new invitation", "Sent again by the hiring team",
                         opening_id=opening_id)
        return {"name": shown, "email": person["email"], "sent": self._send(person["email"], path, origin)}

    @staticmethod
    def _waiting(connection, person):
        return person["last_sign_in_at"] is None and connection.execute(
            "SELECT 1 FROM staff_setup_links WHERE staff_id = ?", (person["id"],)).fetchone() is not None

    def _send(self, address, path, origin):
        subject, body = INVITE if path else ADDED
        body = body.format(domain=domain_of(address), link=origin + (path or ""), hours=SETUP_HOURS, sign_in=origin + "/app")
        outcome, _ = deliver_code(self.mail, {"recipient": address, "subject": subject, "body": body, "thread_token": secrets.token_hex(8)})
        return outcome != "failed"
