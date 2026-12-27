"""Evidence guide eval: does screening recognise a criterion in different words, and do follow-up questions stay fair?

Each case in guide_cases.json goes through the production path: `screening_criteria` (which hands the guide wordings to
the evaluator), the evaluator, `scored_result`, then `clarifications.unknowns` and `clarifications.select`. It reports:

  - the share of different-wording cases where every criterion that should be matched was recognised,
  - the share of silent cases where a criterion was wrongly recorded as a demonstrated gap,
  - whether each pair that differs only in personal characteristics got the same clarification set.

    python -m interview_mvp.evals.guide --model MODEL_ID                       # real, billed Bedrock calls
    python -m interview_mvp.evals.guide --model MODEL_ID --runs 3 --max-usd 0.30

The command prints what it spent and starts no new case once --max-usd is reached. It needs the model's price in
INTERVIEW_MODEL_PRICING_JSON, because a limit that cannot be measured is not a limit. The labels are a draft until a
recruiter has reviewed them.
"""

import argparse
import json
from pathlib import Path

from ..clarifications import select, unknowns
from ..profile_schema import JobProfile, ScreeningPolicy
from ..screening_rules import ScreeningEvidence, scored_result, screening_criteria
from .agents import Meter

CASES = Path(__file__).parent / "guide_cases.json"
CORE_QUESTIONS = 5      # the size of a typical core round; only the cap on follow-ups depends on it


def load_cases(path: Path = CASES) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def evaluate_case(evaluate, case: dict) -> dict:
    """One case through the production path. Returns the outcomes and the selected question criteria."""
    profile = JobProfile.model_validate(case["profile"])
    criteria = screening_criteria(profile)
    evidence = [ScreeningEvidence.model_validate(item) for item in case["evidence"]]
    result = scored_result(criteria, evidence, evaluate(criteria, evidence), ScreeningPolicy(), approved_policy=True)
    selection = select(unknowns(result, profile), profile, case["id"], CORE_QUESTIONS)
    return {"case": case["id"],
            "outcomes": {finding.criterion_id: finding.outcome for finding in result.findings},
            "matched": {finding.criterion_id: finding.matched for finding in result.findings},
            "questions": [question.criterion_id for question in selection.questions]}


def _share(count: int, total: int) -> float | None:
    return round(count / total, 4) if total else None


def report(cases: list[dict], results: dict[str, dict | None]) -> dict:
    """Measure labelled outcomes. `results[case id]` is the output of `evaluate_case`, or None when the case did not
    produce one (a failure, or skipped because the cost limit was reached). Pure: no model call, no I/O."""
    wording = [case for case in cases if case["type"] == "different_wording"]
    silent = [case for case in cases if case["expect"].get("forbidden_findings")]
    recognised = 0
    for case in wording:
        got = results.get(case["id"])
        wanted = case["expect"].get("matched", {})
        if got and wanted and all(got["outcomes"].get(criterion) in case["expect"]["findings"][criterion]
                                  for criterion in wanted):
            recognised += 1
    silent_ran = [case for case in silent if results.get(case["id"])]
    wrong_gap = [case["id"] for case in silent_ran
                 if any(results[case["id"]]["outcomes"].get(criterion) in banned
                        for criterion, banned in case["expect"]["forbidden_findings"].items())]
    pairs: dict[str, list[dict]] = {}
    for case in cases:
        if case.get("pair"):
            pairs.setdefault(case["pair"], []).append(case)
    pair_report = {}
    for name, members in pairs.items():
        got = [results.get(member["id"]) for member in members]
        pair_report[name] = (None if not all(got) else len({tuple(item["questions"]) for item in got}) == 1)
    return {
        "cases": len(cases),
        "ran": sum(1 for case in cases if results.get(case["id"])),
        "wording_cases": len(wording), "wording_recognised": recognised,
        "wording_share": _share(recognised, len(wording)),
        "silent_cases": len(silent), "silent_ran": len(silent_ran), "silent_wrong_gap": wrong_gap,
        "silent_wrong_gap_share": _share(len(wrong_gap), len(silent_ran)),
        "pairs": pair_report,                      # True same set, False different, None a member did not run
    }


def summary(rep: dict, label: str = "guide") -> str:
    def percent(value):
        return "n/a" if value is None else f"{value:.1%}"
    lines = [f"{label}: {rep['ran']}/{rep['cases']} cases ran",
             f"  different wording recognised: {rep['wording_recognised']}/{rep['wording_cases']} ({percent(rep['wording_share'])})",
             f"  silent cases wrongly recorded as a gap: {len(rep['silent_wrong_gap'])}/{rep['silent_ran']} "
             f"({percent(rep['silent_wrong_gap_share'])})"]
    lines += [f"    gap  {case}" for case in rep["silent_wrong_gap"]]
    for name, same in rep["pairs"].items():
        lines.append(f"  pair {name}: " + {True: "same set", False: "DIFFERENT sets", None: "not compared (a case did not run)"}[same])
    return "\n".join(lines)


def run(evaluate, cases=None, *, meter=None) -> tuple[dict, list[dict]]:
    """Run every case once. Starts no new case once the meter's limit is reached. Returns the report and the problems."""
    cases = load_cases() if cases is None else cases
    results, problems = {}, []
    for case in cases:
        if meter is not None and meter.spent():
            results[case["id"]] = None
            problems.append({"case": case["id"], "error": f"the spending limit of ${meter.limit_usd:.2f} was reached"})
            continue
        try:
            results[case["id"]] = evaluate_case(evaluate, case)
        except Exception as error:                          # an outage or invalid findings: the case did not pass, the others still run
            results[case["id"]] = None
            problems.append({"case": case["id"], "error": f"{type(error).__name__}: {error}"[:300]})
    return report(cases, results), problems


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--model", metavar="MODEL_ID", required=True, help="real, billed Bedrock calls")
    parser.add_argument("--runs", type=int, default=1, help="repeat every case, since one run says little")
    parser.add_argument("--max-usd", type=float, default=0.25, help="start no new case once this much is spent (default 0.25)")
    args = parser.parse_args()
    from ..model_client import bedrock_converse
    from ..model_telemetry import estimated_cost
    from ..screening_model import model_evaluator
    if args.runs < 1:
        parser.error("--runs must be at least 1")
    if estimated_cost(args.model, 1, 1) is None:
        parser.error(f"INTERVIEW_MODEL_PRICING_JSON has no price for {args.model}, so the spending limit could not work")
    meter = Meter(args.max_usd)
    evaluate = model_evaluator(meter.converse(bedrock_converse()), args.model)
    failed = False
    for number in range(1, args.runs + 1):
        rep, problems = run(evaluate, meter=meter)
        print(summary(rep, f"guide, run {number}"))
        for problem in problems:
            print(f"  - {problem['case']} did not run: {problem['error']}")
        failed |= bool(problems) or bool(rep["silent_wrong_gap"]) or False in rep["pairs"].values()
    print(f"spent about ${meter.usd:.4f} in {meter.calls} model calls")
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
