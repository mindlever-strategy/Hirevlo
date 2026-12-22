import hashlib

from . import blobs
from .database import audit, identifier


def record_duplicate(connection, application, other_id, signal, actor):
    exists = connection.execute(
        """SELECT 1 FROM resume_duplicates
           WHERE (application_id = ? AND match_application_id = ?)
              OR (application_id = ? AND match_application_id = ?)""",
        (application["id"], other_id, other_id, application["id"]),
    ).fetchone()
    if exists is not None:
        return
    duplicate_id = identifier()
    connection.execute(
        "INSERT INTO resume_duplicates (id, application_id, match_application_id, signal) VALUES (?, ?, ?, ?)",
        (duplicate_id, application["id"], other_id, signal),
    )
    audit(connection, application["opening_id"], actor, "resume.duplicate_flagged", "Potential duplicate needs review",
          None, {"flag_id": duplicate_id, "match_application_id": other_id, "signal": signal},
          application_id=application["id"])


def flag_exact(connection, application, digest, actor):
    legacy_documents = connection.execute(
        f"""SELECT d.id, {blobs.select_columns(connection, blobs.RESUMES, "d")} FROM documents d JOIN applications a ON a.id = d.application_id
           WHERE a.opening_id = ? AND d.digest IS NULL""", (application["opening_id"],),
    ).fetchall()
    for document in legacy_documents:
        checksum = hashlib.sha256(blobs.read(connection, blobs.RESUMES, document)).hexdigest()
        connection.execute("UPDATE documents SET digest = ? WHERE id = ?", (checksum, document["id"]))
    matches = connection.execute(
        """SELECT DISTINCT a.id FROM documents d JOIN applications a ON a.id = d.application_id
           WHERE d.digest = ? AND a.opening_id = ? AND a.id <> ?""",
        (digest, application["opening_id"], application["id"]),
    )
    for match in matches:
        record_duplicate(connection, application, match["id"], "file", actor)


def duplicate_blocks_progress(connection, application):
    return application["linked_application_id"] is not None or connection.execute(
        "SELECT 1 FROM resume_duplicates WHERE application_id = ? AND resolution IS NULL", (application["id"],),
    ).fetchone() is not None
