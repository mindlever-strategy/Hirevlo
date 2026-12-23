from collections import deque
import hashlib
import hmac
import math
import secrets
import threading
import time

from .database import INTEGRITY_ERRORS, Database, WorkflowError, identifier, timestamp
from .mfa import matching_step


SESSION_SECONDS = 8 * 60 * 60
SESSION_COOKIE = "interview_session"
DUMMY_PASSWORD = "0" * 32 + ":" + "0" * 128
# scrypt costs real CPU. Bound concurrent password checks so a burst of sign-ins cannot occupy every worker thread.
HASH_SLOTS = threading.BoundedSemaphore(4)
HASH_WAIT_SECONDS = 10


class FailureLimiter:
    """Count recent failures per key in memory; this server runs as a single process."""

    def __init__(self, limit: int, window_seconds: float, *, clock=time.monotonic, max_keys: int = 10_000):
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self.max_keys = max_keys
        self._failures: dict[object, deque] = {}
        self._lock = threading.Lock()

    def _recent(self, key, now):
        failures = self._failures.get(key)
        if failures is None:
            return None
        while failures and failures[0] <= now - self.window:
            failures.popleft()
        if not failures:
            del self._failures[key]
            return None
        return failures

    def retry_after(self, key) -> int:
        """Seconds until the key may try again, or 0 when it is not blocked."""
        with self._lock:
            now = self.clock()
            failures = self._recent(key, now)
            if failures is None or len(failures) < self.limit:
                return 0
            return max(1, math.ceil(failures[-self.limit] + self.window - now))

    def record(self, key):
        with self._lock:
            now = self.clock()
            failures = self._recent(key, now)
            if failures is None:
                if len(self._failures) >= self.max_keys:
                    for stale in list(self._failures):
                        self._recent(stale, now)
                    if len(self._failures) >= self.max_keys:
                        self._failures.pop(next(iter(self._failures)))
                failures = self._failures[key] = deque()
            failures.append(now)
            while len(failures) > self.limit:
                failures.popleft()

    def clear(self, key):
        with self._lock:
            self._failures.pop(key, None)


class SharedFailureLimiter:
    """The same limits as FailureLimiter, kept in the database so every API instance counts together.

    Used on PostgreSQL, where several processes serve requests; SQLite deployments run one process and keep counts in
    memory. Keys are stored as digests, so usernames and client addresses are not readable in the table.
    """

    PURGE_EVERY = 200

    def __init__(self, database, scope: str, limit: int, window_seconds: float, *, clock=time.time):
        self.database = database
        self.scope = scope
        self.limit = limit
        self.window = window_seconds
        self.clock = clock
        self._calls = 0

    def _subject(self, key) -> str:
        return hashlib.sha256(repr(key).encode()).hexdigest()

    def retry_after(self, key) -> int:
        now = self.clock()
        with self.database.connect() as connection:
            recent = [row[0] for row in connection.execute(
                """SELECT failed_at FROM failure_counters WHERE scope = ? AND subject = ? AND failed_at > ?
                   ORDER BY failed_at DESC LIMIT ?""", (self.scope, self._subject(key), now - self.window, self.limit))]
        if len(recent) < self.limit:
            return 0
        return max(1, math.ceil(recent[-1] + self.window - now))

    def record(self, key):
        now = self.clock()
        self._calls += 1
        with self.database.connect(write=True) as connection:
            connection.execute("INSERT INTO failure_counters (scope, subject, failed_at) VALUES (?, ?, ?)",
                               (self.scope, self._subject(key), now))
            if self._calls % self.PURGE_EVERY == 0:
                connection.execute("DELETE FROM failure_counters WHERE scope = ? AND failed_at <= ?", (self.scope, now - self.window))

    def clear(self, key):
        with self.database.connect(write=True) as connection:
            connection.execute("DELETE FROM failure_counters WHERE scope = ? AND subject = ?", (self.scope, self._subject(key)))


