"""The product owner's admin API, one-time setup links, and the public pages' addresses."""

import json
import time

from fastapi.testclient import TestClient
import pytest

from interview_mvp.api import create_app
from interview_mvp.mfa import new_secret
from interview_mvp.security import StaffAuth, token_digest
from test_hiring_plans import approve_plan, shortlisted
from test_interview_panels import assign, panel_round
from test_m1 import PASSWORD, REASON, REQUEST, active_opening, environment  # noqa: F401
from test_m4 import opening_with_policy
from test_round_types import TAKE_HOME, link, publish_content
from test_staff_mfa import now_code
from test_usage import customer_company, submit_take_home

NEW_PASSWORD = "a new long password"


def browser(app):
    return TestClient(app, base_url="https://testserver", follow_redirects=False)


@pytest.fixture
def owner(environment):
    auth, secret = StaffAuth(environment.db), new_secret()
    auth.create_account("owner", PASSWORD, owner=True)
    auth.enroll_mfa("owner", secret, now_code(secret))
    with browser(environment.app) as client:
        signed_in = client.post("/api/session", headers=REQUEST, json={"username": "owner", "password": PASSWORD, "code": now_code(secret, 1)})
        assert signed_in.status_code == 200 and signed_in.json()["is_owner"]
        yield client


def post(client, path, **body):
    return client.post("/api/admin" + path, headers=REQUEST, json=REASON | body)


def done(response, status=200):
    assert response.status_code == status, response.text
    return response.json()


def companies(owner):
    return {item["name"]: item for item in done(owner.get("/api/admin/customers"))["customers"]}


def finish(app, address, password=NEW_PASSWORD):
    client = browser(app)
    path = "/api" + address.removeprefix("https://testserver")
    account = done(client.get(path))
    done(client.post(path, headers=REQUEST, json={"password": password, "code": now_code(account["key"])}))
    return client


def test_only_an_owner_with_an_authenticator_reaches_the_admin_api(environment, owner):
    routes = [route for route in environment.app.routes if getattr(route, "path", "").startswith("/api/admin/")]
    assert len(routes) == 15
    StaffAuth(environment.db).create_account("owner two", PASSWORD, owner=True)
    with browser(environment.app) as visitor, environment.client("recruiter") as staff, environment.client("owner two") as unprotected:
        for client, status in ((visitor, 401), (staff, 404), (unprotected, 403)):
            for route in routes:
                path = route.path.replace("{customer_id}", "internal").replace("{staff_id}", "x").replace("{opening_id}", "x")
                method = next(iter(route.methods - {"HEAD"}))
                response = client.request(method, path, headers=REQUEST, json=REASON if method == "POST" else None)
                assert response.status_code == status, (method, path, response.text)
    assert owner.post("/api/openings", headers=REQUEST, json=REASON | {"title": "Mine"}).status_code == 403
    assert owner.get("/api/openings").json() == []


