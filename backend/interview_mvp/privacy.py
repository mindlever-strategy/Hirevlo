"""Operator-approved candidate erasure and opaque email replay suppression."""

import hashlib
import json
import re

from . import blobs
from .database import WorkflowError, audit, encode, one


REDACTED_REASON = "Candidate content erased under approved policy"


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def erased_identifier(connection, kind, value):
    return bool(value and connection.execute(
        "SELECT 1 FROM erased_email_identifiers WHERE kind = ? AND digest = ?", (kind, _digest(value)),
    ).fetchone())


def reply_tokens(addresses, reply_domain):
    pattern = re.compile(r"candidate\+([a-f0-9]{32})@" + re.escape(reply_domain) + r"$")
    return {match[1] for address in addresses if (match := pattern.fullmatch(address))}


def erased_reply(connection, reference, tokens):
    return erased_identifier(connection, "reply", reference) or any(
        erased_identifier(connection, "thread", token) for token in tokens
    )


def _remember(connection, kind, values):
    connection.executemany("INSERT INTO erased_email_identifiers VALUES (?, ?) ON CONFLICT DO NOTHING",
                           [(kind, _digest(value)) for value in values if value])


def _linked_applications(connection, application_id):
    return connection.execute("""
        WITH RECURSIVE linked(id) AS (
            SELECT ?
            UNION
            -- the application a row is linked to, and the applications linked to it (one recursive term, as PostgreSQL requires)
            SELECT CASE WHEN a.id = l.id THEN a.linked_application_id ELSE a.id END
            FROM applications a JOIN linked l ON a.id = l.id OR a.linked_application_id = l.id
            WHERE CASE WHEN a.id = l.id THEN a.linked_application_id ELSE a.id END IS NOT NULL
        )
        SELECT a.* FROM applications a JOIN linked l ON a.id = l.id
    """, (application_id,)).fetchall()


def _redact_audit(connection, opening_id, application_ids, related_ids):
    # Batch and duplicate audit entries may contain candidate references outside the application's own rows.
    records = connection.execute("SELECT * FROM audit_events WHERE opening_id = ?", (opening_id,)).fetchall()
    redact = []
    for row in records:
        content = row["previous_value"] + row["updated_value"]
        if row["application_id"] in application_ids or any(reference in content for reference in related_ids):
            redact.append((REDACTED_REASON, encode(None), encode({"redacted": True}), row["id"]))
    # PostgreSQL redacts through a function so the application role needs no UPDATE privilege on audit_events.
    statement = {"sqlite": """UPDATE audit_events SET application_id = NULL, justification = ?, previous_value = ?,
                              updated_value = ? WHERE id = ?""",
                 "postgres": "SELECT ims_redact_audit_event(?)"}[connection.dialect]
    connection.executemany(statement, redact if connection.dialect == "sqlite" else [(row[3],) for row in redact])