def failure_limiter(database, scope: str, limit: int, window_seconds: float):
    """In-memory counts on SQLite (one process); shared counts when the database can serve several."""
    if database.dialect == "postgres":
        return SharedFailureLimiter(database, scope, limit, window_seconds)
    return FailureLimiter(limit, window_seconds)


def too_many_attempts(seconds: int, message: str) -> WorkflowError:
    minutes = max(1, math.ceil(seconds / 60))
    return WorkflowError(429, f"{message} Try again in {minutes} minute{'s' if minutes != 1 else ''}.",
                         headers={"Retry-After": str(seconds)})


def password_digest(password: str, salt: bytes) -> str:
    derived = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return f"{salt.hex()}:{derived.hex()}"


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


SIGN_IN_FAILED = "The username, password or authenticator code is incorrect."
ACCESS_PAUSED = "Your company's access is paused. Contact your account manager."
MFA_SETUP_REQUIRED = "This account needs an authenticator app before it can sign in here. Ask your administrator to set it up."


class StaffAuth:
    """Staff accounts. ``require_mfa`` refuses sign-in to accounts without an authenticator (hosted deployments)."""

    def __init__(self, database: Database, *, require_mfa: bool = False):
        self.database = database
        self.require_mfa = require_mfa

    def create_account(self, username: str, password: str, *, owner: bool = False) -> str:
        """A staff account in the internal company, or the product owner's account, which belongs to no company."""
        username = username.strip()
        if not 1 <= len(username) <= 120 or not 12 <= len(password) <= 256:
            raise WorkflowError(400, "Enter a username and a password of 12–256 characters")
        staff_id = identifier()
        digest = password_digest(password, secrets.token_bytes(16))
        try:
            with self.database.connect(write=True) as connection:
                connection.execute("INSERT INTO staff (id, username, password_digest) VALUES (?, ?, ?)",
                                   (staff_id, username, digest))
                if owner:
                    connection.execute("UPDATE staff SET customer_id = NULL, is_owner = 1 WHERE id = ?", (staff_id,))
        except INTEGRITY_ERRORS as error:
            raise WorkflowError(409, "That username is already in use") from error
        return staff_id

    def sign_in(self, username: str, password: str, code: str | None = None) -> str:
        with self.database.connect() as connection:
            staff = connection.execute(
                """SELECT staff.*, customers.suspended_at FROM staff LEFT JOIN customers ON customers.id = staff.customer_id
                   WHERE username = ?""", (username.strip(),),
            ).fetchone()
        digest = staff["password_digest"] if staff else DUMMY_PASSWORD
        salt, _ = digest.split(":")
        if not HASH_SLOTS.acquire(timeout=HASH_WAIT_SECONDS):
            raise WorkflowError(503, "Sign-in is busy. Try again in a moment.")
        try:
            candidate = password_digest(password, bytes.fromhex(salt))
        finally:
            HASH_SLOTS.release()
        # One message for every failure: a guess never learns whether the password alone was right.
        if not hmac.compare_digest(candidate, digest) or staff is None or staff["disabled_at"]:
            raise WorkflowError(401, SIGN_IN_FAILED)
        step = None
        if staff["totp_secret"]:
            step = matching_step(staff["totp_secret"], code or "", after=staff["totp_last_step"])
            if step is None:
                raise WorkflowError(401, SIGN_IN_FAILED)
        elif self.require_mfa:
            raise WorkflowError(403, MFA_SETUP_REQUIRED)
        if staff["suspended_at"]:
            raise WorkflowError(403, ACCESS_PAUSED)
        with self.database.connect(write=True) as connection:
            if step is not None:
                # Consume the code's time step; a second sign-in with the same code (replay, or a race) loses here.
                used = connection.execute(
                    "UPDATE staff SET totp_last_step = ? WHERE id = ? AND (totp_last_step IS NULL OR totp_last_step < ?)",
                    (step, staff["id"], step),
                )
                if used.rowcount != 1:
                    raise WorkflowError(401, SIGN_IN_FAILED)
            return self.open_session(connection, staff["id"])

    @staticmethod
    def open_session(connection, staff_id) -> str:
        token, now = secrets.token_urlsafe(32), time.time()
        connection.execute("DELETE FROM staff_sessions WHERE expires_at <= ?", (now,))
        connection.execute("INSERT INTO staff_sessions VALUES (?, ?, ?)", (token_digest(token), staff_id, now + SESSION_SECONDS))
        connection.execute("UPDATE staff SET last_sign_in_at = ? WHERE id = ?", (timestamp(), staff_id))
        return token

    def session_staff(self, token: str | None) -> dict:
        if token:
            with self.database.connect() as connection:
                row = connection.execute(
                    """SELECT staff.id, staff.username, staff.is_owner FROM staff_sessions
                       JOIN staff ON staff.id = staff_sessions.staff_id
                       LEFT JOIN customers ON customers.id = staff.customer_id
                       WHERE token_digest = ? AND expires_at > ? AND staff.disabled_at IS NULL
                         AND customers.suspended_at IS NULL""",
                    (token_digest(token), time.time()),
                ).fetchone()
            if row is not None:
                return dict(row) | {"is_owner": bool(row["is_owner"])}
        raise WorkflowError(401, "Sign in is required")

    def session_owner(self, token: str | None) -> dict:
        """The product owner. Always needs an authenticator, and to anyone else the admin routes do not exist."""
        staff = self.session_staff(token)
        if not staff["is_owner"]:
            raise WorkflowError(404, "Not Found")
        with self.database.connect() as connection:
            if connection.execute("SELECT 1 FROM staff WHERE id = ? AND totp_secret IS NOT NULL", (staff["id"],)).fetchone() is None:
                raise WorkflowError(403, "The owner account needs an authenticator app. Set it up with the enroll-mfa command.")
        return staff

    # Account administration (CLI). Each change that weakens or removes access also ends the account's sessions.

    def _staff(self, connection, username):
        staff = connection.execute("SELECT * FROM staff WHERE username = ?", (username.strip(),)).fetchone()
        if staff is None:
            raise WorkflowError(404, "No staff account has that username")
        return staff

    def enroll_mfa(self, username: str, secret: str, code: str):
        """Turn on the authenticator once the user proves their app shows the same codes."""
        step = matching_step(secret, code)
        if step is None:
            raise WorkflowError(422, "That code doesn't match. Check the phone's clock and try the next code.")
        with self.database.connect(write=True) as connection:
            staff = self._staff(connection, username)
            connection.execute("UPDATE staff SET totp_secret = ?, totp_last_step = ? WHERE id = ?",
                               (secret, step, staff["id"]))
            connection.execute("DELETE FROM staff_sessions WHERE staff_id = ?", (staff["id"],))

    def reset_mfa(self, username: str):
        with self.database.connect(write=True) as connection:
            staff = self._staff(connection, username)
            connection.execute("UPDATE staff SET totp_secret = NULL, totp_last_step = NULL WHERE id = ?", (staff["id"],))
            connection.execute("DELETE FROM staff_sessions WHERE staff_id = ?", (staff["id"],))

    def set_disabled(self, username: str, disabled: bool):
        with self.database.connect(write=True) as connection:
            staff = self._staff(connection, username)
            connection.execute("UPDATE staff SET disabled_at = ? WHERE id = ?",
                               (timestamp() if disabled else None, staff["id"]))
            if disabled:
                connection.execute("DELETE FROM staff_sessions WHERE staff_id = ?", (staff["id"],))

    def revoke_sessions(self, username: str) -> int:
        with self.database.connect(write=True) as connection:
            staff = self._staff(connection, username)
            return connection.execute("DELETE FROM staff_sessions WHERE staff_id = ?", (staff["id"],)).rowcount

    def sign_out(self, token: str | None):
        if token:
            with self.database.connect(write=True) as connection:
                connection.execute("DELETE FROM staff_sessions WHERE token_digest = ?", (token_digest(token),))
