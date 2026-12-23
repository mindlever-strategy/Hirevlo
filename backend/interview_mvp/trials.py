"""Free trials that visitors start themselves: ask with a work email, then finish from the link sent to it.

Nothing is created until the emailed link is used, which also proves the address. The answer to a request never says
whether the address or company is already known; only the email does.
"""

import secrets
import time

from .admin import Admin, InvalidSetupLink
from .database import INTEGRITY_ERRORS, WorkflowError, identifier, one, timestamp
from .email_provider import DOMAIN, mailbox
from .identity import deliver_code
from .mfa import matching_step, new_secret, provisioning_uri
from .operations import dispatch_paused
from .security import StaffAuth, password_digest, token_digest

DAY = 24 * 60 * 60
REQUESTS_PER_ADDRESS = 3        # each of these is per day
REQUESTS_PER_CLIENT = 5
REQUESTS_IN_ALL = 50
# One trial per company goes by email domain, which means nothing on a shared one.
PERSONAL_DOMAINS = frozenset("""
    gmail.com googlemail.com outlook.com hotmail.com hotmail.co.uk live.com msn.com yahoo.com yahoo.co.uk yahoo.co.in ymail.com
    rocketmail.com icloud.com me.com mac.com aol.com proton.me protonmail.com pm.me gmx.com gmx.net gmx.de web.de mail.com zoho.com
    zohomail.com fastmail.com tutanota.com tuta.io hey.com yandex.com yandex.ru mail.ru qq.com 163.com 126.com rediffmail.com
    naver.com orange.fr free.fr laposte.net libero.it t-online.de comcast.net verizon.net att.net btinternet.com sky.com duck.com""".split())
THROWAWAY_DOMAINS = frozenset("""
    mailinator.com guerrillamail.com guerrillamail.net guerrillamail.org sharklasers.com grr.la 10minutemail.com 10minutemail.net
    temp-mail.org temp-mail.io tempmail.com tempmail.dev tempmailo.com yopmail.com yopmail.fr trashmail.com trashmail.de dispostable.com
    getnada.com nada.email maildrop.cc mailnesia.com mintemail.com mohmal.com throwawaymail.com fakeinbox.com emailondeck.com
    moakt.com spamgourmet.com mytemp.email burnermail.io mail.tm inboxkitten.com tempr.email discard.email mailcatch.com
    33mail.com anonaddy.me mailsac.com minuteinbox.com tempail.com emailfake.com""".split())

CLOSED = "Free trial sign-up is not available right now. Please contact us instead."
TAKEN = "Your company already uses HireVlo. Ask us to add you to its account."
# The visitor's own words are never repeated in the email, so the form can't be used to send someone else's message.
WELCOME = ("Start your HireVlo trial", """Hello,

Use this link to choose a password and start your free trial:
{link}

It works once and expires in 24 hours. If you didn't ask for a trial, ignore this email: nothing is set up until the link is used.

HireVlo""")
KNOWN = ("Your HireVlo account", """Hello,

Someone asked for a HireVlo trial with this address, but your company already has an account.

If you have a sign-in, use it here: {sign_in}
If you don't, contact us{contact} and we'll add you.

If you didn't ask for this, you can ignore this email.

HireVlo""")


def domain_parts(domain):
    """The domain and the ones above it, so mail.acme.com counts as acme.com. The top level alone is left out."""
    labels = domain.split(".")
    return [".".join(labels[start:]) for start in range(len(labels) - 1)]


def company_known(connection, email):
    domain = email.rsplit("@", 1)[1]
    if connection.execute("SELECT 1 FROM staff WHERE username = ?", (email,)).fetchone():
        return True
    parts = set(domain_parts(domain))
    used = {row[0] for row in connection.execute("SELECT signup_domain FROM customers WHERE signup_domain IS NOT NULL")}
    used |= {row[0].rsplit("@", 1)[1] for row in connection.execute("SELECT email FROM staff WHERE email IS NOT NULL") if "@" in row[0]}
    used -= PERSONAL_DOMAINS
    return bool(used & parts) or any(domain in domain_parts(other) for other in used)


def forget_old_requests(database):
    """Remove the names and addresses of trial requests after a day, used or not."""
    with database.connect(write=True) as connection:
        connection.execute("DELETE FROM trial_requests WHERE created_at <= ?", (time.time() - DAY,))


