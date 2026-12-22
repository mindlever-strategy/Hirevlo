"""Malware scanning of uploaded documents: clamd protocol, fail-closed behaviour and wiring into every document upload."""

import socket
import struct
import threading

import pytest

from interview_mvp.api import create_app
from interview_mvp.database import WorkflowError
from interview_mvp.rounds import RoundWork
from interview_mvp.scanning import (FLAGGED_MESSAGE, ClamdScanner, NoScanner, ScannerUnavailable, Verdict,
                                    configured_upload_scanner, file_problem, scanner_setting_problem)
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_m3 import batch, docx, pdf

# The standard harmless anti-virus test string. Real scanners report it as Eicar-Test-Signature.
EICAR = rb"X5O!P%@AP[4\PZX54(P^)7CC)7}$EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"


class FakeClamd:
    """A clamd stand-in speaking INSTREAM. `reply` overrides the verdict, e.g. to simulate a size-limit error."""

    def __init__(self, reply=None):
        self.reply = reply
        self.received = []
        self.server = socket.socket()
        self.server.bind(("127.0.0.1", 0))
        self.server.listen()
        self.port = self.server.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                connection, _ = self.server.accept()
            except OSError:
                return
            with connection:
                stream = connection.makefile("rb")
                assert stream.read(10) == b"zINSTREAM\0"
                data = b""
                while True:
                    (size,) = struct.unpack("!I", stream.read(4))
                    if not size:
                        break
                    data += stream.read(size)
                self.received.append(data)
                reply = self.reply if self.reply is not None else (
                    b"stream: Eicar-Test-Signature FOUND" if EICAR in data else b"stream: OK")
                connection.sendall(reply + b"\0")

    def close(self):
        self.server.close()


@pytest.fixture
def clamd():
    server = FakeClamd()
    yield server
    server.close()


def closed_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def test_clamd_clean_and_flagged_files_across_chunk_boundaries(clamd):
    scanner = ClamdScanner("127.0.0.1", clamd.port, timeout=5)
    large = b"%PDF-1.7 " + b"x" * 200_000
    assert scanner.scan(large) == Verdict(True)
    assert clamd.received[-1] == large                      # sent intact in several 64 KiB chunks
    flagged = scanner.scan(b"%PDF-1.7 " + b"y" * 100_000 + EICAR)
    assert flagged == Verdict(False, "Eicar-Test-Signature")


@pytest.mark.parametrize("reply", [b"INSTREAM size limit exceeded. ERROR", b"", b"stream: something odd"])
def test_no_verdict_is_never_treated_as_clean(reply):
    server = FakeClamd(reply=reply)
    try:
        with pytest.raises(ScannerUnavailable):
            ClamdScanner("127.0.0.1", server.port, timeout=5).scan(b"%PDF-1.7 file")
    finally:
        server.close()


def test_an_unreachable_scanner_fails_closed_with_a_503():
    scanner = ClamdScanner("127.0.0.1", closed_port(), timeout=2)
    with pytest.raises(WorkflowError) as raised:
        file_problem(scanner, b"%PDF-1.7 file")
    assert raised.value.status == 503


def test_settings():
    assert isinstance(configured_upload_scanner({}), NoScanner)
    assert isinstance(configured_upload_scanner({"INTERVIEW_UPLOAD_SCANNER": "disabled"}), NoScanner)
    scanner = configured_upload_scanner({"INTERVIEW_UPLOAD_SCANNER": "clamd://127.0.0.1:3311"})
    assert (scanner.host, scanner.port) == ("127.0.0.1", 3311)
    with pytest.raises(ValueError):
        configured_upload_scanner({"INTERVIEW_UPLOAD_SCANNER": "http://scanner"})
    assert scanner_setting_problem(True, {}) is not None                       # hosted must choose
    assert scanner_setting_problem(True, {"INTERVIEW_UPLOAD_SCANNER": "disabled"}) is None
    assert scanner_setting_problem(False, {}) is None                          # local development needs nothing


def scanning_app(environment, port):
    environment.app = create_app(environment.path, allowed_hosts=("testserver",), generate_profiles=False,
                                 parse_resumes=False, screen_candidates=False, process_assessments=False,
                                 upload_scanner=ClamdScanner("127.0.0.1", port, timeout=5))


def test_a_flagged_resume_is_rejected_and_never_stored(environment, clamd):
    scanning_app(environment, clamd.port)
    with environment.client("recruiter") as recruiter:
        opening = recruiter.post("/api/openings", json=REASON | {"title": "Engineer"}, headers=REQUEST).json()
        base = "/api/openings/" + opening["id"]
        upload = batch(recruiter, base, [("clean.docx", docx("Avery Solis", "Skills: Python")),
                                         ("bad.pdf", pdf("Mallory") + EICAR)])
        assert upload["counts"] == upload["counts"] | {"queued": 1, "validation_failed": 1}
        flagged = next(item for item in upload["files"] if item["filename"] == "bad.pdf")
        assert flagged["error"] == FLAGGED_MESSAGE and flagged["application_id"] is None
    with environment.db.connect() as connection:
        assert connection.execute("SELECT COUNT(*) AS n FROM applications").fetchone()["n"] == 1


def test_scanner_down_rejects_the_whole_batch_and_stores_nothing(environment):
    scanning_app(environment, closed_port())
    with environment.client("recruiter") as recruiter:
        opening = recruiter.post("/api/openings", json=REASON | {"title": "Engineer"}, headers=REQUEST).json()
        base = "/api/openings/" + opening["id"]
        response = recruiter.post(base + "/resume-batches", data=REASON, headers=REQUEST,
                                  files=[("files", ("clean.docx", docx("Avery Solis", "Skills: Python")))])
        assert response.status_code == 503
        assert "nothing was stored" in response.json()["detail"]
    with environment.db.connect() as connection:
        assert connection.execute("SELECT COUNT(*) AS n FROM applications").fetchone()["n"] == 0
        assert connection.execute("SELECT COUNT(*) AS n FROM resume_batches").fetchone()["n"] == 0


def test_a_flagged_take_home_upload_is_refused_before_it_is_saved(environment, monkeypatch):
    class FlagEverything:
        def scan(self, data):
            return Verdict(False, "Test")

    work = RoundWork(environment.db, FlagEverything())
    monkeypatch.setattr(work, "authorize_upload", lambda token, browser=None: None)
    monkeypatch.setattr(work, "_access", lambda *a, **k: pytest.fail("a flagged file must not reach the database"))
    with pytest.raises(WorkflowError) as raised:
        work.save_upload("token", "plan.pdf", b"%PDF-1.4 plan")
    assert raised.value.status == 422 and str(raised.value) == FLAGGED_MESSAGE
