"""Free trials that visitors start themselves, and upgrades that hiring teams ask for."""

import re
import threading
import time

import pytest

from interview_mvp import trials
from interview_mvp.deployment import DeploymentError, legal_from_env
from interview_mvp.email_provider import EmailRejected
from interview_mvp.operations import set_dispatch_pause
from test_admin import NEW_PASSWORD, app_with, browser, companies, done, finish, owner, post  # noqa: F401
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_staff_mfa import now_code
from test_usage import customer_company

PERSON = {"name": "Asha Rao", "company": "Acme", "email": "Asha@Acme.test"}


class Inbox:
    local = True

    def __init__(self):
        self.messages, self.refuse = [], False

    def send(self, work):
        if self.refuse:
            raise EmailRejected("no")
        self.messages.append(work.payload)
        return "sent"


@pytest.fixture
def inbox():
    return Inbox()


@pytest.fixture
def site(environment, inbox):
    return app_with(environment, email_provider=inbox)


def ask(site, **changes):
    with browser(site) as visitor:
        return visitor.post("/api/trial", headers=REQUEST, json=PERSON | changes)


def link_in(message):
    return re.search(r"https://testserver(/trial/\S+)", message["body"]).group(1)


def start(site, inbox, **changes):
    done(ask(site, **changes))
    return finish(site, link_in(inbox.messages[-1]))


def test_a_visitor_starts_a_trial_and_creates_their_first_opening(environment, owner, site, inbox):
    with browser(site) as visitor:
        assert "/assets/trial.js" in visitor.get("/trial").text
        assert visitor.get("/api/trial").json() == {"available": True}
    assert done(ask(site)) == {"sent": True, "email": "asha@acme.test"}
    message = inbox.messages[0]
    assert message["recipient"] == "asha@acme.test"
    assert "Asha" not in message["body"] and "Acme" not in message["body"]          # a visitor's words are never relayed
    assert "Acme" not in companies(owner)                                           # nothing exists until the link is used

    path = link_in(message)
    with browser(site) as visitor:
        assert visitor.get(path).headers["Cache-Control"] == "no-store"
        account = done(visitor.get("/api" + path))
        assert account["username"] == "asha@acme.test" and account["company"] == "Acme"
        assert visitor.post("/api" + path, headers=REQUEST, json={"password": NEW_PASSWORD, "code": "000000"}).status_code == 422
        assert "Acme" not in companies(owner)
    asha = finish(site, path)
    assert asha.get("/api/session").json()["is_owner"] is False
    assert asha.get("/api" + path).status_code == 404                               # it works once
    opening = done(asha.post("/api/openings", headers=REQUEST, json=REASON | {"title": "Analyst"}), 201)
    assert opening["usage"]["offer"] == "trial" and opening["usage"]["limit"] == 10
    customer = companies(owner)["Acme"]
    assert customer["signed_up"] and customer["people"][0]["two_step"]
    assert owner.get("/api/admin/log").json()[0]["summary"] == "Asha Rao started a free trial"
    assert asha.get("/api/admin/customers").status_code == 404


def test_one_trial_per_company_without_telling_the_visitor(environment, owner, site, inbox):
    start(site, inbox)
    done(post(owner, "/customers", company="Added", name="Rita", email="rita@added.test"), 201)
    for email in ("asha@acme.test", "ben@acme.test", "ben@mail.acme.test", "new@added.test"):
        with browser(app_with(environment, email_provider=inbox)) as visitor:       # a new app: a fresh per-network count
            response = visitor.post("/api/trial", headers=REQUEST, json=PERSON | {"email": email})
        assert done(response) == {"sent": True, "email": email}                      # the same answer as for a new company
        assert "already has an account" in inbox.messages[-1]["body"] and "/trial/" not in inbox.messages[-1]["body"]


def test_two_links_for_one_company_make_one_trial(environment, owner, site, inbox):
    done(ask(site)); done(ask(site, email="ben@acme.test"))
    first, second = (link_in(message) for message in inbox.messages)
    keys = {}
    with browser(site) as visitor:
        for path in (first, second):
            keys[path] = done(visitor.get("/api" + path))["key"]
    statuses = []

    def use(path):
        with browser(site) as client:
            statuses.append(client.post("/api" + path, headers=REQUEST, json={"password": NEW_PASSWORD, "code": now_code(keys[path])}).status_code)
    threads = [threading.Thread(target=use, args=(path,)) for path in (first, second)]
    [thread.start() for thread in threads]
    [thread.join() for thread in threads]
    assert sorted(statuses) == [200, 409]
    assert len(companies(owner)["Acme"]["people"]) == 1


@pytest.mark.parametrize("email", ["a@gmail.com", "a@mailinator.com", "a@sub.mailinator.com", "nonsense", "a@acme.test\nBcc: b@c.test"])
def test_addresses_that_cannot_start_a_trial(site, inbox, email):
    assert ask(site, email=email).status_code == 422 and not inbox.messages


