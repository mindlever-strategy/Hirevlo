"""A free trial covers a set number of resumes per company, because the AI reads every one."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from interview_mvp import resume_intake, usage
from interview_mvp.privacy import erase_candidate
from interview_mvp.usage import set_offer
from test_m1 import REASON, REQUEST, environment, upload  # noqa: F401
from test_m3 import docx
from test_m4 import opening_with_policy, verified_application, worker
from test_usage import customer_company


@pytest.fixture(autouse=True)
def four_resumes(monkeypatch):
    monkeypatch.setattr(usage, "TRIAL_RESUMES", 4)


def new_opening(client, title):
    created = client.post("/api/openings", headers=REQUEST, json=REASON | {"title": title})
    assert created.status_code == 201, created.text
    return "/api/openings/" + created.json()["id"]


def send(client, base, *names, key=None):
    return client.post(base + "/resume-batches", headers=REQUEST | ({"X-Upload-Id": key} if key else {}), data=REASON,
                       files=[("files", (name + ".docx", docx(name, name + "@example.test"), "application/octet-stream")) for name in names])


def resumes(client, base):
    return client.get(base).json()["usage"]["resumes"]


def test_the_cap_covers_every_opening_and_both_ways_to_upload(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter:
        first, second = new_opening(recruiter, "First"), new_opening(recruiter, "Second")
        assert resumes(recruiter, first) == {"limit": 4, "used": 0}
        assert send(recruiter, first, "a", "b").status_code == 202
        person = recruiter.post(second + "/applications", headers=REQUEST, json=REASON | {"name": "Cy", "email": "cy@example.test"}).json()
        upload(recruiter, second, person)                                            # an opening with no offer yet counts too
        assert resumes(recruiter, first) == resumes(recruiter, second) == {"limit": 4, "used": 3}

        # A batch that goes over: one is imported, the rest are listed with the reason and nothing about them is stored.
        over = send(recruiter, first, "d", "e", "f", key="k1")
        assert over.status_code == 202, over.text
        errors = [item["error"] for item in over.json()["files"]]
        assert errors == [None, resume_intake.OVER_TRIAL, resume_intake.OVER_TRIAL]
        assert len(recruiter.get(first + "/applications").json()) == 3
        assert send(recruiter, first, "d", "e", "f", key="k1").json()["id"] == over.json()["id"]      # a repeated request is not refused

        for refused in (send(recruiter, second, "g"), recruiter.put(second + f"/applications/{person['id']}/resume", content=b"%PDF-1.5 again",
                        headers=REQUEST | {"X-Resume-Filename": "r.pdf", "X-Change-Reason": "again",
                                           "X-Application-Version": str(recruiter.get(second + "/applications/" + person["id"]).json()["version"])})):
            assert refused.status_code == 409 and "free trial covers 4 resumes" in refused.json()["detail"]
        assert resumes(recruiter, first)["used"] == 4


def test_a_paid_offer_on_any_opening_lifts_the_cap(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter:
        first, second = new_opening(recruiter, "First"), new_opening(recruiter, "Second")
        assert send(recruiter, first, "a", "b", "c", "d").status_code == 202
        assert send(recruiter, second, "e").status_code == 409
        with environment.db.connect(write=True) as connection:
            set_offer(connection, first.rsplit("/", 1)[1], "single")
        assert resumes(recruiter, second) is None
        assert send(recruiter, second, "e", "f").status_code == 202


def test_erasing_a_candidate_does_not_give_the_place_back(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter:
        base = new_opening(recruiter, "First")
        files = send(recruiter, base, "a", "b", "c", "d").json()["files"]
        with environment.db.connect(write=True) as connection:                       # nothing may be running for the candidate
            connection.execute("UPDATE tasks SET status = 'failed'")
        erase_candidate(environment.db, files[0]["application_id"], "operator:test")
        assert resumes(recruiter, base)["used"] == 4 and send(recruiter, base, "e").status_code == 409


def test_uploads_to_two_openings_at_once_cannot_pass_the_cap(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter:
        bases = [new_opening(recruiter, title) for title in ("First", "Second", "Third")]
        with ThreadPoolExecutor(3) as pool:
            answers = list(pool.map(lambda item: send(recruiter, item[1], *(f"{item[0]}{letter}" for letter in "abc")), enumerate(bases)))
        assert {answer.status_code for answer in answers} <= {202, 409}, [answer.text for answer in answers]
        assert resumes(recruiter, bases[0])["used"] == 4


def test_internal_openings_have_no_cap(environment):
    with environment.client("recruiter") as recruiter:
        assert send(recruiter, new_opening(recruiter, "Ours"), "a", "b", "c", "d", "e").status_code == 202


def rescreen(environment, client, base, url):
    """What a changed job profile does to a candidate, then a request to screen the same resume again."""
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE applications SET rescreen_required = 1, version = version + 1 WHERE id = ?", (url.rsplit("/", 1)[1],))
    return client.post(url + "/screening", headers=REQUEST, json=REASON | {
        "criteria_id": client.get(base).json()["active_criteria_id"], "version": client.get(url).json()["version"]})


def test_a_trial_screens_one_resume_three_times_and_a_paid_offer_lifts_that(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_with_policy(environment, recruiter, manager)
        candidate, url = verified_application(environment, recruiter, base, "Ria Patel", "Python, Kubernetes")
        body = REASON | {"criteria_id": opening["active_criteria_id"], "version": candidate["version"]}
        for _ in range(2):                                                          # a double click is one screening
            assert recruiter.post(url + "/screening", headers=REQUEST, json=body).status_code == 202
        assert worker(environment).run_once()
        for _ in range(2):
            assert rescreen(environment, recruiter, base, url).status_code == 202
            assert worker(environment).run_once()
        refused = rescreen(environment, recruiter, base, url)
        assert refused.status_code == 409 and "up to 3 times" in refused.json()["detail"]

        other, other_url = verified_application(environment, recruiter, base, "Bo Lind", "Python")
        assert recruiter.post(other_url + "/screening", headers=REQUEST, json=body | {"version": other["version"]}).status_code == 202
        with environment.db.connect(write=True) as connection:
            set_offer(connection, opening["id"], "single")
        assert rescreen(environment, recruiter, base, url).status_code == 202
