import json

import pytest

from interview_mvp.profile_schema import ScreeningPolicy
from interview_mvp.screening import run_screening
from interview_mvp.screening_model import model_evaluator
from interview_mvp.screening_rules import (Criterion, Evaluation, FindingSet, ScreeningEvidence, ScreeningFailure,
                                          local_evaluate, scored_result)
from interview_mvp.worker import Worker, WorkResult
from test_m1 import REQUEST, REASON, VALID_PROFILE, environment
from test_m2 import approve, create_draft, opening_fixture, screen
from test_m3 import batch, docx, parser_worker, process_all, profile


SCREENING_PROFILE = VALID_PROFILE | {
    "mandatory": ["Kubernetes"],
    "preferred": ["Terraform"],
    "competencies": [
        {"name": "Python", "evidence": "Python", "weight": 80},
        {"name": "CI", "evidence": "automated CI pipeline", "weight": 20},
    ],
    "screening_policy": {"shortlist_min_score": 75, "minimum_coverage": 80, "reject_on_mandatory_gap": True},
}


def opening_with_policy(environment, recruiter, manager, policy=None, *, verified_access=False):
    opening, base = opening_fixture(environment, recruiter)
    if not verified_access:
        # Earlier milestone fixtures exercise grandfathered link-only openings.
        with environment.db.connect(write=True) as connection:
            connection.execute("UPDATE openings SET candidate_access_mode = 'link' WHERE id = ?", (opening["id"],))
    content = dict(SCREENING_PROFILE)
    if policy is not None:
        content |= {"screening_policy": policy}
    draft = create_draft(recruiter, base, profile=content)
    accepted = approve(manager, base, opening, draft)
    assert accepted.status_code == 200, accepted.text
    return accepted.json(), base


def verified_application(environment, recruiter, base, name, skills, *, extra=""):
    address = name.lower().replace(" ", ".") + "@example.test"
    lines = [name, address, "Experience", "Engineer | Jan 2021 to Jan 2023",
             "Skills: " + skills, "Projects", "Built an automated CI pipeline"]
    if extra:
        lines.append(extra)
    item = batch(recruiter, base, [(name + ".docx", docx(*lines))])["files"][0]
    process_all(parser_worker(environment))
    url = base + "/applications/" + item["application_id"]
    application = recruiter.get(url).json()
    revision = profile(recruiter, base, item).json()["current"]
    verified = recruiter.put(url + "/resume-profile", headers=REQUEST, json=REASON | {
        "version": application["version"], "revision": revision["revision"],
        "values": revision["profile"]["values"], "verify": True, "acknowledge_unknowns": True,
    })
    assert verified.status_code == 200 and verified.json()["current"]["verified_at"], verified.text
    return recruiter.get(url).json(), url


def worker(environment, evaluator=local_evaluate):
    return Worker(environment.db, {"screen_candidate": lambda work: WorkResult(
        "screening_review", screening_result=run_screening(environment.db, work, evaluator),
    )})


def review(recruiter, url):
    return recruiter.get(url + "/screening").json()


def decide(client, url, candidate, result, action, disposition=None, reason="Review of cited candidate evidence"):
    return client.post(url + "/screening/decision", headers=REQUEST, json={
        "version": candidate["version"], "result_id": result, "action": action,
        "disposition": disposition, "justification": reason,
    })


@pytest.mark.parametrize(("name", "skills", "extra", "expected", "mandatory", "score", "coverage"), [
    ("Ria Patel", "Python, Kubernetes, Terraform", "Age: 27", "shortlist", "met", 100.0, 100.0),
    ("Taylor Chen", "Python, Kubernetes, Terraform", "Age: 52", "shortlist", "met", 100.0, 100.0),
    ("Avery Stone", "Python, Terraform", "", "manual_review", "insufficient_evidence", 100.0, 100.0),
    ("Jordan Smith", "Python, Terraform, No Kubernetes experience", "", "reject", "demonstrated_gap", 100.0, 100.0),
    ("Drew Hart", "Kubernetes, Terraform", "", "manual_review", "met", 20.0, 20.0),
])
def test_ac_4_1_and_4_4_labeled_evidence_and_expected_disposition(
    environment, name, skills, extra, expected, mandatory, score, coverage,
):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_with_policy(environment, recruiter, manager)
        candidate, url = verified_application(environment, recruiter, base, name, skills, extra=extra)
        queued = screen(recruiter, base, candidate, opening["active_criteria_id"])
        assert queued.status_code == 202, queued.text
        assert worker(environment).run_once()
        result = review(recruiter, url)["result"]
        payload = result["result"]
        assert (result["recommendation"], result["score"], result["coverage"]) == (expected, score, coverage)
        assert payload["approved_policy"]
        criteria = {item["id"]: item for item in payload["criteria"]}
        mandatory_finding = next(item for item in payload["findings"] if item["criterion_id"] == "mandatory-1")
        assert mandatory_finding["outcome"] == mandatory
        assert criteria["mandatory-1"]["label"] == "Kubernetes"
        refs = {item["id"]: item for item in payload["evidence"]}
        assert all(ref in refs for finding in payload["findings"] for ref in finding["evidence_ids"])
        assert all((item["document_id"] == candidate["documents"][0]["id"] and item["location"].startswith("Paragraph"))
                   or (item["document_id"] is None and item["location"].startswith("Verified profile revision"))
                   for item in refs.values())
        assert name not in json.dumps(payload)
        assert "Age:" not in json.dumps(payload)
        if mandatory == "demonstrated_gap":
            assert "No Kubernetes experience" in refs[mandatory_finding["evidence_ids"][0]]["excerpt"]
        if mandatory == "insufficient_evidence":
            assert not mandatory_finding["evidence_ids"]
        assert recruiter.get(base + "/screening").json()[0]["recommendation"] == expected
        with environment.db.connect() as connection:
            assert connection.execute("SELECT count(*) FROM decisions").fetchone()[0] == 0
            assert connection.execute("SELECT count(*) FROM communications").fetchone()[0] == 0