def test_a_new_customer_goes_from_setup_link_to_a_working_team(environment, owner):
    added = done(post(owner, "/customers", company="Acme", name="Asha Rao", email="Asha@Acme.test"), 201)
    address = added["link"]["url"]
    assert address.startswith("https://testserver/setup/") and added["link"]["email"] == "asha@acme.test"
    token = address.rsplit("/", 1)[1]
    with environment.db.connect() as connection:
        assert connection.execute("SELECT token_digest FROM staff_setup_links").fetchone()[0] == token_digest(token)
    assert token not in json.dumps(companies(owner)) + owner.get("/api/admin/log").text
    assert companies(owner)["Acme"]["people"][0]["setup"] == "waiting"
    assert post(owner, "/customers", company="Other", name="Asha", email="asha@acme.test").status_code == 409
    assert "Other" not in companies(owner)                                              # nothing half-made

    visitor = browser(environment.app)
    path = "/api/setup/" + token
    assert visitor.get("/setup/" + token).headers["Cache-Control"] == "no-store"
    key = done(visitor.get(path))["key"]
    assert visitor.post(path, headers=REQUEST, json={"password": "short", "code": now_code(key)}).status_code == 422
    assert visitor.post(path, headers=REQUEST, json={"password": NEW_PASSWORD, "code": "000000"}).status_code == 422
    asha = finish(environment.app, address)
    assert visitor.get(path).status_code == 404                                         # it works once
    person = companies(owner)["Acme"]["people"][0]
    assert person["two_step"] and person["setup"] is None and person["last_sign_in_at"]
    assert visitor.post("/api/session", headers=REQUEST, json={"username": "asha@acme.test", "password": NEW_PASSWORD, "code": now_code(key, 1)}).status_code == 200

    opening = done(asha.post("/api/openings", headers=REQUEST, json=REASON | {"title": "Analyst"}), 201)
    ben = finish(environment.app, done(post(owner, f"/customers/{added['customer_id']}/people", name="Ben Li", email="ben@acme.test"), 201)["link"]["url"])
    assert ben.get("/api/openings/" + opening["id"]).status_code == 404
    people = {item["name"]: item["id"] for item in companies(owner)["Acme"]["people"]}
    roles = f"/openings/{opening['id']}/roles"
    done(post(owner, roles, staff_id=people["Ben Li"], role="hiring_manager"))
    assert post(owner, roles, staff_id=people["Ben Li"], role="hiring_manager").status_code == 409
    assert post(owner, roles, staff_id=people["Asha Rao"], role="hiring_manager").status_code == 409     # must be two people
    assert post(owner, roles, staff_id=environment.ids["outsider"], role="recruiter").status_code == 404   # another company
    assert ben.get("/api/openings/" + opening["id"]).json()["roles"] == ["hiring_manager"]
    done(post(owner, roles, staff_id=people["Ben Li"], role="hiring_manager", remove=True))
    assert ben.get("/api/openings/" + opening["id"]).status_code == 404


def test_setup_links_expire_are_replaced_and_reset_the_sign_in(environment, owner):
    first = done(post(owner, "/customers", company="Acme", name="Asha", email="asha@acme.test"), 201)["link"]["url"]
    person = companies(owner)["Acme"]["people"][0]["id"]
    second = done(post(owner, f"/people/{person}/setup-link"), 201)["link"]["url"]
    visitor = browser(environment.app)
    assert visitor.get(first.replace("/setup/", "/api/setup/")).status_code == 404
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE staff_setup_links SET expires_at = ?", (time.time() - 1,))
    assert visitor.get(second.replace("/setup/", "/api/setup/")).status_code == 404
    assert companies(owner)["Acme"]["people"][0]["setup"] == "expired"

    asha = finish(environment.app, done(post(owner, f"/people/{person}/setup-link"), 201)["link"]["url"])
    reset = done(post(owner, f"/people/{person}/setup-link"), 201)["link"]["url"]
    assert asha.get("/api/session").status_code == 200                                 # unchanged until the link is used
    finish(environment.app, reset, "another long password")
    assert asha.get("/api/session").status_code == 401
    done(post(owner, f"/people/{person}/setup-link"), 201)
    done(post(owner, f"/people/{person}/sign-in", enabled=False))
    assert post(owner, f"/people/{person}/setup-link").status_code == 409
    assert companies(owner)["Acme"]["people"][0]["setup"] is None


def test_the_owner_cannot_change_an_owner_account(environment, owner):
    with environment.db.connect() as connection:
        me = connection.execute("SELECT id FROM staff WHERE is_owner = 1").fetchone()[0]
    assert post(owner, f"/people/{me}/sign-in", enabled=False).status_code == 404
    assert post(owner, f"/people/{me}/setup-link").status_code == 404
    assert "owner" not in [person["username"] for company in companies(owner).values() for person in company["people"]]


def test_companies_cannot_reach_each_other(environment, owner):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base, round_id, *_ = panel_round(environment, recruiter, manager)
        done(post(owner, "/customers", company="Rival", name="Rita", email="rita@rival.test"), 201)
        rita = finish(environment.app, done(post(owner, f"/people/{companies(owner)['Rival']['people'][0]['id']}/setup-link"), 201)["link"]["url"])
        assert rita.get("/api/openings").json() == [] and rita.get(base).status_code == 404
        # An unknown username and another company's username look the same.
        unknown, foreign = assign(manager, base, round_id, "nobody"), assign(manager, base, round_id, "rita@rival.test", email="r@rival.test")
        assert unknown.status_code == foreign.status_code == 404 and unknown.json() == foreign.json()
        # Even a role row left behind from elsewhere opens nothing.
        with environment.db.connect(write=True) as connection:
            staff = connection.execute("SELECT id FROM staff WHERE username = 'rita@rival.test'").fetchone()[0]
            connection.execute("INSERT INTO opening_staff VALUES (?, ?, 'recruiter')", (base.rsplit("/", 1)[1], staff))
        assert rita.get(base).status_code == 404