class Trials:
    def __init__(self, database, mail, *, public=True, contact=None, terms_date=None):
        self.database = database
        self.mail = mail
        self.public = public
        self.contact = contact
        self.terms_date = terms_date

    def available(self):
        if not self.public or self.mail is None:
            return False
        with self.database.connect() as connection:
            return bool(getattr(self.mail, "local", False)) or not dispatch_paused(connection)

    def request(self, name, company, email, origin):
        """Email a link to the address. ``origin`` is the site's own address, for the links in it."""
        address = mailbox(email)
        domain = address.rsplit("@", 1)[-1]
        if not address or not DOMAIN.fullmatch(domain):
            raise WorkflowError(422, "Enter a valid email address.")
        if THROWAWAY_DOMAINS & set(domain_parts(domain)):
            raise WorkflowError(422, "Temporary email addresses can't be used. Enter your work email.")
        if PERSONAL_DOMAINS & set(domain_parts(domain)):
            raise WorkflowError(422, "Use your work email. The trial is one per company, so personal addresses can't be used.")
        if not self.available():
            raise WorkflowError(503, CLOSED)
        request_id, token, now = identifier(), secrets.token_urlsafe(32), time.time()
        with self.database.connect(write=True) as connection:
            # One request at a time on PostgreSQL too, so the daily limits hold.
            one(connection, f"SELECT id FROM customers WHERE id = 'internal'{connection.row_lock}", ())
            connection.execute("DELETE FROM trial_requests WHERE created_at <= ?", (now - DAY,))
            if connection.execute("SELECT COUNT(*) FROM trial_requests WHERE email = ?", (address,)).fetchone()[0] >= REQUESTS_PER_ADDRESS:
                raise WorkflowError(429, "We've already sent several emails to this address today. Check your inbox and spam folder.")
            if connection.execute("SELECT COUNT(*) FROM trial_requests").fetchone()[0] >= REQUESTS_IN_ALL:
                raise WorkflowError(429, "Today's free trials are all taken. Try again tomorrow, or contact us.")
            known = company_known(connection, address)
            connection.execute("""INSERT INTO trial_requests (id, token_digest, name, company, email, totp_secret, created_at)
                                  VALUES (?, ?, ?, ?, ?, ?, ?)""", (request_id, token_digest(token), name, company, address, new_secret(), now))
        subject, body = KNOWN if known else WELCOME
        body = body.format(link=f"{origin}/trial/{token}", sign_in=origin + "/app", contact=f" at {self.contact}" if self.contact else "")
        outcome, _ = deliver_code(self.mail, {"recipient": address, "subject": subject, "body": body, "thread_token": secrets.token_hex(8)})
        if outcome == "failed":
            with self.database.connect(write=True) as connection:
                connection.execute("DELETE FROM trial_requests WHERE id = ?", (request_id,))
            raise WorkflowError(502, "We couldn't send the email. Check the address and try again in a minute.")
        return {"sent": True, "email": address}

    # ---- The link in the email ----

    @staticmethod
    def _link(connection, token, lock=""):
        row = connection.execute(f"SELECT * FROM trial_requests WHERE token_digest = ? AND used_at IS NULL AND created_at > ?{lock}",
                                 (token_digest(token), time.time() - DAY)).fetchone()
        if row is None:
            raise InvalidSetupLink("This trial link has expired or was already used. If you finished setting up, sign in. Otherwise ask for a new link.")
        if company_known(connection, row["email"]):
            raise WorkflowError(409, TAKEN)
        return row

    def setup(self, token):
        with self.database.connect() as connection:
            link = self._link(connection, token)
        return {"name": link["name"], "username": link["email"], "company": link["company"],
                "key": link["totp_secret"], "uri": provisioning_uri(link["totp_secret"], link["email"])}

    def finish(self, token, password, code):
        """Create the company and its first person, and sign them in. Their first opening becomes the free trial."""
        with self.database.connect() as connection:
            secret = self._link(connection, token)["totp_secret"]
        step = matching_step(secret, code)
        if step is None:
            raise WorkflowError(422, "That code doesn't match. Check the phone's clock and try the next code.")
        digest = password_digest(password, secrets.token_bytes(16))          # slow on purpose, so outside the write lock
        customer_id, staff_id = identifier(), identifier()
        try:
            with self.database.connect(write=True) as connection:
                link = self._link(connection, token, connection.row_lock)
                connection.execute("UPDATE trial_requests SET used_at = ?, totp_secret = '' WHERE id = ?", (time.time(), link["id"]))
                connection.execute("INSERT INTO customers (id, name, created_at, signup_domain) VALUES (?, ?, ?, ?)",
                                   (customer_id, link["company"], timestamp(), link["email"].rsplit("@", 1)[1]))
                connection.execute("""INSERT INTO staff (id, username, password_digest, customer_id, name, email, totp_secret, totp_last_step)
                                      VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                                   (staff_id, link["email"], digest, customer_id, link["name"], link["email"], secret, step))
                Admin._event(connection, staff_id, customer_id, "customer.signed_up", f"{link['name']} started a free trial",
                             "Signed up on the website" + (f" and agreed to the terms of {self.terms_date}" if self.terms_date else ""))
                return StaffAuth.open_session(connection, staff_id)
        except INTEGRITY_ERRORS as error:
            raise WorkflowError(409, TAKEN) from error
