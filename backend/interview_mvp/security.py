from collections import deque
import hashlib
import hmac
import math
import secrets
import threading
import time

from .database import INTEGRITY_ERRORS, Database, WorkflowError, identifier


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


class StaffAuth:
    def __init__(self, database: Database):
        self.database = database

    def create_account(self, username: str, password: str) -> str:
        username = username.strip()
        if not 1 <= len(username) <= 120 or not 12 <= len(password) <= 256:
            raise WorkflowError(400, "Enter a username and a password of 12–256 characters")
        staff_id = identifier()
        digest = password_digest(password, secrets.token_bytes(16))
        try:
            with self.database.connect(write=True) as connection:
                connection.execute("INSERT INTO staff VALUES (?, ?, ?)", (staff_id, username, digest))
        except INTEGRITY_ERRORS as error:
            raise WorkflowError(409, "That username is already in use") from error
        return staff_id

    def sign_in(self, username: str, password: str) -> str:
        with self.database.connect() as connection:
            staff = connection.execute(
                "SELECT * FROM staff WHERE username = ?", (username.strip(),),
            ).fetchone()
        digest = staff["password_digest"] if staff else DUMMY_PASSWORD
        salt, _ = digest.split(":")
        if not HASH_SLOTS.acquire(timeout=HASH_WAIT_SECONDS):
            raise WorkflowError(503, "Sign-in is busy. Try again in a moment.")
        try:
            candidate = password_digest(password, bytes.fromhex(salt))
        finally:
            HASH_SLOTS.release()
        if not hmac.compare_digest(candidate, digest) or staff is None:
            raise WorkflowError(401, "Invalid username or password")
        token = secrets.token_urlsafe(32)
        now = time.time()
        with self.database.connect(write=True) as connection:
            connection.execute("DELETE FROM staff_sessions WHERE expires_at <= ?", (now,))
            connection.execute(
                "INSERT INTO staff_sessions VALUES (?, ?, ?)",
                (token_digest(token), staff["id"], now + SESSION_SECONDS),
            )
        return token

    def session_staff(self, token: str | None) -> dict:
        if token:
            with self.database.connect() as connection:
                row = connection.execute(
                    """SELECT staff.id, staff.username FROM staff_sessions
                       JOIN staff ON staff.id = staff_sessions.staff_id
                       WHERE token_digest = ? AND expires_at > ?""",
                    (token_digest(token), time.time()),
                ).fetchone()
            if row is not None:
                return dict(row)
        raise WorkflowError(401, "Sign in is required")

    def sign_out(self, token: str | None):
        if token:
            with self.database.connect(write=True) as connection:
                connection.execute("DELETE FROM staff_sessions WHERE token_digest = ?", (token_digest(token),))