def test_offers_prices_and_free_candidates(environment, owner):
    customer_company(environment)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, browser(environment.app) as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        round_id = approve_plan(recruiter, manager, base, "custom", [{"kind": "take_home", "name": "Case"}])[1]["id"]
        publish_content(recruiter, manager, base, round_id, TAKE_HOME)
        ada, bo = (shortlisted(environment, recruiter, opening, base, name)[0] for name in ("Zelda Quill", "Orson Pike"))
        submit_take_home(candidate, link(recruiter, base, ada, round_id))
        submit_take_home(candidate, link(recruiter, base, bo, round_id))

        path = f"/openings/{opening['id']}"
        assert post(owner, path + "/offer", offer="single", base_cents=5901, extra_cents=150).status_code == 422
        assert post(owner, path + "/offer", offer="single", base_cents=-1, extra_cents=150).status_code == 422
        assert post(owner, path + "/offer", offer="gold", base_cents=0, extra_cents=0).status_code == 422
        done(post(owner, path + "/offer", offer="single", base_cents=2500, extra_cents=100))
        shown = companies(owner)["Acme"]["openings"][0]
        assert shown["offer"] == {"key": "single", "base": 25, "included": 40, "extra": 1, "max": 100}
        assert (shown["used"], shown["charge"], shown["weeks"][-1], len(shown["weeks"])) == (2, 25, 2, 8)
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE opening_offers SET included = 0 WHERE opening_id = ?", (opening["id"],))
        assert companies(owner)["Acme"]["openings"][0]["charge"] == 27                 # two extras at the agreed $1
        assert post(owner, path + "/free-candidates", count=101).status_code == 422
        done(post(owner, path + "/free-candidates", count=1))
        assert companies(owner)["Acme"]["openings"][0]["charge"] == 26
        assert recruiter.get(base).json()["usage"]["limit"] == 101
        done(post(owner, path + "/offer", offer="standard", base_cents=0, extra_cents=0))     # a free upgrade
        shown = companies(owner)["Acme"]["openings"][0]
        assert shown["charge"] == 0 and shown["free"] == 1

        # Nothing about a candidate reaches the owner, and no price or private reason reaches the hiring team.
        everything = owner.get("/api/admin/customers").text + owner.get("/api/admin/log").text
        assert not any(word in everything for word in ("Zelda", "zelda", "Orson", ada, bo))
        team_view = recruiter.get(base).text + recruiter.get(base + "/audit").text + recruiter.get("/api/openings").text
        assert "opening.offer_changed" in team_view and "cents" not in team_view and "2500" not in team_view


def test_owner_pause_holds_until_the_owner_resumes(environment, owner):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Held")
        path = f"/openings/{opening['id']}"
        assert post(owner, path + "/resume").status_code == 409
        done(post(owner, path + "/pause"))
        held = recruiter.get(base).json()
        assert held["state"] == "paused"
        refused = recruiter.post(base + "/actions/resume", headers=REQUEST, json=REASON | {"version": held["version"]})
        assert refused.status_code == 409 and "account manager" in refused.json()["detail"]
        done(post(owner, path + "/resume"))
        assert recruiter.get(base).json()["state"] == "active"
        # The team's own pause is theirs to end.
        version = recruiter.get(base).json()["version"]
        assert recruiter.post(base + "/actions/pause", headers=REQUEST, json=REASON | {"version": version}).status_code == 200
        assert post(owner, path + "/resume").status_code == 409


