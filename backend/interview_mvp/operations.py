import json
import os
from datetime import datetime, timedelta, timezone
import math

from .database import WorkflowError, one, timestamp
from .email_records import delivery_state


def dispatch_paused(connection):
    return bool(one(connection, "SELECT email_paused FROM release_controls WHERE id = 1")["email_paused"])


def set_dispatch_pause(database, paused, actor, reason):
    if not reason.strip():
        raise WorkflowError(400, "A reason is required for changing the dispatch pause.")
    with database.connect(write=True) as connection:
        previous = dispatch_paused(connection)
        if previous == paused:
            return False
        changed = timestamp()
        connection.execute("UPDATE release_controls SET email_paused = ?, changed_at = ? WHERE id = 1",
                           (int(paused), changed))
        connection.execute(
            """INSERT INTO release_control_events (previous_paused, updated_paused, actor, justification, occurred_at)
               VALUES (?, ?, ?, ?, ?)""", (int(previous), int(paused), actor, reason.strip(), changed),
        )
        return True


def agents_paused(connection):
    return bool(one(connection, "SELECT agents_paused FROM release_controls WHERE id = 1")["agents_paused"])


def set_agents_pause(database, paused, actor, reason):
    """Stop or restart all new agent work. What agents already prepared can still be approved or rejected."""
    if not reason.strip():
        raise WorkflowError(400, "A reason is required for changing the agents pause.")
    with database.connect(write=True) as connection:
        previous = agents_paused(connection)
        if previous == paused:
            return False
        connection.execute("UPDATE release_controls SET agents_paused = ? WHERE id = 1", (int(paused),))
        connection.execute(
            """INSERT INTO release_control_events (previous_paused, updated_paused, actor, justification, occurred_at, control)
               VALUES (?, ?, ?, ?, ?, 'agents')""", (int(previous), int(paused), actor, reason.strip(), timestamp()),
        )
        return True


def _age(value, now):
    if value is None:
        return None
    try:
        started = datetime.fromisoformat(value)
        if started.tzinfo is not None:
            return max(0, math.floor((now - started).total_seconds()))
    except (ValueError, TypeError):
        pass
    return None


def _pending(connection, opening_id, now):
    statements = {
        "job_criteria": """
            SELECT COUNT(*) AS count, MIN(
                (SELECT MIN(a.occurred_at) FROM audit_events a WHERE a.opening_id = c.opening_id
                 AND a.action = 'criteria.created' AND json_extract(a.updated_value, '$.id') = c.id)
            ) AS oldest FROM criteria_versions c WHERE c.opening_id = ? AND c.approved_at IS NULL
        """,
        "screening": """
            SELECT COUNT(*) AS count, MIN(r.created_at) AS oldest FROM screening_results r
            JOIN applications a ON a.id = r.application_id JOIN openings o ON o.id = a.opening_id
            WHERE a.opening_id = ? AND a.stage = 'screening_review' AND a.rescreen_required = 0
              AND r.review_version = a.version AND r.criteria_id = o.active_criteria_id
        """,
        "email": """
            SELECT COUNT(*) AS count, MIN(v.created_at) AS oldest FROM email_versions v
            JOIN email_messages m ON m.id = v.message_id JOIN decisions d ON d.id = m.decision_id
            JOIN applications a ON a.id = m.application_id JOIN openings o ON o.id = a.opening_id
            WHERE a.opening_id = ? AND a.stage = 'decision_recorded' AND d.application_version = a.version
              AND d.criteria_id = o.active_criteria_id
              AND v.revision = (SELECT MAX(revision) FROM email_versions WHERE message_id = m.id)
              AND NOT EXISTS (SELECT 1 FROM email_sends WHERE version_id = v.id)
        """,
    }
    result = {}
    for name, statement in statements.items():
        row = connection.execute(statement, (opening_id,)).fetchone()
        result[name] = {"count": row["count"], "oldest_age_seconds": _age(row["oldest"], now)}
    return result


