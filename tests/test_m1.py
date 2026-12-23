from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import time

from fastapi.testclient import TestClient
import pytest

from interview_mvp.api import create_app
from interview_mvp.database import INTEGRITY_ERRORS, Database, identifier, timestamp
from interview_mvp.security import StaffAuth
from interview_mvp.worker import LEASE_SECONDS, RetryableTaskError, Worker, WorkResult
from interview_mvp.workflow import Workflow, application_for, enqueue_task


REQUEST = {"X-Workflow-Request": "1"}
REASON = {"justification": "M1 acceptance fixture"}
PASSWORD = "test-only passphrase"
VALID_PROFILE = {
    "role_summary": "Deliver and maintain internal Python services.",
    "responsibilities": ["Maintain API endpoints"],
    "mandatory": ["Python"],
    "preferred": ["FastAPI"],
    "experience": "One year of service development or equivalent portfolio.",
    "availability": "Start within 30 days.",
    "competencies": [{"name": "Service development", "evidence": "Example of an API they shipped", "weight": 100}],
}


@dataclass
class Environment:
    path: Path
    app: object
    db: Database
    workflow: Workflow
    ids: dict

    def client(self, username):
        client = TestClient(self.app, base_url="https://testserver")
        response = client.post("/api/session", json={"username": username, "password": PASSWORD}, headers=REQUEST)
        assert response.status_code == 200, response.text
        assert "httponly" in response.headers["set-cookie"].lower()
        assert "secure" in response.headers["set-cookie"].lower()
        return client


@pytest.fixture
def environment(tmp_path):
    path = tmp_path / "recruiting.db"
    db = Database(path)
    db.migrate()
    db.migrate()
    auth = StaffAuth(db)
    ids = {name: auth.create_account(name, PASSWORD) for name in ("recruiter", "manager", "outsider")}
    app = create_app(path, allowed_hosts=("testserver",), generate_profiles=False, parse_resumes=False, run_agents=False,
                     screen_candidates=False)
    return Environment(path, app, db, Workflow(db), ids)


def active_opening(environment, recruiter, manager, title):
    opening = recruiter.post("/api/openings", json=REASON | {"title": title}, headers=REQUEST).json()
    base = "/api/openings/" + opening["id"]
    environment.workflow.grant_role(opening["id"], "manager", "hiring_manager", "Assigned hiring manager")
    criteria = recruiter.post(base + "/criteria", json=REASON | {"profile": VALID_PROFILE},
                              headers=REQUEST).json()
    response = manager.post(base + "/criteria/" + criteria["id"] + "/approve",
                            json=REASON | {"version": opening["version"], "edit_version": criteria["edit_version"]},
                            headers=REQUEST)
    assert response.status_code == 200, response.text
    return response.json(), base


def application(client, base, name):
    response = client.post(base + "/applications", json=REASON | {"name": name, "email": "fixture@example.test"},
                           headers=REQUEST)
    assert response.status_code == 201, response.text
    return response.json()


def upload(client, base, candidate):
    response = client.put(
        base + "/applications/" + candidate["id"] + "/resume",
        content=b"%PDF-1.5 synthetic fixture " + candidate["id"].encode(), headers=resume_headers(candidate["version"]),
    )
    assert response.status_code == 201, response.text
    return response.json()


def resume_headers(version):
    return REQUEST | {"X-Resume-Filename": "resume.pdf", "X-Application-Version": str(version),
                      "X-Change-Reason": "M1%20fixture"}