def erase_candidate(database, application_id, actor, *, provider=None, record=True):
    """Erase an application and confirmed linked duplicates in one maintenance transaction.

    Active and uncertain provider calls must settle before erasure. Only the selected
    application and its explicitly linked records are erased. The operator records
    approval by invoking this command; candidate content is excluded from its audit.

    The erasure is also logged outside the database (application ids and time only; see backup.py), so a
    restore from an earlier backup erases the candidate again. ``record=False`` is for that re-erasure.
    """
    with database.connect(write=True) as connection:
        connection.secure_delete()
        original = one(connection, "SELECT * FROM applications WHERE id = ?", (application_id,))
        candidates = _linked_applications(connection, application_id)
        application_ids = {row["id"] for row in candidates}
        opening_id = original["opening_id"]
        if any(row["opening_id"] != opening_id for row in candidates):
            raise WorkflowError(409, "Linked candidate records cross opening boundaries; resolve them before erasure.")

        marks = ", ".join("?" for _ in application_ids)
        ids = tuple(application_ids)
        if connection.execute(f"""SELECT 1 FROM tasks WHERE application_id IN ({marks})
                                  AND status IN ('running', 'reconcile')""", ids).fetchone():
            raise WorkflowError(409, "Finish running work and reconcile uncertain sends before erasing this candidate.")
        if connection.execute(f"""SELECT 1 FROM assessment_analysis a JOIN assessment_sessions s ON s.id = a.session_id
                WHERE s.application_id IN ({marks}) AND (a.status = 'running' OR a.cleanup_needed = 1)""", ids).fetchone():
            raise WorkflowError(409, "Finish assessment processing and temporary transcription-storage cleanup before erasing this candidate.")

        messages = connection.execute(f"SELECT id, thread_token FROM email_messages WHERE application_id IN ({marks})",
                                      ids).fetchall()
        message_ids = {row["id"] for row in messages}
        thread_tokens = {row["thread_token"] for row in messages}
        addresses = {row["email"].lower() for row in candidates if row["email"]}
        other_addresses = {row["email"].lower() for row in connection.execute(
            f"SELECT email FROM applications WHERE id NOT IN ({marks}) AND email IS NOT NULL", ids,
        )}
        replies = []
        for row in connection.execute("SELECT * FROM email_replies"):
            # A private reply alias identifies the case even if the reply was never routed.
            alias_match = any(address.startswith("candidate+" + token + "@")
                              for address in json.loads(row["recipients"]) for token in thread_tokens)
            if row["application_id"] in application_ids or row["thread_message_id"] in message_ids or alias_match:
                if row["application_id"] is not None and row["application_id"] not in application_ids:
                    raise WorkflowError(409, "Resolve a reply associated with another application before erasure.")
                replies.append(row)
            elif row["application_id"] is None and row["sender"].lower() in addresses:
                if row["sender"].lower() in other_addresses:
                    raise WorkflowError(409, "Resolve unmatched replies shared with another application before erasure.")
                replies.append(row)

        reply_ids = [row["id"] for row in replies]
        reply_references = [row["provider_id"] for row in replies]
        for reply_id in reply_ids:
            if connection.execute(f"SELECT 1 FROM email_messages WHERE reply_id = ? AND application_id NOT IN ({marks})",
                                  (reply_id, *ids)).fetchone():
                raise WorkflowError(409, "Resolve a reply referenced by another application before erasure.")
        if reply_references:
            delete_inbound = getattr(provider, "delete_inbound", None)
            if delete_inbound is None:
                raise WorkflowError(409, "Configure the inbound provider's raw-message deletion before erasing replies.")
            # S3 DeleteObject is repeatable. If a remote deletion fails, no local transaction is committed.
            for reference in reply_references:
                delete_inbound(reference)

        sends = connection.execute(f"""
            SELECT s.provider_reference FROM email_sends s JOIN email_versions v ON v.id = s.version_id
            JOIN email_messages m ON m.id = v.message_id WHERE m.application_id IN ({marks})
            UNION
            SELECT c.provider_reference FROM communications c JOIN decisions d ON d.id = c.decision_id
            WHERE d.application_id IN ({marks})
        """, (*ids, *ids)).fetchall()
        send_references = [row["provider_reference"] for row in sends if row["provider_reference"]]
        _remember(connection, "thread", thread_tokens)
        _remember(connection, "reply", reply_references)
        _remember(connection, "send", send_references)

        batch_files = connection.execute(f"SELECT batch_id, position FROM resume_batch_files WHERE application_id IN ({marks})",
                                         ids).fetchall()
        batch_ids = {row["batch_id"] for row in batch_files}
        for batch_id in batch_ids:
            batch = one(connection, "SELECT manifest FROM resume_batches WHERE id = ?", (batch_id,))
            manifest = json.loads(batch["manifest"])
            for row in batch_files:
                if row["batch_id"] == batch_id:
                    manifest[row["position"] - 1] = [None, None, "erased"]
            connection.execute("UPDATE resume_batches SET manifest = ? WHERE id = ?", (encode(manifest), batch_id))

        duplicate_ids = {row["id"] for row in connection.execute(f"""
            SELECT id FROM resume_duplicates WHERE application_id IN ({marks}) OR match_application_id IN ({marks})
        """, (*ids, *ids))}
        _redact_audit(connection, opening_id, application_ids, application_ids | batch_ids | duplicate_ids)

        # The workflow contains circular foreign-key relationships. Defer checks until the whole
        # selected graph has been removed; the transaction still enforces all foreign keys at commit.
        connection.defer_constraints()
        connection.executemany("DELETE FROM email_provider_events WHERE provider_reference = ?",
                               [(reference,) for reference in send_references])
        connection.executemany("DELETE FROM email_replies WHERE id = ?", [(reply_id,) for reply_id in reply_ids])
        connection.execute(f"DELETE FROM email_sends WHERE task_id IN (SELECT id FROM tasks WHERE application_id IN ({marks}))", ids)
        connection.execute(f"DELETE FROM email_versions WHERE message_id IN (SELECT id FROM email_messages WHERE application_id IN ({marks}))", ids)
        connection.execute(f"DELETE FROM email_messages WHERE application_id IN ({marks})", ids)
        connection.execute(f"DELETE FROM communications WHERE decision_id IN (SELECT id FROM decisions WHERE application_id IN ({marks}))", ids)
        matched = [row["application_id"] for row in connection.execute(
            f"SELECT DISTINCT application_id FROM resume_duplicates WHERE match_application_id IN ({marks})", ids)]
        connection.execute(f"DELETE FROM resume_duplicates WHERE application_id IN ({marks}) OR match_application_id IN ({marks})", (*ids, *ids))
        connection.execute(f"DELETE FROM model_calls WHERE operation_id IN (SELECT operation_id FROM tasks WHERE application_id IN ({marks}))", ids)
        connection.execute(f"""DELETE FROM model_calls WHERE operation_id IN (SELECT a.operation_id FROM assessment_analysis a
            JOIN assessment_sessions s ON s.id = a.session_id WHERE s.application_id IN ({marks}))""", ids)
        # Follow-up findings hold a transcript quote. The frozen question set is a column of the session row and
        # the approved proposal goes with erase_proposals below, so both are removed with their owners.
        connection.execute(f"""DELETE FROM clarification_findings WHERE session_id IN (
            SELECT id FROM assessment_sessions WHERE application_id IN ({marks}))""", ids)
        connection.execute(f"""UPDATE assessment_finalist_approvals SET justification = ? WHERE id IN (
            SELECT f.approval_id FROM assessment_finalists f JOIN assessment_sessions s ON s.id = f.session_id
            WHERE s.application_id IN ({marks}))""", (REDACTED_REASON, *ids))
        # Stored files go first, inside the transaction: object deletion is repeatable, and if it fails nothing is erased.
        sessions = f"SELECT id FROM assessment_sessions WHERE application_id IN ({marks})"
        object_keys = (
            blobs.keys_where(connection, blobs.RESUMES, f"t.application_id IN ({marks})", ids)
            + blobs.keys_where(connection, blobs.AUDIO, f"t.session_id IN ({sessions})", ids)
            + blobs.keys_where(connection, blobs.IDENTITY_IMAGES, f"t.session_id IN ({sessions})", ids)
            + blobs.keys_where(connection, blobs.UPLOADS, f"t.application_id IN ({marks})", ids))
        blobs.delete_keys(connection, object_keys)
        # Screening-agent checkpoints live in their own store and hold candidate text from tool results. Purge them
        # inside this transaction: if the purge fails, the erasure rolls back and can simply be run again.
        # A resume check also reads the record a candidate was matched with, so those runs are included.
        agent_tasks = [row["id"] for row in connection.execute(
            f"""SELECT id FROM tasks WHERE kind IN ('agent_run', 'agent_task')
                AND application_id IN ({', '.join('?' for _ in (*ids, *matched))})""", (*ids, *matched))]
        if agent_tasks:
            from .agents.runtime import purge_threads

            purge_threads(database, agent_tasks)
        from .agents.proposals import erase_proposals

        erase_proposals(connection, application_ids)
        for table in ("decisions", "screening_results", "resume_profile_versions", "resume_batch_files", "documents", "tasks"):
            connection.execute(f"DELETE FROM {table} WHERE application_id IN ({marks})", ids)
        connection.execute(f"DELETE FROM applications WHERE id IN ({marks})", ids)
        audit(connection, opening_id, actor, "candidate.erased", REDACTED_REASON, None,
              {"applications_erased": len(application_ids)})
        if record:
            # Inside the transaction: if the log cannot be written, the erasure rolls back and can simply be run again.
            from .backup import record_erasure

            record_erasure(database, application_ids)
        return {"applications_erased": len(application_ids), "provider_replies_erased": len(reply_references)}