def test_daily_limits(environment, site, inbox, monkeypatch):
    for _ in range(trials.REQUESTS_PER_ADDRESS):
        done(ask(site))
    assert ask(site).status_code == 429
    for number in range(trials.REQUESTS_PER_CLIENT - trials.REQUESTS_PER_ADDRESS):
        done(ask(site, email=f"a@company{number}.test"))
    refused = ask(site, email="a@another.test")
    assert refused.status_code == 429 and "network" in refused.json()["detail"]
    monkeypatch.setattr(trials, "REQUESTS_IN_ALL", len(inbox.messages))
    service = trials.Trials(environment.db, inbox)
    with pytest.raises(Exception, match="all taken"):
        service.request("A", "B", "a@another.test", "https://testserver")
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE trial_requests SET created_at = ?", (time.time() - trials.DAY - 1,))
    assert service.request("A", "B", "a@another.test", "https://testserver")["sent"]
    with environment.db.connect() as connection:                                    # yesterday's requests are gone
        assert connection.execute("SELECT COUNT(*) FROM trial_requests").fetchone()[0] == 1


def test_an_old_link_stops_working_and_a_refused_email_leaves_nothing(environment, site, inbox):
    done(ask(site))
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE trial_requests SET created_at = ?", (time.time() - trials.DAY - 1,))
    with browser(site) as visitor:
        assert visitor.get("/api" + link_in(inbox.messages[0])).status_code == 404
    inbox.refuse = True
    assert ask(site).status_code == 502
    with environment.db.connect() as connection:
        assert connection.execute("SELECT COUNT(*) FROM trial_requests").fetchone()[0] == 0


def test_sign_up_is_closed_without_email_or_public_pages(environment, inbox):
    hosted = app_with(environment, email_provider=inbox, public_origin="https://hire.example.test")        # no contact address
    with browser(hosted) as visitor:
        assert visitor.get("/trial").headers["location"] == "/app"
        assert visitor.get("/api/trial").json() == {"available": False}
        assert visitor.post("/api/trial", headers=REQUEST, json=PERSON).status_code == 503
    inbox.local = False
    set_dispatch_pause(environment.db, True, "operator:test", "incident")
    assert ask(app_with(environment, email_provider=inbox)).status_code == 503 and not inbox.messages


HOST = {"public_origin": "https://hire.example.test"}
APPROVED = {"INTERVIEW_COMPANY_ADDRESS": "1 Test Street <Pune>", "INTERVIEW_LEGAL_DATE": "2027-01-05"}


def test_a_hosted_site_takes_sign_ups_only_once_the_terms_are_approved(environment, owner, inbox, monkeypatch):
    monkeypatch.setenv("INTERVIEW_CONTACT_EMAIL", "sales@example.test")
    with browser(app_with(environment, email_provider=inbox, **HOST)) as visitor:
        assert visitor.get("/terms").status_code == visitor.get("/privacy").status_code == 404
        assert visitor.get("/pricing").status_code == 200 and "/privacy" not in visitor.get("/pricing").text
        assert "/privacy" not in visitor.get("/status/anything").text
        assert visitor.get("/api/trial").json() == {"available": False}
        assert visitor.post("/api/trial", headers=REQUEST, json=PERSON).status_code == 503 and not inbox.messages
    for name, value in APPROVED.items():
        monkeypatch.setenv(name, value)
    with browser(app_with(environment, email_provider=inbox, **HOST)) as visitor:
        for path in ("/terms", "/privacy"):
            text = visitor.get(path).text
            assert "5 January 2027" in text and "1 Test Street &lt;Pune&gt;" in text and "sales@example.test" in text
            assert "{{" not in text and "demo@example.com" not in text and "Draft" not in text
        assert 'href="/privacy"' in visitor.get("/pricing").text and 'href="/privacy"' in visitor.get("/status/anything").text
        done(visitor.post("/api/trial", headers=REQUEST, json=PERSON))
        path = inbox.messages[0]["body"].split("https://hire.example.test")[1].split()[0]
        key = done(visitor.get("/api" + path))["key"]
        done(visitor.post("/api" + path, headers=REQUEST, json={"password": NEW_PASSWORD, "code": now_code(key)}))
    assert owner.get("/api/admin/log").json()[0]["justification"].endswith("agreed to the terms of 5 January 2027")


def test_a_local_site_shows_the_terms_as_a_draft(site):
    with browser(site) as visitor:
        assert "Draft." in visitor.get("/terms").text and "[registered address]" in visitor.get("/privacy").text


@pytest.mark.parametrize("settings", [{"INTERVIEW_LEGAL_DATE": "2027-01-05"}, {"INTERVIEW_COMPANY_ADDRESS": "x"},
                                      APPROVED | {"INTERVIEW_LEGAL_DATE": "soon"}])
def test_half_set_terms_stop_the_server(settings):
    with pytest.raises(DeploymentError):
        legal_from_env(True, settings)


def test_trial_requests_are_forgotten_after_a_day(environment, site, inbox):
    done(ask(site)); done(ask(site, email="ben@other.test"))
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE trial_requests SET created_at = ? WHERE email = 'asha@acme.test'", (time.time() - trials.DAY - 1,))
    trials.forget_old_requests(environment.db)
    with environment.db.connect() as connection:
        assert [row["email"] for row in connection.execute("SELECT email FROM trial_requests")] == ["ben@other.test"]