def test_ac_4_1_approved_policy_can_require_manual_review_of_explicit_gap(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_with_policy(environment, recruiter, manager, {
            "shortlist_min_score": 75, "minimum_coverage": 80, "reject_on_mandatory_gap": False,
        })
        candidate, url = verified_application(environment, recruiter, base, "Casey Wren",
                                               "Python, No Kubernetes experience")
        assert screen(recruiter, base, candidate, opening["active_criteria_id"]).status_code == 202
        assert worker(environment).run_once()
        result = review(recruiter, url)["result"]["result"]
        assert result["recommendation"] == "manual_review"
        assert result["findings"][0]["outcome"] == "demonstrated_gap"


def test_ac_4_2_scores_and_coverage_are_deterministic():
    criteria = [
        Criterion(id="a", kind="competency", label="Python", weight=60),
        Criterion(id="b", kind="competency", label="Terraform", weight=25),
        Criterion(id="c", kind="competency", label="SQL", weight=15),
    ]
    sources = [ScreeningEvidence(id="e1", field="skills", location="Page 1", excerpt="Built Python and Terraform tools")]
    supplied = FindingSet.model_validate({"findings": [
        {"criterion_id": "a", "evidence_ids": ["e1"], "outcome": "met", "rationale": "Evidence provided"},
        {"criterion_id": "b", "evidence_ids": ["e1"], "outcome": "partially_met", "rationale": "Limited scope"},
        {"criterion_id": "c", "evidence_ids": [], "outcome": "insufficient_evidence", "rationale": "No evidence"},
    ]})
    first = scored_result(criteria, sources, Evaluation(supplied, "fixture"), ScreeningPolicy(), approved_policy=True)
    reversed_findings = FindingSet(findings=list(reversed(supplied.findings)))
    second = scored_result(criteria, sources, Evaluation(reversed_findings, "fixture"), ScreeningPolicy(), approved_policy=True)
    assert first.model_dump() == second.model_dump()
    assert (first.score, first.coverage) == (72.5, 85.0)          # the unanswered 15% adds nothing


def test_negative_evidence_cannot_cross_into_an_adjacent_skill():
    criteria = [Criterion(id="mandatory-1", kind="mandatory", label="Kubernetes")]
    evidence = [ScreeningEvidence(id="e1", field="skills", location="Page 1",
                                  excerpt="No Docker experience, Kubernetes experience")]
    assert local_evaluate(criteria, evidence).findings.findings[0].outcome == "met"


@pytest.mark.parametrize(("failure", "message"), [("malformed", "malformed"), ("citation", "invalid evidence reference")])
def test_ac_4_2_model_errors_leave_recoverable_review_item(environment, failure, message):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_with_policy(environment, recruiter, manager)
        candidate, url = verified_application(environment, recruiter, base, "Recovery Candidate", "Python, Kubernetes")
        task = screen(recruiter, base, candidate, opening["active_criteria_id"]).json()

        def converse(**kwargs):
            sent = json.loads(kwargs["messages"][0]["content"][0]["text"])
            assert "Recovery Candidate" not in json.dumps(sent)
            assert "example.test" not in json.dumps(sent)
            data = {"findings": [
                {"criterion_id": item["id"], "outcome": "met", "evidence_ids": ["forged-id"], "rationale": "Invented"}
                for item in sent["criteria"]
            ]}
            content = json.dumps(data) if failure == "citation" else "not structured JSON"
            return {"stopReason": "end_turn", "output": {"message": {"content": [{"text": content}]}}}

        assert worker(environment, model_evaluator(converse, "fixture-model")).run_once()
        state = recruiter.get(base + "/screening").json()[0]
        assert state["task_status"] == "failed"
        assert message in state["last_error"]
        assert review(recruiter, url)["result"] is None
        assert recruiter.get(url).json()["stage"] == "ready_to_screen"
        retried = recruiter.post(base + "/tasks/" + task["id"] + "/retry", json=REASON, headers=REQUEST)
        assert retried.status_code == 200, retried.text
        assert worker(environment).run_once()
        result = review(recruiter, url)["result"]
        assert result["task_id"] == task["id"]
        assert result["recommendation"] == "shortlist"


def test_asking_again_after_a_failed_screening_runs_it_again(environment):
    def broken(criteria, evidence):
        raise ScreeningFailure("The screening model returned malformed findings.")

    with environment.client("recruiter") as recruiter, environment.client("manager") as manager:
        opening, base = opening_with_policy(environment, recruiter, manager)
        application, url = verified_application(environment, recruiter, base, "Ria Patel", "Python, Kubernetes")
        request = REASON | {"criteria_id": opening["active_criteria_id"], "version": application["version"]}
        first = recruiter.post(url + "/screening", headers=REQUEST, json=request).json()
        runner = worker(environment, broken)
        while runner.run_once():
            pass
        assert recruiter.get(url).json()["stage"] == "ready_to_screen"
        again = recruiter.post(url + "/screening", headers=REQUEST, json=request)
        assert again.status_code == 202 and (again.json()["id"], again.json()["status"]) == (first["id"], "queued")
        assert recruiter.post(url + "/screening", headers=REQUEST, json=request).json()["status"] == "queued"      # a double click adds nothing
        assert worker(environment).run_once()
        assert recruiter.get(url).json()["stage"] == "screening_review"


def test_ac_4_3_recruiter_actions_roles_stale_and_no_notifications(environment):
    with environment.client("recruiter") as recruiter, environment.client("manager") as manager, \
            environment.client("outsider") as outsider:
        opening, base = opening_with_policy(environment, recruiter, manager)
        cases = [
            ("Approve Candidate", "Python, Kubernetes"),
            ("Clarify Candidate", "Python"),
            ("Override Candidate", "Python, No Kubernetes experience"),
            ("Stale Candidate", "Python, Kubernetes"),
        ]
        outputs = []
        for name, skills in cases:
            candidate, url = verified_application(environment, recruiter, base, name, skills)
            assert screen(recruiter, base, candidate, opening["active_criteria_id"]).status_code == 202
            assert worker(environment).run_once()
            outputs.append((recruiter.get(url).json(), url, review(recruiter, url)["result"]))
        approved, url, approved_result = outputs[0]
        assert decide(outsider, url, approved, approved_result["id"], "approve").status_code == 404
        assert outsider.get(url + "/screening").status_code == 404
        assert decide(manager, url, approved, approved_result["id"], "approve").status_code == 404
        accepted = decide(recruiter, url, approved, approved_result["id"], "approve")
        assert accepted.status_code == 201, accepted.text
        assert accepted.json()["decision"]["disposition"] == "shortlist"
        assert decide(recruiter, url, approved, approved_result["id"], "approve").status_code == 409

        clarify, url, clarify_result = outputs[1]
        clarification = decide(recruiter, url, clarify, clarify_result["id"], "clarify",
                               reason="Request an example of Kubernetes work")
        assert clarification.status_code == 201, clarification.text
        assert clarification.json()["decision"]["disposition"] == "clarification"
        version = recruiter.get(url).json()["version"]
        reopened = recruiter.post(url + "/screening/reopen", json=REASON | {"version": version}, headers=REQUEST)
        assert reopened.status_code == 200 and reopened.json()["stage"] == "parse_review"

        overridden, url, overridden_result = outputs[2]
        changed = decide(recruiter, url, overridden, overridden_result["id"], "override", "shortlist",
                         reason="Recruiter approved transferable platform operations experience")
        assert changed.status_code == 201, changed.text
        assert changed.json()["result"]["recommendation"] == "reject"
        assert changed.json()["decision"]["disposition"] == "shortlist"
        assert changed.json()["decision"]["review_action"] == "override"
        assert changed.json()["decision"]["approved_by"] == environment.ids["recruiter"]

        stale, url, stale_result = outputs[3]
        editable = create_draft(recruiter, base, profile=SCREENING_PROFILE | {"mandatory": ["Python"]})
        replacement = approve(manager, base, opening, editable)
        assert replacement.status_code == 200, replacement.text
        assert decide(recruiter, url, stale, stale_result["id"], "approve").status_code == 409
        current = recruiter.get(url).json()
        assert current["rescreen_required"]
        assert decide(recruiter, url, current, stale_result["id"], "approve").status_code == 409
        assert not review(recruiter, url)["reviewable"]

        history = recruiter.get(base + "/audit").json()
        assert {event["action"] for event in history} >= {"screening.approve", "screening.clarify", "screening.override"}
        with environment.db.connect() as connection:
            assert connection.execute("SELECT count(*) FROM screening_results").fetchone()[0] == 4
            assert connection.execute("SELECT count(*) FROM decisions").fetchone()[0] == 3
            assert connection.execute("SELECT count(*) FROM communications").fetchone()[0] == 0
            assert connection.execute("SELECT count(*) FROM tasks WHERE kind = 'email'").fetchone()[0] == 0