def stage_email(environment, opening, candidate):
    # M4 and M5 will produce these records. Test the M1 worker boundary using approved fixtures.
    decision, message = identifier(), identifier()
    with environment.db.connect(write=True) as connection:
        connection.execute(
            "UPDATE applications SET stage = 'decision_recorded', version = version + 1 WHERE id = ?",
            (candidate["id"],),
        )
        row = application_for(connection, opening["id"], candidate["id"])
        connection.execute("""INSERT INTO decisions (id, application_id, criteria_id, application_version,
                           disposition, approved_by, approved_at, justification) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                           (decision, candidate["id"], opening["active_criteria_id"], row["version"],
                            "shortlist", environment.ids["recruiter"], timestamp(), "Approved fixture"))
        connection.execute("INSERT INTO communications VALUES (?, ?, ?, ?, ?, ?, ?, NULL)",
                           (message, decision, candidate["email"], "Approved shortlist", "Approved message body",
                            environment.ids["recruiter"], timestamp()))
        return enqueue_task(connection, row, "email", {"subject": "Untrusted staging payload"},
                            operation_id="dispatch:" + message, criteria_id=opening["active_criteria_id"],
                            communication_id=message)


def opening_action(client, base, action, version):
    return client.post(base + "/actions/" + action, json=REASON | {"version": version}, headers=REQUEST)


def test_ac_1_1_pause_resume_termination_and_in_flight_email(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        first, first_base = active_opening(environment, recruiter, manager, "First opening")
        second, second_base = active_opening(environment, recruiter, manager, "Second opening")
        paused_resume = upload(recruiter, first_base, application(recruiter, first_base, "First applicant"))
        queued_email = stage_email(environment, first, application(recruiter, first_base, "Email applicant"))
        continuing = upload(recruiter, second_base, application(recruiter, second_base, "Second applicant"))

        paused = opening_action(recruiter, first_base, "pause", first["version"])
        assert paused.status_code == 200
        assert paused.json()["state"] == "paused"
        assert all(task["status"] == "queued" for task in paused.json()["tasks"])

        handled = []
        def parse(work):
            handled.append(work.application_id)
            return WorkResult(next_stage="parse_review")

        worker = Worker(environment.db, {"parse_resume": parse, "email": lambda _: WorkResult(provider_reference="fixture")})
        assert worker.run_once()
        assert handled == [continuing["id"]]
        assert worker.run_once() is False

        # A new profile revision makes only the queued resume task stale.
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE applications SET version = version + 1 WHERE id = ?", (paused_resume["id"],))

        resumed = opening_action(recruiter, first_base, "resume", paused.json()["version"])
        assert resumed.status_code == 200
        in_flight = worker.claim()
        assert in_flight.task_id == queued_email
        assert in_flight.payload["subject"] == "Approved shortlist"
        assert worker.start_dispatch(in_flight)
        pending = upload(recruiter, first_base, application(recruiter, first_base, "Queued applicant"))

        ended = opening_action(recruiter, first_base, "terminate", resumed.json()["version"])
        assert ended.status_code == 200
        assert ended.json()["state"] == "terminated"
        assert ended.json()["tasks"][0]["status"] == "running"
        assert ended.json()["tasks"][0]["id"] == queued_email
        for candidate in (paused_resume, pending):
            response = recruiter.get(first_base + "/applications/" + candidate["id"]).json()
            assert response["tasks"][0]["status"] == "cancelled"

        worker.finish(in_flight)
        outstanding = recruiter.get(first_base).json()["tasks"]
        assert [(task["id"], task["status"]) for task in outstanding] == [(queued_email, "reconcile")]
        response = recruiter.post(first_base + "/tasks/" + queued_email + "/retry", headers=REQUEST, json=REASON)
        assert response.status_code == 409
        assert worker.run_once() is False

        worker.reconcile_email(queued_email, "provider-confirmation", "Confirmed in provider fixture")
        assert recruiter.get(first_base).json()["tasks"] == []
        with environment.db.connect() as connection:
            assert connection.execute("SELECT provider_reference FROM communications").fetchone()[0] == "provider-confirmation"


def test_ac_1_2_scope_downloads_lists_decisions_and_approval(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as outsider:
        opening = recruiter.post("/api/openings", json=REASON | {"title": "Private opening"}, headers=REQUEST).json()
        oid = opening["id"]
        base = "/api/openings/" + oid
        criteria = recruiter.post(base + "/criteria", json=REASON | {"profile": VALID_PROFILE},
                                  headers=REQUEST).json()
        approval_url = base + "/criteria/" + criteria["id"] + "/approve"
        approval = REASON | {"version": opening["version"], "edit_version": criteria["edit_version"]}
        assert recruiter.post(approval_url, json=approval, headers=REQUEST).status_code == 404
        assert manager.post(approval_url, json=approval, headers=REQUEST).status_code == 404
        environment.workflow.grant_role(oid, "manager", "hiring_manager", "Assigned hiring manager")
        active = manager.post(approval_url, json=approval, headers=REQUEST)
        assert active.status_code == 200
        candidate = upload(recruiter, base, application(recruiter, base, "Private applicant"))
        stage_email(environment, active.json(), candidate)
        candidate_url = base + "/applications/" + candidate["id"]
        document_url = candidate_url + "/documents/" + candidate["documents"][0]["id"]
        assert recruiter.get(candidate_url).json()["decisions"][0]["disposition"] == "shortlist"
        assert manager.get(document_url).content.startswith(b"%PDF")
        assert "attachment" in manager.get(document_url).headers["content-disposition"]
        assert outsider.get("/api/openings").json() == []
        for url in (base, base + "/applications", base + "/criteria", candidate_url, document_url, base + "/audit"):
            assert outsider.get(url).status_code == 404
        assert outsider.post(base + "/applications", json=REASON | {"name": "Intruder"},
                             headers=REQUEST).status_code == 404
        assert outsider.put(candidate_url + "/resume", content=b"new file",
                            headers=resume_headers(2)).status_code == 404
        assert opening_action(outsider, base, "pause", active.json()["version"]).status_code == 404
        assert opening_action(manager, base, "pause", active.json()["version"]).status_code == 404
        outsider_opening = outsider.post("/api/openings", json=REASON | {"title": "Other opening"},
                                         headers=REQUEST).json()
        spoofed = document_url.replace(oid, outsider_opening["id"])
        assert outsider.get(spoofed).status_code == 404


def test_ac_1_3_worker_restart_status_audit_and_concurrent_updates(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Concurrent opening")
        candidate = upload(recruiter, base, application(recruiter, base, "Recovering applicant"))
        candidate_url = base + "/applications/" + candidate["id"]
        initial = time.time() + 1
        handlers = {"parse_resume": lambda _: WorkResult(next_stage="parse_review")}
        abandoned = Worker(environment.db, handlers, clock=lambda: initial).claim()
        assert abandoned is not None
        assert recruiter.get(candidate_url).json()["tasks"][0]["status"] == "running"
        restarted = Worker(environment.db, handlers, clock=lambda: initial + LEASE_SECONDS + 1)
        assert restarted.run_once()
        assert restarted.finish(abandoned, WorkResult(next_stage="parse_review")) is False
        state = recruiter.get(candidate_url).json()
        assert state["stage"] == "parse_review"
        assert state["tasks"][0]["status"] == "succeeded"
        assert state["tasks"][0]["attempts"] == 2
        assert recruiter.get(base).json()["stage_counts"] == {"parse_review": 1}

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(opening_action, recruiter, base, "pause", opening["version"]) for _ in range(2)]
            assert sorted(call.result().status_code for call in futures) == [200, 409]

        events = recruiter.get(base + "/audit").json()
        stages = [event for event in events if event["action"] == "application.stage"]
        assert [event["updated_value"]["stage"] for event in stages].count("parse_review") == 1
        assert any(event["action"] == "task.queued" and "lease expired" in event["justification"] for event in events)
        # Older history: `before` returns the events that came just before that one, and stays inside the opening.
        assert recruiter.get(base + f"/audit?before={events[2]['id']}").json() == events[3:]
        assert recruiter.get(base + f"/audit?before={events[-1]['id']}").json() == []
        assert recruiter.get(base + "/audit?before=0").status_code == 422
        pauses = [event for event in events if event["action"] == "opening.pause"]
        assert len(pauses) == 1
        pause = pauses[0]
        assert pause["actor"] == environment.ids["recruiter"]
        assert pause["reviewer"] == "recruiter"
        assert pause["occurred_at"].endswith("+00:00")
        assert pause["justification"] == REASON["justification"]
        assert pause["previous_value"] == {"state": "active", "version": opening["version"]}
        assert pause["updated_value"] == {"state": "paused", "version": opening["version"] + 1}
        with pytest.raises(INTEGRITY_ERRORS), environment.db.connect(write=True) as connection:
            connection.execute("DELETE FROM audit_events WHERE id = ?", (pause["id"],))


def test_retry_boundary_and_email_worker_restart(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Email recovery")
        stage_email(environment, opening, application(recruiter, base, "Email recovery candidate"))
        starting = time.time() + 1
        operations = []

        def fail_before_dispatch(work):
            operations.append(work.operation_id)
            raise RetryableTaskError()

        worker = Worker(environment.db, {"email": fail_before_dispatch}, clock=lambda: starting)
        assert worker.run_once()
        assert worker.run_once() is False
        retry = Worker(environment.db, {"email": fail_before_dispatch}, clock=lambda: starting + 3)
        claimed = retry.claim()
        assert claimed.operation_id == operations[0]
        paused = opening_action(recruiter, base, "pause", opening["version"]).json()
        assert retry.start_dispatch(claimed) is False
        assert recruiter.get(base).json()["tasks"][0]["status"] == "queued"
        assert opening_action(recruiter, base, "resume", paused["version"]).status_code == 200
        reclaimed = retry.claim()
        assert reclaimed.operation_id == operations[0]
        assert retry.start_dispatch(reclaimed) is True
        restart = Worker(environment.db, {"email": fail_before_dispatch},
                         clock=lambda: starting + 3 + LEASE_SECONDS + 1)
        assert restart.run_once() is False
        task = recruiter.get(base).json()["tasks"][0]
        assert task["status"] == "reconcile"
        assert recruiter.post(base + "/tasks/" + task["id"] + "/retry", json=REASON,
                              headers=REQUEST).status_code == 409


def test_known_failure_visible_and_manual_retry_uses_same_task(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base = active_opening(environment, recruiter, manager, "Manual retry")
        candidate = upload(recruiter, base, application(recruiter, base, "Retry candidate"))
        pending = recruiter.get(base).json()["tasks"][0]

        def unavailable(_work):
            raise ValueError("Sensitive internal error detail")

        assert Worker(environment.db, {"parse_resume": unavailable}).run_once()
        failed = recruiter.get(base).json()["tasks"][0]
        assert failed["status"] == "failed"
        assert failed["last_error"] == "Task failed before completion"
        status = recruiter.post(base + "/tasks/" + pending["id"] + "/retry", json=REASON, headers=REQUEST)
        assert status.status_code == 200
        assert status.json()["status"] == "queued"
        assert status.json()["id"] == pending["id"]
        assert Worker(environment.db, {"parse_resume": lambda _: WorkResult("parse_review")}).run_once()
        current = recruiter.get(base + "/applications/" + candidate["id"]).json()
        assert current["stage"] == "parse_review"
        assert current["tasks"][0]["status"] == "succeeded"
        retry_event = next(row for row in recruiter.get(base + "/audit").json()
                           if row["action"] == "task.queued" and row["actor"] == environment.ids["recruiter"])
        assert retry_event["previous_value"] == {"attempts": 1, "status": "failed"}
        assert retry_event["updated_value"] == {"attempts": 0, "status": "queued"}


def test_stale_email_blocked_and_one_concurrent_dispatch(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Concurrent dispatch")
        stale = stage_email(environment, opening, application(recruiter, base, "Stale criteria"))
        deliveries = []

        def deliver(work):
            deliveries.append(work.operation_id)
            return WorkResult(provider_reference="provider-fixture")

        worker = Worker(environment.db, {"email": deliver})
        claimed = worker.claim()
        assert claimed.task_id == stale
        revision = recruiter.post(base + "/criteria", json=REASON | {"profile": VALID_PROFILE | {"mandatory": ["SQL"]}},
                                   headers=REQUEST).json()
        updated = manager.post(base + "/criteria/" + revision["id"] + "/approve",
                               json=REASON | {"version": opening["version"], "edit_version": revision["edit_version"]},
                               headers=REQUEST).json()
        assert worker.start_dispatch(claimed) is False
        assert deliveries == []
        stage_email(environment, updated, application(recruiter, base, "Current criteria"))
        competing_worker = Worker(environment.db, {"email": deliver})
        with ThreadPoolExecutor(max_workers=2) as executor:
            assert sorted(executor.map(lambda runner: runner.run_once(), [worker, competing_worker])) == [False, True]
        assert len(deliveries) == 1


def test_browser_request_guard_and_session_revocation(environment):
    with TestClient(environment.app, base_url="https://testserver") as client:
        assert client.get("/").status_code == 200
        assert client.get("/assets/dashboard.js").status_code == 200
        assert client.get("/api/openings").status_code == 401
        credentials = {"username": "recruiter", "password": PASSWORD}
        assert client.post("/api/session", json=credentials).status_code == 403
        assert client.post("/api/session", json=credentials, headers=REQUEST).status_code == 200
        old_cookie = client.cookies.get("interview_session")
        assert client.delete("/api/session", headers=REQUEST).status_code == 200
        client.cookies.set("interview_session", old_cookie)
        assert client.get("/api/openings").status_code == 401