# ---- Upgrades ----

def request_upgrade(client, opening_id, offer):
    return client.post(f"/api/openings/{opening_id}/upgrade-request", headers=REQUEST, json={"offer": offer})


@pytest.fixture
def team(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter:
        first = done(recruiter.post("/api/openings", headers=REQUEST, json=REASON | {"title": "First"}), 201)
        yield recruiter, first["id"]


def shown(client, opening_id):
    return client.get("/api/openings/" + opening_id).json()["usage"]


def test_an_upgrade_starts_when_the_owner_approves_it(owner, team):
    recruiter, opening = team
    assert shown(recruiter, opening)["upgrades"] == ["single", "small", "standard"]
    done(request_upgrade(recruiter, opening, "single"), 201)
    assert request_upgrade(recruiter, opening, "small").status_code == 409          # one at a time
    usage = shown(recruiter, opening)
    assert usage["request"]["status"] == "open" and usage["limit"] == 10            # nothing changes yet
    asked = companies(owner)["Acme"]["openings"][0]["request"]
    assert (asked["offer"], asked["base"], asked["extra"], asked["by"]) == ("single", 59, 1.5, "recruiter")
    approve = {"offer": "single", "extra_cents": 150, "request_id": asked["id"]}
    done(post(owner, f"/openings/{opening}/offer", base_cents=4900, **approve))
    usage = shown(recruiter, opening)
    assert usage["limit"] == 100 and usage["request"] is None and usage["upgrades"] == ["small", "standard"]
    assert post(owner, f"/openings/{opening}/offer", base_cents=4900, **approve).status_code == 409        # already answered
    team_view = recruiter.get("/api/openings/" + opening).text + recruiter.get(f"/api/openings/{opening}/audit").text
    assert "opening.upgrade_requested" in team_view and "4900" not in team_view
    assert request_upgrade(recruiter, opening, "single").status_code == 409         # not an upgrade any more


def test_the_team_is_never_charged_more_than_they_were_shown(environment, owner, team):
    recruiter, opening = team
    done(request_upgrade(recruiter, opening, "single"), 201)
    with environment.db.connect(write=True) as connection:                          # asked before the list price went up
        connection.execute("UPDATE offer_requests SET base_cents = 5000")
    path = f"/openings/{opening}/offer"
    assert post(owner, path, offer="single", base_cents=5900, extra_cents=150).status_code == 409
    done(post(owner, path, offer="single", base_cents=5000, extra_cents=150))


def test_declining_and_cancelling(owner, team):
    recruiter, opening = team
    done(request_upgrade(recruiter, opening, "standard"), 201)
    request_id = companies(owner)["Acme"]["openings"][0]["request"]["id"]
    done(post(owner, f"/upgrade-requests/{request_id}/decline"))
    usage = shown(recruiter, opening)
    assert usage["request"]["status"] == "declined" and usage["request"]["answer"] == REASON["justification"] and usage["limit"] == 10
    assert post(owner, f"/upgrade-requests/{request_id}/decline").status_code == 409
    done(request_upgrade(recruiter, opening, "small"), 201)
    request_id = companies(owner)["Acme"]["openings"][0]["request"]["id"]
    cancel = f"/api/openings/{opening}/upgrade-request/cancel"
    done(recruiter.post(cancel, headers=REQUEST))
    assert recruiter.post(cancel, headers=REQUEST).status_code == 409
    # The owner had the dialog open: approving a cancelled request changes nothing.
    assert post(owner, f"/openings/{opening}/offer", offer="small", base_cents=0, extra_cents=0, request_id=request_id).status_code == 409
    assert shown(recruiter, opening)["limit"] == 10 and shown(recruiter, opening)["request"] is None


def test_who_can_ask_for_an_upgrade(environment, owner, team):
    recruiter, opening = team
    with environment.client("manager") as manager, browser(environment.app) as visitor:
        assert request_upgrade(visitor, opening, "single").status_code == 401
        assert request_upgrade(manager, opening, "single").status_code == 404       # not on this opening
        assert request_upgrade(owner, opening, "single").status_code == 404
        done(post(owner, f"/openings/{opening}/roles", staff_id=environment.ids["manager"], role="hiring_manager"))
        assert request_upgrade(manager, opening, "single").status_code in {403, 404}    # only the recruiter asks
    assert request_upgrade(recruiter, opening, "trial").status_code == 422
    second = done(recruiter.post("/api/openings", headers=REQUEST, json=REASON | {"title": "Second"}), 201)
    assert second["usage"]["needs_offer"] and second["usage"]["upgrades"] == ["single", "small", "standard"]
    done(request_upgrade(recruiter, second["id"], "single"), 201)
    done(post(owner, f"/openings/{second['id']}/offer", offer="small", base_cents=39900, extra_cents=150))
    assert shown(recruiter, second["id"])["request"] is None                        # a different offer also answers it
