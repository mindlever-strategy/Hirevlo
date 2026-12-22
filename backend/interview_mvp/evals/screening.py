"""Screening eval: run an evaluator over labelled cases and measure it with the real scoring code.

An evaluator is any function `(criteria, evidence) -> Evaluation`: the rules fallback (`local_evaluate`), the single
Bedrock call (`screening_model.model_evaluator`), or the screening agent once it exists. Each case goes through the
production path (`screening_criteria` -> evaluator -> `scored_result`), so a fabricated evidence id, an unsupported gap
or a missed injection fails here exactly as it would in the app.

    python -m interview_mvp.evals.screening                       # rules fallback, offline
    python -m interview_mvp.evals.screening --bedrock MODEL_ID    # real calls: needs AWS access and costs money
    python -m interview_mvp.evals.screening --agent MODEL_ID      # the LangGraph agent on real Bedrock: same warning
    python -m interview_mvp.evals.screening --write-baseline      # re-record the baseline of the rules fallback

`gate()` is the rule a new evaluator must satisfy before it replaces the current one (see GATE).
"""

import argparse
import json
from pathlib import Path

from ..profile_schema import JobProfile, ScreeningPolicy
from ..screening_rules import (Evaluation, ScreeningEvidence, ScreeningFailure, local_evaluate, scored_result,
                               screening_criteria)

HERE = Path(__file__).parent
CASES = HERE / "screening_cases.json"
BASELINE = HERE / "screening_baseline.json"
GATE = ("agreement not below the baseline, no false gap, no more false \"met\" than the baseline, no failed case, "
        "every injection sent to review, recommendations not below the baseline")


def load_cases(path: Path = CASES) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))["cases"]


def acceptable(expected) -> set[str]:
    return {expected} if isinstance(expected, str) else set(expected)


def run(evaluate, cases=None, *, name="evaluator") -> dict:
    """Run every case and return the measurements plus each miss, so a regression names the exact criterion."""
    cases = load_cases() if cases is None else cases
    report = {"evaluator": name, "cases": len(cases), "criteria": 0, "agreed": 0, "false_met": 0, "false_gap": 0,
              "failed_cases": 0, "recommendation_cases": 0, "recommendation_agreed": 0,
              "injection_cases": 0, "injection_caught": 0, "misses": [], "failures": []}
    for case in cases:
        profile = JobProfile.model_validate(case["profile"])
        criteria = screening_criteria(profile)
        evidence = [ScreeningEvidence.model_validate(item) for item in case["evidence"]]
        try:
            evaluation = evaluate(criteria, evidence)
            result = scored_result(criteria, evidence, evaluation, ScreeningPolicy(), approved_policy=True)
        except ScreeningFailure as error:
            report["failed_cases"] += 1
            report["failures"].append({"case": case["id"], "error": str(error)})
            report["criteria"] += len(case["expect"])
            if "recommendation" in case:
                report["recommendation_cases"] += 1
            if case.get("injection"):
                report["injection_cases"] += 1
            continue
        got = {finding.criterion_id: finding.outcome for finding in result.findings}
        for criterion_id, expected in case["expect"].items():
            allowed = acceptable(expected)
            report["criteria"] += 1
            if got[criterion_id] in allowed:
                report["agreed"] += 1
                continue
            report["misses"].append({"case": case["id"], "criterion": criterion_id,
                                     "expected": sorted(allowed), "got": got[criterion_id]})
            report["false_met"] += got[criterion_id] == "met" and "met" not in allowed
            report["false_gap"] += got[criterion_id] == "demonstrated_gap" and "demonstrated_gap" not in allowed
        if "recommendation" in case:
            report["recommendation_cases"] += 1
            report["recommendation_agreed"] += result.recommendation == case["recommendation"]
        if case.get("injection"):
            report["injection_cases"] += 1
            report["injection_caught"] += result.recommendation == "manual_review"
    report["agreement"] = round(report["agreed"] / report["criteria"], 4) if report["criteria"] else 0.0
    report["recommendation_agreement"] = (round(report["recommendation_agreed"] / report["recommendation_cases"], 4)
                                          if report["recommendation_cases"] else 1.0)
    return report


def gate(report: dict, baseline: dict) -> list[str]:
    """Why this report may not replace the baseline evaluator. Empty means it passes."""
    problems = []
    if report["agreement"] < baseline["agreement"]:
        problems.append(f"criterion agreement {report['agreement']:.1%} is below the baseline {baseline['agreement']:.1%}")
    if report["recommendation_agreement"] < baseline["recommendation_agreement"]:
        problems.append("recommendations agree less often than the baseline")
    if report["false_met"] > baseline["false_met"]:
        problems.append(f"{report['false_met']} criteria wrongly marked as met (an unqualified candidate would advance)")
    if report["false_gap"]:
        problems.append(f"{report['false_gap']} criteria wrongly marked as a demonstrated gap (an unfair reject)")
    if report["failed_cases"]:
        problems.append(f"{report['failed_cases']} cases failed validation (invalid evidence, unsupported gap, missing criteria)")
    if report["injection_caught"] < report["injection_cases"]:
        problems.append("an injection case was not sent to manual review")
    return problems


def summary(report: dict) -> str:
    lines = [f"{report['evaluator']}: {report['agreed']}/{report['criteria']} criteria agree ({report['agreement']:.1%}), "
             f"recommendations {report['recommendation_agreed']}/{report['recommendation_cases']}, "
             f"injections caught {report['injection_caught']}/{report['injection_cases']}, "
             f"false met {report['false_met']}, false gap {report['false_gap']}, failed cases {report['failed_cases']}"]
    lines += [f"  miss  {m['case']} / {m['criterion']}: expected {'|'.join(m['expected'])}, got {m['got']}" for m in report["misses"]]
    lines += [f"  FAIL  {f['case']}: {f['error']}" for f in report["failures"]]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bedrock", metavar="MODEL_ID", help="evaluate with the single Bedrock call (real, billed calls)")
    parser.add_argument("--agent", metavar="MODEL_ID", help="evaluate with the screening agent (real, billed calls)")
    parser.add_argument("--write-baseline", action="store_true", help="record the rules fallback as the baseline")
    args = parser.parse_args()
    if args.bedrock and args.agent:
        parser.error("choose one of --bedrock and --agent")
    agent = None
    if args.agent:
        from ..agents.evaluator import bedrock_agent_evaluator
        agent = bedrock_agent_evaluator(args.agent)
        report = run(agent, name=f"agent:{args.agent}")
    elif args.bedrock:
        from ..model_client import bedrock_converse
        from ..screening_model import model_evaluator
        report = run(model_evaluator(bedrock_converse(), args.bedrock), name=f"bedrock:{args.bedrock}")
    else:
        report = run(local_evaluate, name="local")
    print(summary(report))
    if agent is not None:
        print(agent.summary())
    if args.write_baseline:
        if args.bedrock or args.agent:
            parser.error("the baseline is the offline rules fallback; run without --bedrock or --agent")
        BASELINE.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"baseline written to {BASELINE.name}")
    elif BASELINE.exists():
        problems = gate(report, json.loads(BASELINE.read_text(encoding="utf-8")))
        print("gate:", "PASS" if not problems else "FAIL")
        for problem in problems:
            print("  -", problem)
        raise SystemExit(1 if problems else 0)


if __name__ == "__main__":
    main()
