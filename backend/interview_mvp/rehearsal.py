"""Synthetic dress rehearsal for the pilot go/no-go record (Hiring Readiness plan, milestone 7).

Runs the scenario tests that prove each pilot control on this machine, with this build and these dependencies, then
writes one Markdown evidence file. Nothing here touches real candidates or providers: every scenario uses synthetic data
and fake providers. Run it on the pilot host after each deployment:

    python -m interview_mvp.rehearsal --out rehearsal-evidence.md [--db /var/lib/ims/recruiting.db] [--backend postgres]

`--db` adds the read-only workflow audit of the real database (no inconsistent decisions, approvals or bookings).
The exit code is 0 only when every scenario passed and the audit found nothing. The owner checks at the end of the file
need people, devices or accounts and stay unticked until someone confirms them.
"""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ElementTree

PROJECT = Path(__file__).resolve().parents[2]
TESTS = "tests/"

# (scenario, what the pilot requires, test node ids). Every id is checked to exist by tests/test_rehearsal.py.
# A "postgres:" prefix marks a test that needs PostgreSQL (the object store only exists there): it runs only with
# --backend postgres. A "sqlite:" prefix marks one that covers the SQLite pilot only (backups): it is left out with
# --backend postgres. So neither backend's rehearsal fails on a test that cannot apply to it.
SCENARIOS = [
    ("Access is scoped to each opening", "Zero unauthorized access successes", [
        "test_m1.py::test_ac_1_2_scope_downloads_lists_decisions_and_approval",
        "test_security.py::test_legacy_dual_role_account_is_refused_until_a_role_is_revoked"]),
    ("Staff sign-in hardening", "MFA, disabling and session revocation work", [
        "test_staff_mfa.py::test_an_enrolled_account_needs_a_fresh_code",
        "test_staff_mfa.py::test_disabling_ends_sessions_at_once_and_blocks_sign_in",
        "test_staff_mfa.py::test_required_mfa_refuses_accounts_without_an_authenticator"]),
    ("Hosted settings are safe", "HTTPS-only origin, public links, unsafe settings refused", [
        "test_deployment.py::test_emailed_links_use_the_public_origin_not_the_staff_address",
        "test_deployment.py::test_unsafe_settings_stop_the_server_before_it_starts"]),
    ("Uploads are scanned", "Flagged files and scanner outages store nothing", [
        "test_scanning.py::test_a_flagged_resume_is_rejected_and_never_stored",
        "test_scanning.py::test_scanner_down_rejects_the_whole_batch_and_stores_nothing"]),
    ("Email only after approval, never twice", "Zero unapproved or duplicate sends", [
        "test_m5.py::test_ac_5_1_approval_binds_exact_version_and_holds_unapproved_or_stale_mail",
        "test_m5.py::test_ac_5_2_rate_limit_retry_uses_one_idempotency_key_and_one_delivery",
        "test_m5.py::test_ac_5_2_ambiguous_timeout_reconciles_without_resend_and_keeps_out_of_order_history",
        "test_m1.py::test_stale_email_blocked_and_one_concurrent_dispatch",
        "test_phase_c.py::test_round_links_are_emailed_only_after_approval_and_only_while_current"]),
    ("Stop conditions", "Global and per-opening pause hold in-flight work", [
        "test_m1.py::test_ac_1_1_pause_resume_termination_and_in_flight_email",
        "test_m6.py::test_ac_6_3_support_pause_after_claim_and_resume"]),
    ("Worker crash and restart", "No lost or doubled work after a restart", [
        "test_m1.py::test_ac_1_3_worker_restart_status_audit_and_concurrent_updates",
        "test_m1.py::test_retry_boundary_and_email_worker_restart"]),
    ("Correction", "A recruiter can correct extracted evidence with history", [
        "test_m3.py::test_ac_3_2_evidence_review_revision_and_overlap_calculation"]),
    ("Duplicate candidate", "Duplicates are linked and never screened twice", [
        "test_m3.py::test_ac_3_3_exact_contact_review_scope_and_linked_duplicate_email_guard",
        "test_m3.py::test_duplicate_resolution_can_leave_distinct_application_in_review"]),
    ("Model failure", "A failed or malformed model answer leaves a recoverable item", [
        "test_m4.py::test_ac_4_2_model_errors_leave_recoverable_review_item"]),
    ("Candidate identity", "Links need the emailed code that belongs to them", [
        "test_identity.py::test_email_code_gates_the_link_and_limits_are_per_candidate",
        "test_candidate_access.py::test_round_links_need_an_emailed_code_that_belongs_to_that_link"]),
    ("Failed recording", "Interrupted uploads are retried safely and recoverable", [
        "test_candidate_access.py::test_uploads_are_decoded_retried_safely_and_recoverable"]),
    ("Accommodation", "An approved written alternative replaces recording", [
        "test_candidate_access.py::test_an_approved_written_alternative_replaces_recording"]),
    ("Changed shortlist", "A stale shortlist blocks decisions and keeps bookings", [
        "test_readiness_workflow.py::test_stale_shortlist_blocks_decisions_and_preserves_booking"]),
    ("Bookings and cancellation", "No conflicting reservations; plan changes respect bookings", [
        "test_interview_panels.py::test_interviewer_blocks_and_buffers_prevent_conflicting_times",
        "test_readiness_workflow.py::test_booking_prevents_hiring_plan_replacement",
        "test_readiness_workflow.py::test_booking_link_and_plan_approval_race"]),
    ("Rejection and withdrawal", "Manager decides, recruiter withdraws, every outcome notified once", [
        "test_final_decisions.py::test_final_decisions_are_versioned_and_belong_to_the_hiring_manager",
        "test_final_decisions.py::test_a_terminal_decision_releases_future_interviews_and_notifies_once"]),
    ("Disputed score", "A reassessment waits for the candidate and a manager review", [
        "test_final_decisions.py::test_reassessment_waits_for_the_candidate_and_a_manager_review"]),
    ("Closing the opening", "Every candidate resolved and every notice sent", [
        "test_final_decisions.py::test_closing_needs_every_candidate_resolved_and_every_notice_sent"]),
    ("Erasure", "Candidate content, files and agent checkpoints removed; failures roll back", [
        "test_privacy.py::test_candidate_erasure_preserves_other_records_and_suppresses_email_replay",
        "test_privacy.py::test_candidate_erasure_refuses_running_or_uncertain_send",
        "postgres:test_blobs.py::test_a_failed_object_delete_stops_erasure_and_it_can_be_repeated",
        "test_pilot_shadow.py::test_erasure_purges_checkpoints_left_by_unfinished_agent_runs"]),
    ("Verification codes", "A code counts as sent only when the provider accepted it; resends stay bounded", [
        "test_code_delivery.py::test_a_refused_send_is_recorded_as_failed_and_can_be_retried",
        "test_code_delivery.py::test_an_uncertain_send_activates_the_code_and_stays_bounded",
        "test_code_delivery.py::test_link_codes_record_each_outcome_and_cap_refusals"]),
    ("Backup and restore", "Encrypted, verified backups; restore pauses email and reapplies erasures", [
        "sqlite:test_backup.py::test_a_backup_taken_during_writes_is_a_consistent_snapshot",
        "sqlite:test_backup.py::test_restore_round_trip_includes_checkpoints_pauses_email_and_reports",
        "sqlite:test_backup.py::test_a_corrupted_or_unreadable_backup_is_refused",
        "sqlite:test_backup.py::test_an_erasure_after_the_backup_is_reapplied_on_restore",
        "sqlite:test_backup.py::test_s3_backups_require_a_kms_key_and_confirmed_encryption"]),
    ("Agents prepare, people decide", "No agent changes a record or sends an email without a person's approval", [
        "test_agentic_flow.py::test_a_candidate_goes_from_upload_to_hire_through_the_inbox_alone",
        "test_approvals.py::test_nothing_is_emailed_until_a_person_approves_the_exact_text",
        "test_approvals.py::test_shadow_agents_start_nothing_and_show_nobody_anything",
        "test_evaluation_agents.py::test_an_answer_that_addresses_the_ai_never_reaches_the_model"]),
    ("Usage reporting", "Only model usage leaves the app, and an outage changes nothing", [
        "test_metricai_export.py::test_only_the_allowed_fields_leave_even_when_the_row_names_a_candidate",
        "test_metricai_export.py::test_an_outage_keeps_the_rows_and_a_retry_reuses_the_key"]),
    ("Screening agent in shadow", "Shadow results never reach recruiters", [
        "test_agent_runs.py::test_a_failing_shadow_run_never_reaches_the_recruiter",
        "test_agent_runs.py::test_shadow_mode_runs_the_agent_beside_the_screening_and_reports_agreement"]),
]