def opening_operations(database, opening_id, actor):
    now = datetime.now(timezone.utc)
    hour_ago = (now - timedelta(hours=1)).isoformat(timespec="milliseconds")
    with database.connect() as connection:
        one(connection, "SELECT opening_id FROM opening_staff WHERE opening_id = ? AND staff_id = ?",
            (opening_id, actor))
        opening = one(connection, "SELECT state FROM openings WHERE id = ?", (opening_id,))
        control = one(connection, "SELECT * FROM release_controls WHERE id = 1")
        tasks = [dict(row) for row in connection.execute(
            """SELECT kind, status, COUNT(*) AS count FROM tasks WHERE opening_id = ?
               GROUP BY kind, status ORDER BY kind, status""", (opening_id,),
        )]
        oldest = connection.execute(
            "SELECT MIN(ready_at) FROM tasks WHERE opening_id = ? AND status = 'queued' AND ready_at <= ?",
            (opening_id, now.timestamp()),
        ).fetchone()[0]
        parsed = connection.execute(
            """SELECT COUNT(*) FROM tasks WHERE opening_id = ? AND kind = 'parse_resume'
               AND status = 'succeeded' AND updated_at >= ?""", (opening_id, hour_ago),
        ).fetchone()[0]
        models = [dict(row) for row in connection.execute(
            """SELECT stage, model_id, COUNT(*) AS calls, SUM(CASE WHEN outcome = 'failed' THEN 1 ELSE 0 END) AS failures,
                      ROUND(AVG(latency_ms), 1) AS average_latency_ms, MAX(latency_ms) AS max_latency_ms,
                      SUM(input_tokens) AS input_tokens, SUM(output_tokens) AS output_tokens,
                      COUNT(estimated_usd) AS priced_calls, SUM(estimated_usd) AS estimated_usd
               FROM model_calls WHERE opening_id = ? GROUP BY stage, model_id ORDER BY stage, model_id""",
            (opening_id,),
        )]
        deliveries = {}
        for send in connection.execute(
            """SELECT t.status, s.provider_reference FROM email_sends s JOIN tasks t ON t.id = s.task_id
               WHERE t.opening_id = ?""", (opening_id,),
        ):
            events = connection.execute(
                """SELECT event_type FROM email_provider_events WHERE provider_reference = ?
                   ORDER BY occurred_at, recorded_at, id""", (send["provider_reference"],),
            ).fetchall()
            state = delivery_state(send["status"], send["provider_reference"], events)
            deliveries[state] = deliveries.get(state, 0) + 1
        unmatched = connection.execute(
            """SELECT COUNT(*) FROM email_replies r WHERE r.application_id IS NULL AND EXISTS (
                 SELECT 1 FROM applications WHERE opening_id = ? AND email = r.sender COLLATE NOCASE
               ) AND NOT EXISTS (
                 SELECT 1 FROM applications WHERE opening_id <> ? AND email = r.sender COLLATE NOCASE
               )""", (opening_id, opening_id),
        ).fetchone()[0]
        result = {
            "opening_state": opening["state"], "dispatch_paused": bool(control["email_paused"]),
            "dispatch_changed_at": control["changed_at"], "tasks": tasks,
            "oldest_eligible_queue_age_seconds": max(0, int(now.timestamp() - oldest)) if oldest is not None else None,
            "pending_approvals": _pending(connection, opening_id, now),
            "resumes_processed_last_hour": parsed, "model_calls": models,
            "email_delivery": deliveries, "unmatched_replies": unmatched,
            "agent_work": agent_work_summary(connection, opening_id),
            "generated_at": timestamp(),
        }
    result["agent_shadow"] = agent_shadow_summary(database, opening_id)
    return result


STAGE_AGENTS = {"reply": "communication"}
FOR_READING = {"final.brief", "interview.brief"}


def _only_filled_in(row):
    """The person only filled in what the agent left open, such as an outcome it had no rule for or a meeting link."""
    before, after = json.loads(row["payload"] or "{}"), json.loads(row["final_payload"] or "{}")
    return all(before.get(name) in (None, "") for name in after if after[name] != before.get(name))


def agent_work_summary(connection, opening_id):
    """Per agent: what people did with what it prepared, and what it cost. `unchanged` over everything decided shows how
    often the agent's version was good enough as it was."""
    agents = {}

    def entry(name):
        return agents.setdefault(name, {"agent": name, "prepared": 0, "waiting": 0, "unchanged": 0, "filled_in": 0, "edited": 0, "for_reading": 0, "discarded": 0, "out_of_date": 0,
                                        "done_by_hand": 0, "not_applied": 0, "shadow": 0, "calls": 0, "seconds": 0.0, "usd": 0.0, "unpriced_calls": 0})
    for row in connection.execute("""SELECT p.agent, p.action, p.shadow, p.status, p.outcome, p.payload, p.final_payload FROM agent_proposals p WHERE p.opening_id = ?""", (opening_id,)):
        item, outcome = entry(row["agent"]), json.loads(row["outcome"] or "{}")
        if row["shadow"]:
            item["shadow"] += 1
            continue
        item["prepared"] += 1
        if row["action"] in FOR_READING:
            item["for_reading"] += 1
            continue
        item["filled_in" if row["status"] == "approved" and outcome.get("edited") and _only_filled_in(row) else
             "edited" if row["status"] == "approved" and outcome.get("edited") else
             "done_by_hand" if row["status"] == "stale" and outcome.get("done_by_person") else
             {"approved": "unchanged", "rejected": "discarded", "stale": "out_of_date", "failed": "not_applied"}.get(row["status"], "waiting")] += 1
    from .agents.mode import AGENTS
    for row in connection.execute("""SELECT stage, COUNT(*) AS calls, SUM(latency_ms) AS ms, SUM(estimated_usd) AS usd, COUNT(estimated_usd) AS priced
                                     FROM model_calls WHERE opening_id = ? GROUP BY stage""", (opening_id,)):
        name = STAGE_AGENTS.get(row["stage"], row["stage"])
        if name in AGENTS:
            item = entry(name)
            item["calls"] += row["calls"]
            item["seconds"] = round(item["seconds"] + (row["ms"] or 0) / 1000, 1)
            item["usd"] = round(item["usd"] + (row["usd"] or 0), 6)
            item["unpriced_calls"] += row["calls"] - row["priced"]
    return [agents[name] for name in AGENTS if name in agents]


def agent_shadow_summary(database, opening_id, environ=None):
    """How the screening agent compares with the recommended screening for this opening (shadow mode), for staff.

    Read after the caller's access check. Empty in single mode with no stored runs, so the panel hides it."""
    from .agents.mode import screening_mode
    from .agents.run import agreement_report

    mode = screening_mode(os.environ if environ is None else environ)
    report = agreement_report(database, opening_id)
    if mode == "single" and not report["runs"]:
        return None
    recommendations = report["recommendation_agreement"]
    return {
        "mode": mode, "runs": report["runs"], "compared": report["compared"],
        "halted": report["halted"], "failed": report["failed"],
        "recommendation_agreement": (round(recommendations["agree"] / recommendations["total"], 4)
                                     if recommendations["total"] else None),
        "per_criterion": report["per_criterion"],
        "disagreements": report["disagreements"][:20], "disagreement_count": len(report["disagreements"]),
        "usd_per_run": report["cost"]["usd_per_run"], "seconds_per_run": report["cost"]["seconds_per_run"],
        "usd_unknown_runs": report["cost"]["usd_unknown_runs"],
    }
