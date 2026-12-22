"""Hosted deployment settings: public origin for emailed links, allowed hosts, HTTPS-only cookies and proxy trust."""


import pytest
from fastapi.testclient import TestClient

from interview_mvp.api import create_app
from interview_mvp.deployment import DeploymentError, deployment_from_env
from interview_mvp.email_provider import LocalOutbox
from test_final_decisions import ready_candidates
from test_m1 import REASON, REQUEST, environment  # noqa: F401

ORIGIN = "https://hiring.example.com"


def test_local_development_needs_no_settings():
    deployment = deployment_from_env({})
    assert deployment.public_origin is None and not deployment.hosted
    assert deployment.allowed_hosts == ("localhost", "127.0.0.1")
    assert deployment.secure_cookie is False
    assert deployment.trusted_proxies == "127.0.0.1"


def test_a_public_origin_is_normalised_allowed_and_turns_on_secure_cookies():
    deployment = deployment_from_env({"INTERVIEW_PUBLIC_ORIGIN": "HTTPS://Hiring.Example.com/",
                                      "INTERVIEW_ALLOWED_HOSTS": "staff.example.com, "})
    assert deployment.public_origin == ORIGIN and deployment.hosted
    assert deployment.allowed_hosts == ("localhost", "127.0.0.1", "hiring.example.com", "staff.example.com")
    assert deployment.secure_cookie is True
    assert deployment.link_base("http://127.0.0.1:8000/") == ORIGIN


@pytest.mark.parametrize(("environ", "bind", "message"), [
    ({"INTERVIEW_PUBLIC_ORIGIN": "http://hiring.example.com"}, "127.0.0.1", "https://"),
    ({"INTERVIEW_PUBLIC_ORIGIN": "https://hiring.example.com/app"}, "127.0.0.1", "no path"),
    ({"INTERVIEW_PUBLIC_ORIGIN": "hiring.example.com"}, "127.0.0.1", "look like"),
    ({"INTERVIEW_PUBLIC_ORIGIN": "https://user:pw@hiring.example.com"}, "127.0.0.1", "no path"),
    ({"INTERVIEW_ALLOWED_HOSTS": "*"}, "127.0.0.1", "may not be '*'"),
    ({"INTERVIEW_TRUSTED_PROXIES": "*"}, "127.0.0.1", "forge"),
    ({}, "0.0.0.0", "HTTPS proxy"),
    ({"INTERVIEW_PUBLIC_ORIGIN": "http://127.0.0.1:8031"}, "0.0.0.0", "HTTPS proxy"),
])
def test_unsafe_settings_stop_the_server_before_it_starts(environ, bind, message):
    with pytest.raises(DeploymentError, match=message):
        deployment_from_env(environ, bind_host=bind)


def test_plain_http_is_allowed_only_for_this_computer():
    assert deployment_from_env({"INTERVIEW_PUBLIC_ORIGIN": "http://localhost:8031"}).secure_cookie is False
    assert deployment_from_env({"INTERVIEW_PUBLIC_ORIGIN": ORIGIN}, bind_host="0.0.0.0").hosted


def test_the_public_host_is_served_with_hsts_and_others_are_refused(tmp_path):
    app = create_app(tmp_path / "db.sqlite", generate_profiles=False, parse_resumes=False, screen_candidates=False,
                     process_assessments=False, public_origin=ORIGIN)
    with TestClient(app, base_url=ORIGIN) as public, TestClient(app, base_url="https://attacker.example") as other:
        page = public.get("/")
        assert page.status_code == 200
        assert page.headers["Strict-Transport-Security"] == "max-age=31536000"
        assert other.get("/").status_code == 400


def test_the_environment_supplies_the_origin_when_none_is_passed(tmp_path, monkeypatch):
    monkeypatch.setenv("INTERVIEW_PUBLIC_ORIGIN", ORIGIN)
    app = create_app(tmp_path / "db.sqlite", generate_profiles=False, parse_resumes=False, screen_candidates=False,
                     process_assessments=False)
    with TestClient(app, base_url=ORIGIN) as public:
        assert public.get("/").headers.get("Strict-Transport-Security")


def test_emailed_links_use_the_public_origin_not_the_staff_address(environment, tmp_path):
    """Staff reaching the app through the proxy's loopback address must still send candidates the public link."""
    environment.app = create_app(environment.path, allowed_hosts=("testserver",), generate_profiles=False,
                                 parse_resumes=False, screen_candidates=False, process_assessments=False,
                                 email_provider=LocalOutbox(tmp_path / "outbox"), public_origin=ORIGIN,
                                 require_staff_mfa=False)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base, _, people = ready_candidates(environment, recruiter, manager, ["Ada Origin"])
        _, ada_url = people["Ada Origin"]
        assert recruiter.post(base + "/assessment/code-email/approve", headers=REQUEST, json=REASON).json()["approved"]
        issued = recruiter.post(ada_url + "/status-link", headers=REQUEST, json=REASON)
        assert issued.status_code in {200, 201}, issued.text
    with environment.db.connect() as connection:                     # either backend
        texts = [row["body"] for row in connection.execute("SELECT body FROM email_versions") if "/status/" in row["body"]]
    assert texts, "the status-link message was not stored"
    assert all(ORIGIN + "/status/" in text for text in texts)
    assert not any("testserver/status/" in text for text in texts)