OWNER_CHECKS = [
    "Stack approved and deployed; DNS points at the host; HTTPS certificate valid",
    "An emailed link opens from a phone on mobile data (outside any office network)",
    "SES production access granted; controlled-inbox reply matched to exactly one thread",
    "Live S3 erasure of a synthetic candidate verified (object absent)",
    "Real-device test passed: desktop Chrome, Edge, Safari; Android Chrome; iPhone Safari",
    "Privacy review of the data inventory and retention table signed",
    "Recruiter reviewed the eval labels; blind labels, manual baseline and thresholds agreed",
    "Backup restore drill passed on the host",
    "Pilot opening, staff, support contact and consenting candidates confirmed (D5, D7 decided)",
    "Go/no-go signed by product, QA and recruiting",
]


def applies(test, backend=None):
    if test.startswith("postgres:"):
        return backend == "postgres"
    if test.startswith("sqlite:"):
        return backend != "postgres"
    return True


def node_id(test):
    return TESTS + test.removeprefix("postgres:").removeprefix("sqlite:")


def node_ids(backend=None, *, every=False):
    return [node_id(test) for _, _, tests in SCENARIOS for test in tests if every or applies(test, backend)]


def run_scenarios(backend=None, python=sys.executable):
    """Run every scenario test once; return {node id: "passed" | "failed" | "skipped" | "missing"}."""
    with tempfile.TemporaryDirectory() as folder:
        report = Path(folder) / "junit.xml"
        env = dict(os.environ)
        if backend:
            env["INTERVIEW_TEST_BACKEND"] = backend
        subprocess.run([python, "-m", "pytest", "-q", "-p", "no:cacheprovider", f"--junitxml={report}", *node_ids(backend)],
                       cwd=PROJECT, env=env, capture_output=True, text=True)
        results = {}
        if report.exists():
            for case in ElementTree.parse(report).getroot().iter("testcase"):
                module = case.get("classname", "").rsplit(".", 1)[-1]
                name = case.get("name", "").split("[", 1)[0]
                key = f"{TESTS}{module}.py::{name}"
                outcome = ("failed" if case.find("failure") is not None or case.find("error") is not None
                           else "skipped" if case.find("skipped") is not None else "passed")
                if results.get(key) != "failed":                    # one failing parameter fails the scenario test
                    results[key] = outcome if results.get(key) in (None, "passed", outcome) else results[key]
    return {node: results.get(node, "missing") for node in node_ids(backend)}


