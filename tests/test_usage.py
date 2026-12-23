"""Who counts towards an opening's offer, when invitations stop, and how existing data is brought in."""

import json
from pathlib import Path
import re
import sqlite3

from fastapi.testclient import TestClient
import pytest

from interview_mvp.database import Database, INTEGRITY_ERRORS, timestamp
from interview_mvp.offers import OFFERS, SCREENINGS_PER_RESUME, TRIAL_RESUMES
from interview_mvp.privacy import erase_candidate
from interview_mvp.security import StaffAuth
from test_hiring_plans import answer_round, approve_plan, publish_round, shortlisted
from test_interview_panels import offer
from test_m1 import PASSWORD, REASON, REQUEST, environment  # noqa: F401
from test_m4 import opening_with_policy
from test_round_types import KNOCKOUT, SCORECARD, TAKE_HOME, decide, link, publish_content

ROOT = Path(__file__).resolve().parents[1]
INVITE_ERROR = "candidate places"


def customer_company(environment, name="Acme"):
    """Move the three fixture accounts into a paying company, before they create anything."""
    with environment.db.connect(write=True) as connection:
        connection.execute("INSERT INTO customers (id, name, created_at) VALUES (?, ?, ?)", (name, name, timestamp()))
        connection.execute("UPDATE staff SET customer_id = ? WHERE is_owner = 0", (name,))


def limit(environment, opening_id, places):
    with environment.db.connect(write=True) as connection:
        connection.execute("UPDATE opening_offers SET hard_limit = ? WHERE opening_id = ?", (places, opening_id))


def usage(client, base):
    return {key: value for key, value in client.get(base).json()["usage"].items() if key in {"used", "invited", "limit"}}


def submit_take_home(candidate, access):
    assert candidate.put(access + "/answers", headers=REQUEST, json={"answers": {"notes": "Book rooms early."}}).status_code == 200
    submitted = candidate.post(access + "/submit", headers=REQUEST)
    assert submitted.status_code == 200, submitted.text


def test_backend_and_pages_show_the_same_prices():
    script = (ROOT / "frontend" / "prices.js").read_text(encoding="utf-8")
    shown = {}
    for key, body in re.findall(r"^\s+(\w+): \{ (name: .*?) \},$", script, re.MULTILINE):
        values = json.loads("{" + re.sub(r"(\w+): ", r'"\1": ', body) + "}")
        shown[key] = (values["name"], round(values["base"] * 100), values["included"], round(values["extra"] * 100), values.get("max"))
        assert values.get("resumes") == (TRIAL_RESUMES if key == "trial" else None)
        assert values.get("screenings") == (SCREENINGS_PER_RESUME if key == "trial" else None)
    assert shown == {key: tuple(value) for key, value in OFFERS.items()}


def test_a_candidate_counts_once_across_rounds_and_eligibility_questions_are_free(environment):
    customer_company(environment)
    rounds = [{"kind": "knockout", "name": "Eligibility", "decided_by": "recruiter"}, {"kind": "take_home", "name": "Case"},
              {"kind": "live_interview", "name": "Panel"}]
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        ids = [item["id"] for item in approve_plan(recruiter, manager, base, "custom", rounds) if item["kind"] != "resume_screen"]
        for round_id, content in zip(ids, (KNOCKOUT, TAKE_HOME, SCORECARD)):
            publish_content(recruiter, manager, base, round_id, content)
        ada, _ = shortlisted(environment, recruiter, opening, base, "Ada Counted")
        assert usage(recruiter, base) == {"used": 0, "invited": 0, "limit": 10}            # screening is free

        access = link(recruiter, base, ada, ids[0])
        assert usage(recruiter, base)["invited"] == 0
        assert candidate.put(access + "/answers", headers=REQUEST, json={"answers": {"0": "yes", "1": 10}}).status_code == 200
        assert candidate.post(access + "/submit", headers=REQUEST).status_code == 200
        assert usage(recruiter, base)["used"] == 0
        assert decide(recruiter, base, ada, ids[0]).status_code in {200, 201, 409}          # a met rule may advance by itself

        access = link(recruiter, base, ada, ids[1])
        assert usage(recruiter, base) == {"used": 0, "invited": 1, "limit": 10}
        submit_take_home(candidate, access)
        assert usage(recruiter, base) == {"used": 1, "invited": 0, "limit": 10}

        with environment.db.connect(write=True) as connection:
            from interview_mvp import usage as counting
            counting.record(connection, opening["id"], ada)                                 # a second round
        assert usage(recruiter, base)["used"] == 1
        erase_candidate(environment.db, ada, "operator:test")
        assert usage(recruiter, base)["used"] == 1                                          # erasing a person keeps the count


