"""Teammates a hiring team invites itself."""

import re
import time

from interview_mvp import team
from test_admin import companies, done, finish, owner, post  # noqa: F401
from test_m1 import REASON, REQUEST, environment  # noqa: F401
from test_trials import inbox, site, start  # noqa: F401


def invite(client, opening_id, name="Ben Li", email="ben@acme.test", role="hiring_manager"):
    return client.post(f"/api/openings/{opening_id}/team", headers=REQUEST, json={"name": name, "email": email, "role": role})


def new_opening(client, title="Analyst"):
    return done(client.post("/api/openings", headers=REQUEST, json=REASON | {"title": title}), 201)["id"]


def link_in(message):
    return re.search(r"https://testserver(/setup/\S+)", message["body"]).group(1)


def members(client, opening_id):
    return {item["username"]: (item["role"], item["invite"]) for item in client.get("/api/openings/" + opening_id).json()["team"]}


def test_a_trial_recruiter_invites_their_hiring_manager(environment, owner, site, inbox):
    asha = start(site, inbox)
    opening = new_opening(asha)
    answer = invite(asha, opening)
    assert done(answer, 201) == {"name": "Ben Li", "email": "ben@acme.test", "sent": True}
    message = inbox.messages[-1]
    link = link_in(message)
    assert message["recipient"] == "ben@acme.test" and "Ben" not in message["body"] and "acme.test" in message["body"]
    # The recruiter must never be able to finish the hiring manager's account.
    token = link.rsplit("/", 1)[1]
    assert token not in answer.text + asha.get("/api/openings/" + opening).text + asha.get(f"/api/openings/{opening}/audit").text
    assert token not in owner.get("/api/admin/log").text
    assert members(asha, opening) == {"asha@acme.test": ("recruiter", None), "ben@acme.test": ("hiring_manager", "waiting")}
    ben = finish(site, link)
    assert ben.get("/api/openings/" + opening).json()["roles"] == ["hiring_manager"]
    assert members(asha, opening)["ben@acme.test"] == ("hiring_manager", None)
    assert invite(asha, opening).status_code == 409                                  # has the role
    assert invite(asha, opening, role="recruiter").status_code == 409                # can't hold both
    assert invite(ben, opening, "Cy", "cy@acme.test").status_code == 404             # only the recruiter invites

    # An existing teammate joins another opening without a new account.
    second = new_opening(asha, "Second")
    done(invite(asha, second), 201)
    assert "/setup/" not in inbox.messages[-1]["body"] and "/app" in inbox.messages[-1]["body"]
    assert ben.get("/api/openings/" + second).status_code == 200
    assert len(companies(owner)["Acme"]["people"]) == 2
    assert owner.get("/api/admin/log").json()[0]["summary"] == "Ben Li invited as hiring manager on Second"


def test_only_people_at_the_company_can_be_invited(environment, owner, site, inbox):
    asha = start(site, inbox)
    opening = new_opening(asha)
    done(post(owner, "/customers", company="Rival", name="Rita", email="rita@rival.test"), 201)
    sent = len(inbox.messages)
    for email in ("rita@rival.test", "someone@elsewhere.test", "friend@gmail.com"):
        assert invite(asha, opening, email=email).status_code == 409
    assert invite(asha, opening, email="nonsense").status_code == 422
    assert invite(asha, opening, role="owner").status_code == 422
    assert len(inbox.messages) == sent and list(members(asha, opening)) == ["asha@acme.test"]
    # Someone whose sign-in the owner turned off can't be brought back this way.
    done(invite(asha, opening), 201)
    ben = next(item["id"] for item in companies(owner)["Acme"]["people"] if item["name"] == "Ben Li")
    done(post(owner, f"/people/{ben}/sign-in", enabled=False))
    assert invite(asha, new_opening(asha, "Second")).status_code == 409


def test_a_personal_domain_does_not_open_the_company_to_everyone_on_it(environment, owner, site, inbox):
    link = done(post(owner, "/customers", company="Solo", name="Sam", email="sam@gmail.com"), 201)["link"]["url"]
    sam = finish(site, link)
    assert invite(sam, new_opening(sam), email="stranger@gmail.com").status_code == 409


def test_sending_an_invitation_again(environment, owner, site, inbox):
    asha = start(site, inbox)
    opening = new_opening(asha)
    inbox.refuse = True
    assert done(invite(asha, opening), 201)["sent"] is False                         # added; the page offers to send again
    inbox.refuse = False
    ben = next(item["id"] for item in asha.get("/api/openings/" + opening).json()["team"] if item["role"] == "hiring_manager")
    again = f"/api/openings/{opening}/team/{ben}/invite"
    done(asha.post(again, headers=REQUEST))
    first = link_in(inbox.messages[-1])
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE staff_setup_links SET expires_at = ?", (time.time() - 1,))
    assert members(asha, opening)["ben@acme.test"][1] == "expired"
    done(asha.post(again, headers=REQUEST))
    assert asha.get("/api" + first).status_code == 404
    finish(site, link_in(inbox.messages[-1]))
    assert asha.post(again, headers=REQUEST).status_code == 409                      # set up already: this can't reset a password
    assert asha.post(f"/api/openings/{opening}/team/{environment.ids['manager']}/invite", headers=REQUEST).status_code == 404


def test_invitation_limits_and_no_email(environment, owner, site, inbox, monkeypatch):
    asha = start(site, inbox)
    opening = new_opening(asha)
    monkeypatch.setattr(team, "EMAILS_PER_DAY", 1)
    done(invite(asha, opening), 201)
    assert invite(asha, opening, "Cy", "cy@acme.test", "recruiter").status_code == 429
    with environment.client("recruiter") as recruiter:                               # this app has no email provider
        assert invite(recruiter, new_opening(recruiter, "Other")).status_code == 503
