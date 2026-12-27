"""Evidence guide drafting: a bad entry never discards the draft, and the manager can edit the guide."""

from interview_mvp.agents.job_setup import JobSetup, filtered_guide
from interview_mvp.profile_schema import JobProfile
from test_approvals import approve, look, only, people  # noqa: F401
from test_m1 import environment  # noqa: F401
from test_m2 import get_draft, save_draft
from test_opening_agents import SETUP, agents_on, drafted, drain, run  # noqa: F401

GOOD = {"criterion_id": "mandatory-1", "label": "Python", "equivalents": ["Django services", "backend scripting"],
        "prompt": "Which Python services did you build on your own, and for how long?"}
BAD = {"criterion_id": "competency-2", "label": "Operations", "equivalents": ["on call"],
       "prompt": "How old are you, and what is your religion?"}


def test_invalid_entry_is_left_empty_and_the_rest_of_the_draft_stands(people):  # noqa: F811
    environment, recruiter, manager = people
    opening, base, generated, setup = drafted(environment, recruiter)
    look(environment, opening, job_setup="propose")
    _, worker = run(environment, setup | {"evidence_guide": [GOOD, BAD]})
    drain(worker)
    item = only(manager, "job.criteria")
    guide = item["payload"]["profile"]["evidence_guide"]
    assert [entry["criterion_id"] for entry in guide] == ["mandatory-1"] and guide[0]["prompt"] == GOOD["prompt"]
    assert any("Evidence guide for Operations left empty" in line["rationale"] for line in item["evidence"])
    assert item["payload"]["profile"]["mandatory"] == ["Python"] and "needs_attention" in {flag["id"] for flag in item["flags"]}


def test_a_draft_with_only_unusable_entries_still_reaches_the_manager(people):  # noqa: F811
    environment, recruiter, manager = people
    opening, base, generated, setup = drafted(environment, recruiter)
    look(environment, opening, job_setup="propose")
    junk = [BAD, {"criterion_id": "mandatory-9", "label": "Nothing", "equivalents": [], "prompt": ""}, "not an entry"]
    _, worker = run(environment, setup | {"evidence_guide": junk})
    drain(worker)
    item = only(manager, "job.criteria")
    assert item["payload"]["profile"]["evidence_guide"] == []
    notes = " ".join(line["rationale"] for line in item["evidence"])
    assert "Operations left empty" in notes and "Nothing left out" in notes


def test_filtered_guide_drops_a_second_entry_for_the_same_criterion():
    setup = JobSetup.model_validate(SETUP | {"plan_template": "engineer", "evidence_guide": [GOOD, GOOD | {"prompt": "Where did you use Python?"}]})
    kept, notes = filtered_guide(setup)
    assert [entry.prompt for entry in kept] == [GOOD["prompt"]] and notes == []


def test_the_manager_can_add_edit_and_remove_wordings_and_prompts(people):  # noqa: F811
    environment, recruiter, manager = people
    opening, base, generated, setup = drafted(environment, recruiter)
    look(environment, opening, job_setup="propose")
    _, worker = run(environment, setup | {"evidence_guide": [GOOD]})
    drain(worker)
    assert approve(manager, only(manager, "job.criteria"), changes={"as_draft": True}, justification="To edit").status_code == 200
    draft = get_draft(recruiter, base, generated["id"])
    profile = draft["profile"]
    assert profile["evidence_guide"] == [GOOD]

    # add a second entry, edit the wordings and the prompt of the first
    edited = GOOD | {"equivalents": ["backend scripting", "automation in Python"], "prompt": "Which Python tools did you write at work?"}
    added = {"criterion_id": "competency-2", "label": "Operations", "equivalents": ["on call"], "prompt": "Which services did you run in production?"}
    assert save_draft(recruiter, base, draft, profile | {"evidence_guide": [edited, added]}).status_code == 200
    draft = get_draft(recruiter, base, generated["id"])
    assert draft["profile"]["evidence_guide"] == [edited, added]
    assert not any("guide" in issue.lower() or "prompt" in issue.lower() for issue in draft["approval_issues"])

    # an invalid prompt is reported, and removing the entry clears the problem
    broken = added | {"prompt": "Tell me about your religion?"}
    assert save_draft(recruiter, base, draft, draft["profile"] | {"evidence_guide": [edited, broken]}).status_code == 200
    draft = get_draft(recruiter, base, generated["id"])
    assert JobProfile.model_validate(draft["profile"]).evidence_guide[1].prompt == broken["prompt"]
    assert any("religion" in issue for issue in draft["approval_issues"])
    assert save_draft(recruiter, base, draft, draft["profile"] | {"evidence_guide": [edited]}).status_code == 200
    draft = get_draft(recruiter, base, generated["id"])
    assert draft["profile"]["evidence_guide"] == [edited] and not any("religion" in issue for issue in draft["approval_issues"])
