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
        return {
            "opening_state": opening["state"], "dispatch_paused": bool(control["email_paused"]),
            "dispatch_changed_at": control["changed_at"], "tasks": tasks,
            "oldest_eligible_queue_age_seconds": max(0, int(now.timestamp() - oldest)) if oldest is not None else None,
            "pending_approvals": _pending(connection, opening_id, now),
            "resumes_processed_last_hour": parsed, "model_calls": models,
            "email_delivery": deliveries, "unmatched_replies": unmatched,
            "generated_at": timestamp(),
        }