def test_the_limit_stops_new_test_invitations_but_not_people_already_invited(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        round_id = approve_plan(recruiter, manager, base, "custom", [{"kind": "take_home", "name": "Case"}])[1]["id"]
        publish_content(recruiter, manager, base, round_id, TAKE_HOME)
        ada, bo = (shortlisted(environment, recruiter, opening, base, name)[0] for name in ("Ada First", "Bo Second"))
        limit(environment, opening["id"], 1)
        link(recruiter, base, ada, round_id)

        def invite_bo():
            return recruiter.post(base + f"/applications/{bo}/rounds/{round_id}/link", headers=REQUEST, json=REASON | {"replace": False})
        refused = invite_bo()
        assert refused.status_code == 409 and INVITE_ERROR in refused.json()["detail"]
        submit_take_home(candidate, link(recruiter, base, ada, round_id, replace=True))     # replaced, then finished at the limit
        assert invite_bo().status_code == 409
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE opening_offers SET free_candidates = 1 WHERE opening_id = ?", (opening["id"],))
        assert invite_bo().status_code == 201
        # Someone invited before the limit fell can still finish, and is counted.
        limit(environment, opening["id"], 0)
        submit_take_home(candidate, link(recruiter, base, bo, round_id, replace=True))
        assert usage(recruiter, base)["used"] == 2


def test_an_expired_unused_link_gives_its_place_back(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_with_policy(environment, recruiter, manager)
        round_id = approve_plan(recruiter, manager, base, "custom", [{"kind": "take_home", "name": "Case"}])[1]["id"]
        publish_content(recruiter, manager, base, round_id, TAKE_HOME)
        ada, bo = (shortlisted(environment, recruiter, opening, base, name)[0] for name in ("Ada Expires", "Bo Waits"))
        limit(environment, opening["id"], 1)
        link(recruiter, base, ada, round_id)
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE round_sessions SET expires_at = 1 WHERE application_id = ?", (ada,))
        link(recruiter, base, bo, round_id)
        assert usage(recruiter, base) == {"used": 0, "invited": 1, "limit": 1}


def test_the_limit_covers_voice_rounds(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        round_id = next(item["id"] for item in recruiter.get(base).json()["rounds"] if item["kind"] == "async_voice")
        publish_round(recruiter, manager, base, round_id)
        ada, bo = (shortlisted(environment, recruiter, opening, base, name) for name in ("Ada Voice", "Bo Voice"))
        limit(environment, opening["id"], 1)
        answer_round(environment, recruiter, candidate, [ada], [80])
        assert usage(recruiter, base) == {"used": 1, "invited": 0, "limit": 1}
        refused = recruiter.post(bo[1] + "/assessment/link", headers=REQUEST, json=REASON)
        assert refused.status_code == 409 and INVITE_ERROR in refused.json()["detail"]


def test_the_limit_covers_interviews_and_a_cancelled_booking_still_counts(environment):
    customer_company(environment)
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        round_id = approve_plan(recruiter, manager, base, "custom", [{"kind": "live_interview", "name": "Panel"}])[1]["id"]
        publish_content(recruiter, manager, base, round_id, SCORECARD)
        ada, bo = (shortlisted(environment, recruiter, opening, base, name)[0] for name in ("Ada Meets", "Bo Meets"))
        limit(environment, opening["id"], 1)
        slot = offer(manager, base, round_id)
        issued = recruiter.post(base + f"/applications/{ada}/rounds/{round_id}/booking-link", headers=REQUEST, json=REASON | {"replace": False})
        assert issued.status_code == 201, issued.text
        page = "/api" + issued.json()["path"]
        refused = recruiter.post(base + f"/applications/{bo}/rounds/{round_id}/booking-link", headers=REQUEST, json=REASON | {"replace": False})
        assert refused.status_code == 409 and INVITE_ERROR in refused.json()["detail"]
        assert candidate.post(page, headers=REQUEST, json={"slot_id": slot}).status_code == 200
        assert usage(recruiter, base)["used"] == 1
        assert candidate.post(page + "/cancel", headers=REQUEST).status_code == 200
        assert usage(recruiter, base)["used"] == 1


def test_a_second_opening_waits_for_an_offer_and_internal_openings_have_no_limit(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base = opening_with_policy(environment, recruiter, manager)
        assert recruiter.get(base).json()["usage"] is None                                  # the internal company
        customer_company(environment)
        assert recruiter.get(base).status_code == 404                                       # they moved; the opening did not

        first = recruiter.post("/api/openings", headers=REQUEST, json=REASON | {"title": "First"}).json()
        second = recruiter.post("/api/openings", headers=REQUEST, json=REASON | {"title": "Second"}).json()
        assert first["usage"]["limit"] == 10 and not first["usage"]["needs_offer"]
        assert second["usage"]["needs_offer"]

        opening, base = opening_with_policy(environment, recruiter, manager)
        round_id = approve_plan(recruiter, manager, base, "custom", [{"kind": "take_home", "name": "Case"}])[1]["id"]
        publish_content(recruiter, manager, base, round_id, TAKE_HOME)
        ada, _ = shortlisted(environment, recruiter, opening, base, "Ada Waits")            # preparing and screening still work
        refused = recruiter.post(base + f"/applications/{ada}/rounds/{round_id}/link", headers=REQUEST, json=REASON | {"replace": False})
        assert refused.status_code == 409 and "has no offer yet" in refused.json()["detail"]


@pytest.mark.sqlite_only
def test_a_version_20_database_keeps_working_and_brings_its_usage(tmp_path):
    path = tmp_path / "old.sqlite"
    migrations = sorted((ROOT / "backend/interview_mvp/migrations").glob("*.sql"))
    db = Database(path)
    for number, migration in enumerate(migrations[:20], start=1):
        db._apply(migration, number)
    auth = StaffAuth(db)
    actor = auth.create_account("legacy", PASSWORD)
    now = timestamp()
    with sqlite3.connect(path) as old:
        old.execute("INSERT INTO openings (id, title, state) VALUES ('o', 'Old role', 'active')")
        old.execute("INSERT INTO opening_staff VALUES ('o', ?, 'recruiter')", (actor,))
        old.execute("INSERT INTO hiring_plans (id, opening_id, revision, template_key, created_by, created_at, justification) VALUES ('p', 'o', 1, 'custom', ?, ?, 'x')", (actor, now))
        for position, kind in enumerate(("knockout", "take_home"), start=2):
            old.execute("INSERT INTO hiring_rounds (id, plan_id, position, kind, name, decided_by) VALUES (?, 'p', ?, ?, ?, 'recruiter')", (kind, position, kind, kind))
            old.execute("INSERT INTO round_content (id, round_id, revision, content, created_by, created_at) VALUES (?, ?, 1, '{}', ?, ?)", (kind, kind, actor, now))
        for person, kinds in (("ada", ("knockout", "take_home")), ("bo", ("knockout",)), ("cy", ())):
            old.execute("INSERT INTO applications (id, opening_id, name) VALUES (?, 'o', ?)", (person, person))
            for kind in kinds:
                old.execute("""INSERT INTO round_sessions (id, round_id, content_id, application_id, token_digest, expires_at, created_at, submitted_at)
                               VALUES (?, ?, ?, ?, ?, 1, ?, ?)""", (person + kind, kind, kind, person, person + kind, now, now))
        # Booked and later cancelled: only the history still shows it.
        old.execute("""INSERT INTO audit_events (opening_id, application_id, actor, action, occurred_at, justification, previous_value, updated_value)
                       VALUES ('o', 'cy', 'candidate:booking', 'schedule.booked', ?, 'x', 'null', 'null')""", (now,))
    db.migrate()
    assert auth.sign_in("legacy", PASSWORD)
    with db.connect(write=True) as connection:
        assert {row[0] for row in connection.execute("SELECT application_id FROM assessed_candidates")} == {"ada", "cy"}
        from interview_mvp.workflow import opening_for
        assert opening_for(connection, "o", actor)["customer_id"] == "internal"
        assert not connection.foreign_key_violations()


def test_the_change_log_table_is_append_only(environment):
    with environment.db.connect(write=True) as connection:
        connection.execute("""INSERT INTO customer_events (customer_id, actor, action, summary, justification, previous_value, updated_value, occurred_at)
                              VALUES ('internal', ?, 'a', 's', 'j', 'null', 'null', ?)""", (environment.ids["recruiter"], timestamp()))
    for statement in ("UPDATE customer_events SET summary = 'other'", "DELETE FROM customer_events"):
        with pytest.raises(INTEGRITY_ERRORS), environment.db.connect(write=True) as connection:
            connection.execute(statement)
