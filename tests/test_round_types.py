"""Flexible workflow, phase B: knock-out questions, written tests, take-home assignments, manual steps and scorecards."""


from fastapi.testclient import TestClient

from interview_mvp.database import INTEGRITY_ERRORS
from interview_mvp.privacy import erase_candidate
from test_hiring_plans import approve_plan, shortlisted, where
from test_m1 import REASON, REQUEST, environment
from test_m4 import opening_with_policy

KNOCKOUT = {"questions": [{"text": "Will you graduate in 2027?", "type": "yes_no", "required": "yes"},
                          {"text": "Notice period in days", "type": "number", "maximum": 30}], "access_days": 7}
TEST = {"questions": [{"type": "choice", "text": "2 + 2?", "options": ["3", "4"], "correct": 1},
                      {"type": "choice", "text": "Capital of France?", "options": ["Paris", "Rome", "Oslo"], "correct": 0},
                      {"type": "short", "text": "Explain a queue.", "rubric": "First in, first out", "points": 4}],
        "time_limit_minutes": 20, "pass_mark": 60, "access_days": 7}
TAKE_HOME = {"brief": "Plan a campus hiring drive.", "rubric": "Clarity and realism", "allow_upload": True, "due_days": 5}
SCORECARD = {"focus_areas": ["Problem solving", "Communication"], "duration_minutes": 45}
ROUNDS = [{"kind": "knockout", "name": "Eligibility", "decided_by": "recruiter"},
          {"kind": "written_test", "name": "Aptitude test"},
          {"kind": "take_home", "name": "Case assignment"},
          {"kind": "manual_step", "name": "Reference check", "decided_by": "recruiter"},
          {"kind": "live_interview", "name": "Panel interview"}]


def publish_content(recruiter, manager, base, round_id, content):
    draft = recruiter.post(base + f"/rounds/{round_id}/content/drafts", headers=REQUEST, json=REASON | {"content": content, "expected_id": None})
    assert draft.status_code == 201, draft.text
    content_id = draft.json()["latest"]["id"]
    assert recruiter.post(base + f"/rounds/{round_id}/content/{content_id}/publish", headers=REQUEST, json=REASON).status_code == 404
    published = manager.post(base + f"/rounds/{round_id}/content/{content_id}/publish", headers=REQUEST, json=REASON)
    assert published.status_code == 200, published.text
    return published.json()


def link(recruiter, base, application_id, round_id, replace=False):
    issued = recruiter.post(base + f"/applications/{application_id}/rounds/{round_id}/link", headers=REQUEST, json=REASON | {"replace": replace})
    assert issued.status_code == 201, issued.text
    return "/api" + issued.json()["path"]


def participant(client, base, round_id, application_id):
    work = client.get(base + f"/rounds/{round_id}/work").json()
    return next(item for item in work["participants"] if item["application_id"] == application_id)


def decide(client, base, application_id, round_id, outcome="advance", **extra):
    return client.post(base + f"/applications/{application_id}/rounds/{round_id}/decision", headers=REQUEST,
                       json=REASON | {"outcome": outcome} | extra)


