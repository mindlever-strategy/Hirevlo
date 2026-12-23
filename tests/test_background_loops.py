"""Background loops outlive a failure, and what they log can be traced without quoting anyone's data."""

import logging
import sqlite3
import threading

from fastapi.testclient import TestClient

from interview_mvp import api
from interview_mvp.api import create_app
from interview_mvp.failures import describe
from interview_mvp.worker import Work, Worker


def quiet_app(path, **options):
    return create_app(path, allowed_hosts=("testserver",), generate_profiles=False, screen_candidates=False, run_agents=False,
                      process_assessments=False, **options)


def test_a_worker_loop_survives_a_locked_database(tmp_path, monkeypatch, caplog):
    calls, recovered = [], threading.Event()

    def run_once(self):
        calls.append(1)
        if len(calls) <= 2:
            raise sqlite3.OperationalError("database is locked: ada@example.com")
        recovered.set()
        return False

    monkeypatch.setattr(api, "LOOP_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(Worker, "run_once", run_once)
    with caplog.at_level(logging.ERROR), TestClient(quiet_app(tmp_path / "db.sqlite", dispatch_email=False)):
        assert recovered.wait(10), "the loop stopped after an error"
    failures = [record.getMessage() for record in caplog.records if "Background loop" in record.getMessage()]
    assert len(failures) == 2 and "OperationalError" in failures[0] and "run_once" in failures[0]
    assert "ada@example.com" not in caplog.text


def test_the_expiry_loops_survive_too(tmp_path, monkeypatch):
    calls, recovered = [], threading.Event()

    def expire(_connection):
        calls.append(1)
        if len(calls) == 1:
            raise sqlite3.OperationalError("database is locked")
        recovered.set()

    monkeypatch.setattr(api, "LOOP_RETRY_SECONDS", 0.01)
    monkeypatch.setattr(api, "expire_holds", expire)
    with TestClient(quiet_app(tmp_path / "db.sqlite", dispatch_email=False, parse_resumes=False)):
        assert recovered.wait(10), "the loop stopped after an error"


def test_an_unexpected_task_error_is_logged_without_its_message(monkeypatch, caplog):
    def handler(_work):
        raise KeyError("Ada Lovelace, ada@example.com")

    worker, finished = Worker(None, {"parse_resume": handler}), []
    monkeypatch.setattr(worker, "claim", lambda: Work("task-1", "op-1", "lease", "parse_resume", {}, "opening", "application"))
    monkeypatch.setattr(worker, "finish", lambda work, *args, **kwargs: finished.append(work.task_id))
    with caplog.at_level(logging.ERROR):
        assert worker.run_once()
    assert finished == ["task-1"]
    assert "task-1" in caplog.text and "KeyError" in caplog.text and "handler" in caplog.text
    assert "Ada" not in caplog.text and "ada@" not in caplog.text


def test_describe_names_the_cause_and_never_the_message():
    try:
        try:
            raise ValueError("secret one")
        except ValueError as error:
            raise RuntimeError("secret two") from error
    except RuntimeError as error:
        text = describe(error)
    assert text.startswith("RuntimeError at test_background_loops.py:") and "caused by ValueError at" in text
    assert "secret" not in text
