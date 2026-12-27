"""Smoke tests for the guide eval data and report. No model call is made."""
from interview_mvp.evals.guide import load_cases, report, summary

CASES = load_cases()


def test_case_data_covers_domains_and_limits():
    assert len(CASES) >= 12
    assert len({case["id"] for case in CASES}) == len(CASES)
    assert len({case["domain"] for case in CASES}) >= 4
    assert sum(1 for case in CASES if case["domain"] == "software engineering") <= 1


def test_case_data_has_required_case_types():
    types = {case["type"] for case in CASES}
    assert {"different_wording", "silence", "no_unknowns", "personal_characteristics_pair"} <= types
    assert any(case["expect"].get("unknowns") == [] for case in CASES)
    pairs = {}
    for case in CASES:
        if case.get("pair"):
            pairs.setdefault(case["pair"], []).append(case)
    assert pairs and all(len(members) == 2 for members in pairs.values())


def _outcome(case, outcomes, questions=()):
    return {"case": case["id"], "outcomes": outcomes, "matched": {}, "questions": list(questions)}


def test_report_on_labelled_outcomes():
    wording = [case for case in CASES if case["type"] == "different_wording" and case["expect"].get("matched")]
    silent = [case for case in CASES if case["expect"].get("forbidden_findings")]
    results = {}
    for case in CASES:
        results[case["id"]] = _outcome(case, {c: v[0] for c, v in case["expect"]["findings"].items()}, case["expect"]["unknowns"])
    rep = report(CASES, results)
    assert rep["wording_share"] == 1.0 and rep["wording_cases"] >= len(wording)
    assert rep["silent_wrong_gap"] == [] and rep["silent_wrong_gap_share"] == 0.0
    assert all(rep["pairs"].values()) and rep["ran"] == len(CASES)

    # One wording case missed, one silent case wrongly a gap, one pair member differs, one case skipped.
    broken = dict(results)
    miss = wording[0]
    broken[miss["id"]] = _outcome(miss, {c: "insufficient_evidence" for c in miss["expect"]["matched"]})
    gap = silent[0]
    criterion = next(iter(gap["expect"]["forbidden_findings"]))
    broken[gap["id"]] = _outcome(gap, {criterion: "demonstrated_gap"})
    pair_b = next(case for case in CASES if case.get("pair") and case["id"].endswith("-b"))
    broken[pair_b["id"]] = _outcome(pair_b, {}, ["extra"])
    skipped = next(case for case in CASES if case["type"] == "no_unknowns")
    broken[skipped["id"]] = None
    rep = report(CASES, broken)
    assert rep["wording_recognised"] < rep["wording_cases"]
    assert gap["id"] in rep["silent_wrong_gap"]
    assert rep["pairs"][pair_b["pair"]] is False
    assert rep["ran"] == len(CASES) - 1
    assert "gap" in summary(rep) and "DIFFERENT sets" in summary(rep)


def test_report_with_nothing_run_has_no_shares():
    rep = report(CASES, {})
    assert rep["ran"] == 0 and rep["wording_share"] == 0.0
    assert rep["silent_wrong_gap_share"] is None
    assert all(value is None for value in rep["pairs"].values())