def test_candidates_move_through_every_new_round_type(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            TestClient(environment.app, base_url="https://testserver") as candidate:
        opening, base = opening_with_policy(environment, recruiter, manager)
        templates = {item["key"]: item for item in recruiter.get(base + "/plan").json()["templates"]}
        assert [item["kind"] for item in templates["campus"]["rounds"]] == ["knockout", "written_test", "async_voice", "live_interview"]
        rounds = approve_plan(recruiter, manager, base, "custom", ROUNDS)
        knockout, written, take_home, manual, panel = (item["id"] for item in rounds[1:])
        ada, bo, cy = (shortlisted(environment, recruiter, opening, base, name)[0] for name in ("Ada Meets", "Bo Misses", "Cy Misses"))

        # Content is validated, drafted by either role and published by the hiring manager.
        for wrong in ({"questions": [{"text": "Q", "type": "yes_no"}]}, {"questions": [{"text": "Q", "type": "number"}]},
                      {"questions": [{"text": "Q", "type": "yes_no", "required": "yes"}], "extra": 1}):
            assert recruiter.post(base + f"/rounds/{knockout}/content/drafts", headers=REQUEST,
                                  json=REASON | {"content": wrong, "expected_id": None}).status_code == 422
        assert recruiter.post(base + f"/applications/{ada}/rounds/{knockout}/link", headers=REQUEST, json=REASON | {"replace": False}).status_code == 409
        publish_content(recruiter, manager, base, knockout, KNOCKOUT)
        assert manager.post(base + f"/applications/{ada}/rounds/{knockout}/link", headers=REQUEST, json=REASON | {"replace": False}).status_code == 404

        # Knock-out: meeting every rule moves the candidate on; missing one waits for a person.
        access = {name: link(recruiter, base, application, knockout) for name, application in (("ada", ada), ("bo", bo), ("cy", cy))}
        assert recruiter.post(base + "/plan/drafts", headers=REQUEST, json=REASON | {"template": "generalist"}).status_code == 201
        draft_id = recruiter.get(base + "/plan").json()["draft"]["id"]
        assert manager.post(base + f"/plan/{draft_id}/approve", headers=REQUEST, json=REASON).status_code == 409
        page = candidate.get(access["ada"]).json()
        assert page["kind"] == "knockout" and "required" not in str(page["content"]) and "maximum" not in str(page["content"])
        assert candidate.get("/api/round/not-a-real-link").status_code == 404
        assert candidate.post(access["ada"] + "/submit", headers=REQUEST).status_code == 409
        assert candidate.put(access["ada"] + "/answers", headers=REQUEST, json={"answers": {"0": "maybe"}}).status_code == 422
        assert candidate.put(access["ada"] + "/answers", headers=REQUEST, json={"answers": {"7": "yes"}}).status_code == 422
        for name, answers in (("ada", {"0": "yes", "1": 15}), ("bo", {"0": "yes", "1": 60}), ("cy", {"0": "no", "1": 0})):
            assert candidate.put(access[name] + "/answers", headers=REQUEST, json={"answers": answers}).status_code == 200
            assert candidate.post(access[name] + "/submit", headers=REQUEST).status_code == 200
        assert candidate.post(access["ada"] + "/submit", headers=REQUEST).status_code == 200
        assert recruiter.post(base + f"/applications/{ada}/rounds/{knockout}/link", headers=REQUEST, json=REASON | {"replace": True}).status_code == 409
        assert where(recruiter, base, ada)[0][1:3] == [("Eligibility", "passed"), ("Aptitude test", "current")]
        assert where(recruiter, base, bo)[0][1] == ("Eligibility", "current")
        assert decide(manager, base, bo, knockout).status_code == 404  # this round is decided by the recruiter
        assert decide(recruiter, base, bo, knockout).status_code == 200
        assert decide(recruiter, base, cy, knockout, "reject").status_code == 200
        assert where(recruiter, base, cy)[1] == "rejected"

        # Written test: questions stay hidden until the timer starts; choices are marked automatically, short answers by a person.
        publish_content(recruiter, manager, base, written, TEST)
        test_access = {"ada": link(recruiter, base, ada, written), "bo": link(recruiter, base, bo, written)}
        before = candidate.get(test_access["ada"]).json()
        assert before["content"] == {"time_limit_minutes": 20, "question_count": 3} and before["deadline"] is None
        assert candidate.put(test_access["ada"] + "/answers", headers=REQUEST, json={"answers": {"0": 1}}).status_code == 409
        started = candidate.post(test_access["ada"] + "/start", headers=REQUEST).json()
        assert "correct" not in str(started["content"]) and "rubric" not in str(started["content"])
        assert started["deadline"] > started["now"]
        assert candidate.put(test_access["ada"] + "/answers", headers=REQUEST, json={"answers": {"0": 5}}).status_code == 422
        assert candidate.put(test_access["ada"] + "/answers", headers=REQUEST,
                             json={"answers": {"0": 1, "1": 0, "2": "FIFO: the first item added is the first removed."}}).status_code == 200
        assert candidate.post(test_access["ada"] + "/submit", headers=REQUEST).status_code == 200
        ada_test = participant(manager, base, written, ada)["session"]
        assert ada_test["auto_score"] == 33.33 and ada_test["needs_marking"] and ada_test["score"] is None
        marks = base + "/round-sessions/" + ada_test["id"] + "/marks"
        assert recruiter.post(marks, headers=REQUEST, json=REASON | {"marks": {"2": 4}}).status_code == 404
        for wrong in ({"marks": {"2": 5}}, {"marks": {}}, {"score": 80}, {"marks": {"2": 4}, "score": 10}):
            assert manager.post(marks, headers=REQUEST, json=REASON | wrong).status_code == 422
        assert manager.post(marks, headers=REQUEST, json=REASON | {"marks": {"2": 2}}).status_code == 200
        ada_test = participant(manager, base, written, ada)["session"]
        assert ada_test["score"] == 66.67 and ada_test["meets_pass_mark"] and not ada_test["needs_marking"]
        # Bo's time runs out without submitting: the answers saved in time are kept and marked.
        candidate.post(test_access["bo"] + "/start", headers=REQUEST)
        assert candidate.put(test_access["bo"] + "/answers", headers=REQUEST, json={"answers": {"0": 1}}).status_code == 200
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE round_sessions SET started_epoch = started_epoch - 3600 WHERE round_id = ? AND application_id = ?", (written, bo))
        assert candidate.put(test_access["bo"] + "/answers", headers=REQUEST, json={"answers": {"0": 1, "1": 0}}).status_code == 409
        bo_test = participant(manager, base, written, bo)["session"]
        assert bo_test["timed_out"] and bo_test["auto_score"] == 16.67 and bo_test["needs_marking"]
        assert manager.post(base + "/round-sessions/" + bo_test["id"] + "/marks", headers=REQUEST, json=REASON | {"marks": {"2": 0}}).status_code == 200
        assert participant(manager, base, written, bo)["session"]["meets_pass_mark"] is False
        assert decide(manager, base, ada, written).status_code == 200
        assert decide(manager, base, bo, written, "reject").status_code == 200

        # Take-home: notes, a link and a PDF; a person scores it against the rubric.
        publish_content(recruiter, manager, base, take_home, TAKE_HOME)
        home = link(recruiter, base, ada, take_home)
        assert candidate.post(home + "/submit", headers=REQUEST).status_code == 409
        assert candidate.put(home + "/answers", headers=REQUEST, json={"answers": {"link": "http://example.com"}}).status_code == 422
        assert candidate.put(home + "/upload", headers=REQUEST | {"X-Filename": "plan.pdf"}, content=b"not a pdf").status_code == 422
        uploaded = candidate.put(home + "/upload", headers=REQUEST | {"X-Filename": "my%20plan.pdf"}, content=b"%PDF-1.4 synthetic plan")
        assert uploaded.status_code == 200 and uploaded.json()["upload_name"] == "my plan.pdf"
        assert candidate.put(home + "/answers", headers=REQUEST, json={"answers": {"notes": "Three phases.", "link": "https://example.com/plan"}}).status_code == 200
        assert candidate.post(home + "/submit", headers=REQUEST).status_code == 200
        work = participant(manager, base, take_home, ada)["session"]
        assert work["needs_marking"] and work["answers"]["link"] == "https://example.com/plan"
        download = recruiter.get(base + "/round-sessions/" + work["id"] + "/upload")
        assert download.status_code == 200 and download.content == b"%PDF-1.4 synthetic plan"
        assert manager.post(base + "/round-sessions/" + work["id"] + "/marks", headers=REQUEST, json=REASON | {"score": 101}).status_code == 422
        assert manager.post(base + "/round-sessions/" + work["id"] + "/marks", headers=REQUEST, json=REASON | {"score": 78}).status_code == 200
        assert participant(manager, base, take_home, ada)["session"]["score"] == 78
        assert decide(manager, base, ada, take_home).status_code == 200

        # Manual step and a live interview with a scorecard.
        publish_content(recruiter, manager, base, manual, {"instructions": "Call two references."})
        assert decide(recruiter, base, ada, manual).status_code == 200
        assert decide(manager, base, ada, panel, scorecard={"Problem solving": 4}).status_code == 422  # no scorecard published
        publish_content(recruiter, manager, base, panel, SCORECARD)
        assert decide(manager, base, ada, panel).status_code == 422
        assert decide(manager, base, ada, panel, scorecard={"Problem solving": 4}).status_code == 422
        assert decide(manager, base, ada, panel, scorecard={"Problem solving": 4, "Communication": 6}).status_code == 422
        assert decide(manager, base, ada, panel, scorecard={"Problem solving": 4, "Communication": 5}).status_code == 200
        assert participant(manager, base, panel, ada)["decision"]["scorecard"] == {"Problem solving": 4, "Communication": 5}
        assert where(recruiter, base, ada)[1] == "ready_for_final_review"
        assert candidate.get(home).json()["submitted_at"]

        with environment.db.connect(write=True) as connection:
            actions = [row[0] for row in connection.execute("SELECT action FROM audit_events WHERE action LIKE 'round.%'")]
        assert {"round.content_drafted", "round.content_published", "round.link_issued", "round.started", "round.submitted",
                "round.file_uploaded", "round.marked", "round.decided"} <= set(actions)

        # Erasing a candidate removes their round work.
        erase_candidate(environment.db, ada, "operator")
        with environment.db.connect(write=True) as connection:
            assert connection.execute("SELECT count(*) FROM round_sessions WHERE application_id = ?", (ada,)).fetchone()[0] == 0
            assert connection.execute("SELECT count(*) FROM round_reviews").fetchone()[0] == 1  # Bo's written test only
            assert connection.execute("SELECT count(*) FROM round_decisions WHERE application_id = ?", (ada,)).fetchone()[0] == 0


def test_round_content_drafts_are_versioned_and_published_content_is_locked(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        _, base = opening_with_policy(environment, recruiter, manager)
        rounds = approve_plan(recruiter, manager, base, "custom", [{"kind": "take_home", "name": "Case"}, {"kind": "live_interview", "name": "Final"}])
        case = rounds[1]["id"]
        assert recruiter.get(base + f"/rounds/{rounds[0]['id']}/work").status_code == 404  # the resume screen has no content
        first = publish_content(recruiter, manager, base, case, TAKE_HOME)
        stale = recruiter.post(base + f"/rounds/{case}/content/drafts", headers=REQUEST, json=REASON | {"content": TAKE_HOME, "expected_id": None})
        assert stale.status_code == 409
        second = recruiter.post(base + f"/rounds/{case}/content/drafts", headers=REQUEST,
                                json=REASON | {"content": TAKE_HOME | {"due_days": 3}, "expected_id": first["latest"]["id"]}).json()
        assert second["latest"]["revision"] == 2 and second["published"]["revision"] == 1
        assert manager.post(base + f"/rounds/{case}/content/{first['latest']['id']}/publish", headers=REQUEST, json=REASON).status_code == 409
        with environment.db.connect(write=True) as connection:
            try:
                connection.execute("UPDATE round_content SET content = '{}' WHERE id = ?", (first["latest"]["id"],))
                raise AssertionError("published content was edited")
            except INTEGRITY_ERRORS as error:
                assert "immutable" in str(error)