def test_suspending_a_company_stops_everything_and_restoring_resumes_only_that(environment, owner):
    customer_company(environment)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, browser(environment.app) as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        round_id = approve_plan(recruiter, manager, base, "custom", [{"kind": "take_home", "name": "Case"}])[1]["id"]
        publish_content(recruiter, manager, base, round_id, TAKE_HOME)
        ada, _ = shortlisted(environment, recruiter, opening, base, "Ada Paused")
        access = link(recruiter, base, ada, round_id)
        resting, _ = active_opening(environment, recruiter, manager, "Paused by the team")
        assert recruiter.post(f"/api/openings/{resting['id']}/actions/pause", headers=REQUEST, json=REASON | {"version": resting["version"]}).status_code == 200

        done(post(owner, "/customers/Acme/suspend"))
        assert post(owner, "/customers/Acme/suspend").status_code == 409
        assert recruiter.get("/api/session").status_code == 401
        refused = candidate.post("/api/session", headers=REQUEST, json={"username": "recruiter", "password": PASSWORD})
        assert refused.status_code == 403 and "paused" in refused.json()["detail"]
        assert candidate.put(access + "/answers", headers=REQUEST, json={"answers": {"notes": "x"}}).status_code == 409
        assert post(owner, f"/openings/{opening['id']}/resume").status_code == 409

        done(post(owner, "/customers/Acme/restore"))
        submit_take_home(candidate, access)
    with environment.client("recruiter") as recruiter:
        states = {item["title"]: item["state"] for item in recruiter.get("/api/openings").json()}
        assert states["Paused by the team"] == "paused" and states[opening["title"]] == "active"


def test_every_change_needs_a_reason_and_is_logged(environment, owner):
    person = environment.ids["outsider"]
    assert owner.post(f"/api/admin/people/{person}/sign-in", headers=REQUEST, json={"enabled": False}).status_code == 422
    assert owner.post(f"/api/admin/people/{person}/sign-in", headers=REQUEST, json={"enabled": False, "justification": "  "}).status_code == 422
    with environment.client("outsider") as outsider:
        done(post(owner, f"/people/{person}/sign-in", enabled=False))
        assert outsider.get("/api/session").status_code == 401
    assert post(owner, f"/people/{person}/sign-in", enabled=False).status_code == 409
    done(post(owner, "/customers/internal/rename", name="Head office"))
    log = done(owner.get("/api/admin/log"))
    assert [item["summary"] for item in log] == ["Renamed from Internal to Head office", "Sign-in turned off for outsider"]
    assert {item["justification"] for item in log} == {REASON["justification"]} and log[0]["changed_by"] == "owner"
    assert [item["id"] for item in done(owner.get(f"/api/admin/log?before={log[0]['id']}"))] == [log[1]["id"]]
    assert done(owner.get("/api/admin/log?customer=someone-else")) == []


# ---- Public pages ----

def app_with(environment, **options):
    return create_app(environment.path, allowed_hosts=("testserver",), generate_profiles=False, parse_resumes=False, run_agents=False,
                      screen_candidates=False, process_assessments=False, **options)


def test_the_front_door_depends_on_who_is_asking(environment, owner):
    with browser(environment.app) as visitor, environment.client("recruiter") as staff:
        home = visitor.get("/")
        assert home.status_code == 200 and 'href="/pricing"' in home.text and 'href="/app"' in home.text and home.headers["Cache-Control"] == "no-store"
        assert "data-price" in visitor.get("/pricing").text
        assert 'src="/assets/dashboard.js' in visitor.get("/app").text and 'src="/assets/admin.js' in visitor.get("/admin").text
        staff.follow_redirects = False
        assert staff.get("/").headers["location"] == "/app"
        assert owner.get("/").headers["location"] == "/admin"
        assert staff.get("/pricing").status_code == 200
        for client in (visitor, staff, owner):                                          # the logo's address
            assert "Book a demo" in client.get("/home").text


def test_the_contact_address_is_set_by_the_server_and_never_a_placeholder_when_hosted(environment, monkeypatch):
    hosted = {"public_origin": "https://hire.example.test"}
    with TestClient(app_with(environment, **hosted), base_url="https://hire.example.test", follow_redirects=False) as visitor:
        for path in ("/", "/home", "/pricing"):
            assert visitor.get(path).headers["location"] == "/app"
    monkeypatch.setenv("INTERVIEW_CONTACT_EMAIL", "sales@example.test")
    with TestClient(app_with(environment, **hosted), base_url="https://hire.example.test", follow_redirects=False) as visitor:
        for path in ("/", "/home", "/pricing"):
            page = visitor.get(path)
            assert page.status_code == 200 and "sales@example.test" in page.text and "demo@example.com" not in page.text
