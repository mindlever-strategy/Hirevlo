"""Malware scanning for uploaded documents that staff open or a model reads (resumes, take-home submissions).

Scanning happens before anything is stored, so an unscanned file never exists in the database or blob store:
a flagged file is rejected, and if the scanner cannot be reached the upload fails and nothing is kept.

    INTERVIEW_UPLOAD_SCANNER=clamd://127.0.0.1:3310    # ClamAV daemon (the pilot host runs one locally)
    INTERVIEW_UPLOAD_SCANNER=disabled                  # explicit opt-out (development only)
    unset                                              # no scanning; `serve` refuses this on a hosted deployment

Images and audio are not scanned: they are decoded and validated by `media.py` / `assessment.py` and never handed to
staff as files to open with another application.
"""

from dataclasses import dataclass
import os
import socket
import struct
from urllib.parse import urlsplit

from .database import WorkflowError

SETTING = "INTERVIEW_UPLOAD_SCANNER"
CHUNK = 64 * 1024
FLAGGED_MESSAGE = "The malware scan flagged this file, so it was not stored. Ask the candidate for a clean copy."
UNAVAILABLE_MESSAGE = "Files can't be checked for malware right now, so nothing was stored. Try again in a few minutes."


class ScannerUnavailable(RuntimeError):
    """The scanner could not give a verdict. Callers must reject the upload (fail closed)."""


@dataclass(frozen=True)
class Verdict:
    clean: bool
    signature: str | None = None


class ClamdScanner:
    """Talks to clamd over TCP with the INSTREAM command."""

    def __init__(self, host: str, port: int = 3310, timeout: float = 30.0):
        self.host, self.port, self.timeout = host, port, timeout

    def scan(self, data: bytes) -> Verdict:
        try:
            with socket.create_connection((self.host, self.port), timeout=self.timeout) as connection:
                connection.sendall(b"zINSTREAM\0")
                view = memoryview(data)
                for start in range(0, len(view), CHUNK):
                    piece = view[start:start + CHUNK]
                    connection.sendall(struct.pack("!I", len(piece)) + piece)
                connection.sendall(struct.pack("!I", 0))
                reply = b""
                while not reply.endswith(b"\0"):
                    received = connection.recv(4096)
                    if not received:
                        break
                    reply += received
        except OSError as error:
            raise ScannerUnavailable(f"clamd at {self.host}:{self.port} is unreachable ({type(error).__name__})") from error
        text = reply.rstrip(b"\0").decode("utf-8", "replace").strip()
        if text.endswith(" OK"):
            return Verdict(True)
        if text.endswith(" FOUND"):
            return Verdict(False, text.removeprefix("stream:").removesuffix("FOUND").strip())
        # "INSTREAM size limit exceeded. ERROR", an empty reply, or anything unexpected: no verdict.
        raise ScannerUnavailable(f"clamd gave no verdict: {text or 'empty reply'}")


class NoScanner:
    """Scanning switched off (development, tests). Everything passes."""

    def scan(self, data: bytes) -> Verdict:
        return Verdict(True)


def configured_upload_scanner(environ=None):
    environ = os.environ if environ is None else environ
    value = environ.get(SETTING, "").strip()
    if not value or value.lower() == "disabled":
        return NoScanner()
    parts = urlsplit(value)
    if parts.scheme != "clamd" or not parts.hostname:
        raise ValueError(f"{SETTING} must be clamd://host:port or 'disabled'")
    return ClamdScanner(parts.hostname, parts.port or 3310)


def scanner_setting_problem(hosted: bool, environ=None) -> str | None:
    """Why `serve` must not start: a hosted deployment has to choose scanning explicitly."""
    environ = os.environ if environ is None else environ
    if hosted and not environ.get(SETTING, "").strip():
        return f"A hosted deployment needs {SETTING}=clamd://127.0.0.1:3310 (or 'disabled' to accept unscanned uploads)"
    return None


def file_problem(scanner, data: bytes) -> str | None:
    """None for a clean file, a candidate-safe message for a flagged one. Raises WorkflowError 503 without a verdict."""
    try:
        verdict = scanner.scan(bytes(data))
    except ScannerUnavailable as error:
        raise WorkflowError(503, UNAVAILABLE_MESSAGE) from error
    return None if verdict.clean else FLAGGED_MESSAGE
