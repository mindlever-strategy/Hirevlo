"""The dress-rehearsal runner: every scenario names real tests, and the evidence file reports honestly."""

import subprocess
import sys

from interview_mvp import rehearsal


def test_every_scenario_test_exists():
    """A renamed or deleted test must not silently drop a pilot control from the go/no-go record."""
    collected = subprocess.run([sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
                                *rehearsal.node_ids(every=True)], cwd=rehearsal.PROJECT, capture_output=True, text=True)
    assert collected.returncode == 0, collected.stdout[-2000:] + collected.stderr[-2000:]
    # Node ids are printed relative to pytest's rootdir, which may be a parent folder.
    listed = {line.strip().split("[", 1)[0].replace("\\", "/") for line in collected.stdout.splitlines() if "::" in line}
    missing = [node for node in rehearsal.node_ids(every=True) if not any(item == node or item.endswith("/" + node) for item in listed)]
    assert missing == []


def test_scenarios_cover_the_pilot_stop_conditions():
    names = {scenario for scenario, _, _ in rehearsal.SCENARIOS}
    assert {"Access is scoped to each opening", "Email only after approval, never twice", "Erasure",
            "Duplicate candidate", "Bookings and cancellation", "Failed recording", "Stop conditions"} <= names


def results(outcome="passed", **overrides):
    values = {node: outcome for node in rehearsal.node_ids()}
    values.update(overrides)
    return values


def test_evidence_passes_only_when_everything_passed():
    text, ok = rehearsal.evidence(results(), {"Commit": "abc"}, audit={"incomplete_advances": []})
    assert ok and "**Automated result: PASS**" in text
    assert text.count("- [ ] ") == len(rehearsal.OWNER_CHECKS)              # people's checks are never pre-ticked
    one = rehearsal.node_ids()[0]
    text, ok = rehearsal.evidence(results(**{one: "failed"}), {"Commit": "abc"})
    assert not ok and "**FAIL**" in text and "FAIL" in text.split("Build and environment")[0]


def test_a_skipped_or_missing_test_is_not_a_pass():
    one, two = rehearsal.node_ids()[:2]
    assert not rehearsal.evidence(results(**{one: "skipped"}), {})[1]
    assert not rehearsal.evidence(results(**{two: "missing"}), {})[1]


def test_workflow_audit_findings_fail_the_rehearsal():
    _, ok = rehearsal.evidence(results(), {}, audit={"incomplete_advances": [{"application_id": "a"}]})
    assert not ok


def test_postgres_only_tests_run_only_on_postgres():
    sqlite, postgres = rehearsal.node_ids(), rehearsal.node_ids("postgres")
    assert all("test_blobs.py" not in node for node in sqlite) and any("test_blobs.py" in node for node in postgres)
    assert all("test_backup.py" not in node for node in postgres) and any("test_backup.py" in node for node in sqlite)
    text, ok = rehearsal.evidence({node: "passed" for node in sqlite}, {})
    assert ok and "test_blobs" not in text
