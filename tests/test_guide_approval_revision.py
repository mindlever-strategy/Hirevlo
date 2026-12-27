"""Integration tests for evidence guide approval and revision (Requirements 2.2, 2.3, 2.5)."""
from test_m1 import VALID_PROFILE, active_opening, application, environment  # noqa: F401
from test_m2 import approve, create_draft, get_draft, ready_candidate, save_draft, screen
from interview_mvp.worker import Worker, WorkResult

GUIDE = [{
    "criterion_id": "mandatory-1",
    "label": "Python",
    "equivalents": ["scripting in Python 3", "built services in Python"],
    "prompt": "Which Python projects did you build on your own, and for how long?",
}]
GUIDED = VALID_PROFILE | {"evidence_guide": GUIDE}


def test_ac_2_2_and_2_3_approval_stores_guide_and_approved_guide_is_immutable(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        response = recruiter.post("/api/openings", json={"justification": "Guide fixture", "title": "Guided role"},
                                  headers=__import__("test_m1").REQUEST)
        opening = response.json()
        environment.workflow.grant_role(opening["id"], "manager", "hiring_manager", "Assigned hiring manager")
        base = "/api/openings/" + opening["id"]

        draft = create_draft(recruiter, base, profile=GUIDED)
        assert draft["profile"]["evidence_guide"][0]["equivalents"] == GUIDE[0]["equivalents"]
        assert draft["approval_issues"] == []

        assert approve(manager, base, opening, draft).status_code == 200
        stored = get_draft(manager, base, draft["id"])
        assert stored["approved_at"] is not None
        assert stored["profile"]["evidence_guide"] == [
            {"criterion_id": "mandatory-1", "label": "Python", "equivalents": GUIDE[0]["equivalents"],
             "prompt": GUIDE[0]["prompt"]}]

        edited = GUIDED | {"evidence_guide": [GUIDE[0] | {"equivalents": ["changed"]}]}
        assert save_draft(manager, base, stored, edited).status_code == 409
        assert get_draft(manager, base, draft["id"])["profile"]["evidence_guide"][0]["equivalents"] == GUIDE[0]["equivalents"]


def test_ac_2_4_and_2_5_revision_copies_guide_and_approval_flags_rescreening(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = active_opening(environment, recruiter, manager, "Guide revision")
        first = create_draft(manager, base, profile=GUIDED)
        # Approve the guided version as the active one, then screen a candidate under it.
        current = recruiter.get(base).json()
        assert approve(manager, base, current, first).status_code == 200
        candidate = ready_candidate(environment, recruiter, base, "Reviewed under guide")
        assert screen(recruiter, base, candidate, first["id"]).status_code == 202
        assert Worker(environment.db, {"screen_candidate": lambda _: WorkResult("screening_review")}).run_once()
        reviewed = recruiter.get(base + "/applications/" + candidate["id"]).json()
        assert reviewed["stage"] == "screening_review" and reviewed["rescreen_required"] == 0

        # A revision starts as a copy of the active profile, guide included.
        active = get_draft(manager, base, first["id"])
        revision = create_draft(manager, base, profile=active["profile"])
        assert revision["profile"]["evidence_guide"] == active["profile"]["evidence_guide"]

        wording = GUIDE[0] | {"equivalents": GUIDE[0]["equivalents"] + ["Python automation"]}
        updated = save_draft(manager, base, revision, active["profile"] | {"evidence_guide": [wording]})
        assert updated.status_code == 200, updated.text
        revision = get_draft(manager, base, revision["id"])
        current = recruiter.get(base).json()
        assert approve(manager, base, current, revision).status_code == 200

        assert get_draft(manager, base, first["id"])["profile"]["evidence_guide"][0]["equivalents"] == GUIDE[0]["equivalents"]
        flagged = recruiter.get(base + "/applications/" + candidate["id"]).json()
        assert flagged["rescreen_required"] == 1
        assert screen(recruiter, base, flagged, first["id"]).status_code == 409
        assert screen(recruiter, base, flagged, revision["id"]).status_code == 202