def facts(backend=None):
    def command(*args):
        try:
            return subprocess.run(args, cwd=PROJECT, capture_output=True, text=True, timeout=20).stdout.strip() or "unknown"
        except (OSError, subprocess.SubprocessError):
            return "unknown"

    migrations = sorted((PROJECT / "backend" / "interview_mvp" / "migrations").glob("[0-9][0-9][0-9]_*.sql"))
    from .agents.mode import agent_switches, screening_mode
    from .deployment import deployment_from_env, staff_mfa_required
    from .metricai_export import reporting_enabled

    deployment = deployment_from_env()
    return {
        "Commit": command("git", "rev-parse", "--short", "HEAD") + (" (uncommitted changes)" if command("git", "status", "--porcelain") not in {"", "unknown"} else ""),
        "Schema": migrations[-1].name if migrations else "unknown",
        "Python": platform.python_version(),
        "Test database backend": backend or "sqlite",
        "Public origin": deployment.public_origin or "not set (local)",
        "Staff MFA required": str(staff_mfa_required(deployment.public_origin)),
        "Upload scanner": os.environ.get("INTERVIEW_UPLOAD_SCANNER", "").strip() or "not set",
        "Screening mode": screening_mode(os.environ),
        "Agents": ", ".join(f"{name}={mode}" for name, mode in agent_switches(os.environ).items() if mode != "off") or "all off",
        "MetricAI usage reporting": "on" if reporting_enabled() else "off",
        "Background work": os.environ.get("INTERVIEW_BACKGROUND_WORK", "in_process"),
    }


def evidence(results, environment, audit=None, *, now=None):
    now = now or datetime.now(timezone.utc)
    passed_all = all(outcome == "passed" for outcome in results.values())
    audit_clean = audit is None or not any(audit.get(key) for key in audit if isinstance(audit.get(key), list))
    lines = [f"# Pilot dress rehearsal evidence", "",
             f"Generated {now.isoformat(timespec='seconds')}. Synthetic data and fake providers only.", "",
             f"**Automated result: {'PASS' if passed_all and audit_clean else 'FAIL'}**"
             + ("" if audit is not None else " (workflow audit not run: pass --db)"), "",
             "## Build and environment", "", "| Item | Value |", "|---|---|"]
    lines += [f"| {key} | {value} |" for key, value in environment.items()]
    lines += ["", "## Scenarios", "", "| Scenario | Requirement | Result | Tests |", "|---|---|---|---|"]
    for scenario, requirement, tests in SCENARIOS:
        tests = [test for test in tests if node_id(test) in results]
        outcomes = [results[node_id(test)] for test in tests]
        verdict = "pass" if all(outcome == "passed" for outcome in outcomes) else "**FAIL**"
        detail = "; ".join(f"`{test.split('::')[1]}` {outcome}" for test, outcome in zip(tests, outcomes))
        lines.append(f"| {scenario} | {requirement} | {verdict} | {detail} |")
    if audit is not None:
        lines += ["", "## Workflow audit of the pilot database", "", "```json", json.dumps(audit, indent=2), "```"]
    lines += ["", "## Owner checks (need people, devices or accounts)", ""]
    lines += [f"- [ ] {item}" for item in OWNER_CHECKS]
    lines += ["", "Decision: ______ (go / no-go)   Product: ______   QA: ______   Recruiting: ______   Date: ______", ""]
    return "\n".join(lines), passed_all and audit_clean


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=Path("rehearsal-evidence.md"))
    parser.add_argument("--db", type=Path, help="also run the read-only workflow audit on this SQLite database")
    parser.add_argument("--backend", choices=("sqlite", "postgres"), help="database backend for the scenario tests")
    args = parser.parse_args()
    audit = None
    if args.db:
        from .readiness import workflow_exceptions

        audit = workflow_exceptions(args.db)
    results = run_scenarios(None if args.backend == "sqlite" else args.backend)
    text, ok = evidence(results, facts(args.backend), audit)
    args.out.write_text(text, encoding="utf-8")
    failed = [node for node, outcome in results.items() if outcome != "passed"]
    print(f"{len(results) - len(failed)}/{len(results)} scenario tests passed; evidence written to {args.out}")
    for node in failed:
        print(f"  {results[node]}: {node}")
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
