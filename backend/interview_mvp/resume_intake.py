from dataclasses import dataclass
import hashlib
import json
from pathlib import Path

from .scanning import NoScanner, file_problem
from . import blobs, usage
from .database import Database, WorkflowError, audit, encode, identifier, one, timestamp
from .offers import TRIAL_RESUMES
from .resume_documents import extract_sources, filename_only, validate_upload
from .resume_duplicates import record_duplicate
from .resume_profile import (EMAIL, FIELDS, ResumeProfile, ResumeValues, name_key, phone_key, profile_flags, relevant_months,
                             structured_profile)
from .workflow import (application_for, apply_stage, attach_document, check_opening_state, check_version, lock_company,
                       opening_for)


@dataclass(frozen=True)
class IncomingResume:
    filename: str
    data: bytes
    error: str | None = None


def current_profile(connection, application_id):
    return connection.execute(
        """SELECT * FROM resume_profile_versions WHERE application_id = ? ORDER BY revision DESC LIMIT 1""",
        (application_id,),
    ).fetchone()


def exposed_profile(row):
    profile = ResumeProfile.model_validate_json(row["content"])
    return {key: row[key] for key in ("revision", "document_id", "created_at", "created_by", "verified_at")} | {
        "profile": profile.model_dump(),
        "relevant_experience": relevant_months(profile.values.experience),
    }


def insert_profile(connection, application_id, document_id, revision, actor, profile, *, verified_at=None):
    connection.execute(
        """INSERT INTO resume_profile_versions
           (application_id, revision, document_id, content, created_at, created_by, verified_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (application_id, revision, document_id, encode(profile.model_dump()), timestamp(), actor, verified_at),
    )


def duplicates_for(connection, application_id):
    return [dict(row) for row in connection.execute(
        """SELECT d.*, a.name AS match_name FROM resume_duplicates d
           JOIN applications a ON a.id = d.match_application_id
           WHERE d.application_id = ? ORDER BY d.resolution IS NOT NULL, d.rowid""",
        (application_id,),
    )]


def flag_contacts(connection, application, values, actor):
    others = connection.execute(
        """SELECT a.id, a.name, a.email, r.content FROM applications a
           LEFT JOIN resume_profile_versions r ON r.application_id = a.id AND r.revision = (
               SELECT MAX(revision) FROM resume_profile_versions WHERE application_id = a.id
           ) WHERE a.opening_id = ? AND a.id <> ? AND (r.content IS NOT NULL OR NOT EXISTS (
               SELECT 1 FROM resume_batch_files WHERE application_id = a.id
           ))""",
        (application["opening_id"], application["id"]),
    )
    for other in others:
        prior = json.loads(other["content"])["values"] if other["content"] else {}
        same_email = values.email and values.email.casefold() in {
            (other["email"] or "").casefold(), prior.get("email", "").casefold(),
        }
        digits = phone_key(values.phone)
        same_phone = len(digits) >= 7 and digits == phone_key(prior.get("phone", ""))
        previous_name = prior.get("name") or other["name"]
        same_name = len(name_key(values.name).split()) >= 2 and name_key(values.name) == name_key(previous_name)
        signal = "email" if same_email else "phone" if same_phone else "name" if same_name else None
        if signal:
            record_duplicate(connection, application, other["id"], signal, actor)


def parse_document(database, work, model_reader=None):
    with database.connect() as connection:
        document = one(connection, f"""
            SELECT d.filename, {blobs.select_columns(connection, blobs.RESUMES, "d")}, o.title FROM documents d
            JOIN applications a ON a.id = d.application_id JOIN openings o ON o.id = a.opening_id
            WHERE d.id = ? AND d.application_id = ? AND a.opening_id = ?
        """, (work.payload["document_id"], work.application_id, work.opening_id))
        contents = blobs.read(connection, blobs.RESUMES, document)
    sources = extract_sources(document["filename"], contents, model_reader)
    return structured_profile(sources, document["title"])


def persist_extraction(connection, application, document_id, profile):
    previous = current_profile(connection, application["id"])
    revision = previous["revision"] + 1 if previous else 1
    if application["email"] and profile.values.email and application["email"].casefold() != profile.values.email:
        profile.flags.setdefault("email", []).append("Resume email differs from the email entered for this application.")
    insert_profile(connection, application["id"], document_id, revision, "system:resume-worker", profile)
    flag_contacts(connection, application, profile.values, "system:resume-worker")
    if profile.values.name and connection.execute(
        "SELECT 1 FROM resume_batch_files WHERE application_id = ?", (application["id"],),
    ).fetchone():
        connection.execute("UPDATE applications SET name = ? WHERE id = ?", (profile.values.name, application["id"]))
    audit(connection, application["opening_id"], "system:resume-worker", "resume.extracted",
          "Resume extraction completed",
          {"profile_revision": previous["revision"]} if previous else None,
          {"profile_revision": revision, "document_id": document_id, "flagged_fields": sorted(profile.flags)},
          application_id=application["id"])


OVER_TRIAL = f"Not imported: your free trial covers {TRIAL_RESUMES} resumes. Upgrade the opening, then upload this file again."


class ResumeIntake:
    def __init__(self, database: Database, scanner=None):
        self.database = database
        self.scanner = scanner if scanner is not None else NoScanner()

    def authorize_upload(self, actor, opening_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor, "recruiter")

    def upload(self, actor, opening_id, files, upload_key, justification):
        prepared = []
        for item in files:
            filename = filename_only(item.filename)
            error = item.error or validate_upload(filename, item.data)
            if not error:
                # Before anything is stored. No verdict (scanner down) fails the whole batch with nothing kept.
                error = file_problem(self.scanner, item.data)
            digest = hashlib.sha256(item.data).hexdigest()
            prepared.append((filename, item.data, error, digest))
        manifest = encode([(filename, digest, error) for filename, _, error, digest in prepared])
        with self.database.connect(write=True) as connection:
            lock_company(connection, opening_id, actor)
            opening = opening_for(connection, opening_id, actor, "recruiter")
            if upload_key:
                previous = connection.execute(
                    "SELECT id, manifest FROM resume_batches WHERE opening_id = ? AND upload_key = ?",
                    (opening_id, upload_key),
                ).fetchone()
                if previous:
                    if previous["manifest"] != manifest:
                        raise WorkflowError(409, "This upload key belongs to a different batch.")
                    return self._batch(connection, opening_id, previous["id"])
            check_opening_state(opening, {"draft", "active"})
            left = usage.resumes_left(connection, opening)
            batch_id = identifier()
            connection.execute("INSERT INTO resume_batches VALUES (?, ?, ?, ?, ?, ?)",
                               (batch_id, opening_id, actor, timestamp(), upload_key, manifest))
            for position, (filename, data, error, digest) in enumerate(prepared, 1):
                application_id = document_id = task_id = None
                if not error and left is not None:
                    left -= 1
                    if left < 0:                 # the rest of a batch that goes over: listed, but not stored or read
                        error = OVER_TRIAL
                if not error:
                    application_id = identifier()
                    connection.execute("INSERT INTO applications (id, opening_id, name) VALUES (?, ?, ?)",
                                       (application_id, opening_id, Path(filename).stem or "Imported resume"))
                    initial = application_for(connection, opening_id, application_id)
                    document_id, task_id = attach_document(connection, initial, filename, data, actor,
                                                          justification, digest=digest)
                connection.execute(
                    "INSERT INTO resume_batch_files VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (identifier(), batch_id, position, filename, application_id, document_id, task_id, error),
                )
            audit(connection, opening_id, actor, "resume.batch_uploaded", justification, None,
                  {"batch_id": batch_id, "files": len(prepared), "validation_failures": sum(bool(row[2]) for row in prepared)}
                  | ({"over_trial": -left} if left is not None and left < 0 else {}))
            return self._batch(connection, opening_id, batch_id)

    @staticmethod
    def _batch(connection, opening_id, batch_id):
        batch = dict(one(connection,
                         "SELECT id, opening_id, created_at FROM resume_batches WHERE id = ? AND opening_id = ?",
                         (batch_id, opening_id)))
        files = [dict(row) for row in connection.execute(
            """SELECT f.id, f.position, f.filename, f.application_id, f.document_id, f.task_id,
                      COALESCE(t.status, 'validation_failed') AS status, COALESCE(f.error, t.last_error) AS error,
                      a.stage, a.linked_application_id, a.name,
                      (SELECT COUNT(*) FROM resume_duplicates WHERE application_id = a.id AND resolution IS NULL)
                        AS duplicate_count
               FROM resume_batch_files f LEFT JOIN tasks t ON t.id = f.task_id
               LEFT JOIN applications a ON a.id = f.application_id
               WHERE f.batch_id = ? ORDER BY f.position""",
            (batch_id,),
        )]
        batch["files"] = files
        batch["counts"] = {status: sum(file["status"] == status for file in files) for status in
                           ("queued", "running", "succeeded", "failed", "validation_failed", "cancelled")}
        return batch

    def batches(self, actor, opening_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            ids = connection.execute(
                "SELECT id FROM resume_batches WHERE opening_id = ? ORDER BY rowid DESC LIMIT 20", (opening_id,),
            ).fetchall()
            return [self._batch(connection, opening_id, row["id"]) for row in ids]

    def batch(self, actor, opening_id, batch_id):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            return self._batch(connection, opening_id, batch_id)

    def profile(self, actor, opening_id, application_id, revision=None):
        with self.database.connect() as connection:
            opening_for(connection, opening_id, actor)
            application_for(connection, opening_id, application_id)
            row = current_profile(connection, application_id) if revision is None else one(
                connection, "SELECT * FROM resume_profile_versions WHERE application_id = ? AND revision = ?",
                (application_id, revision),
            )
            revisions = [dict(item) for item in connection.execute(
                """SELECT revision, created_at, verified_at FROM resume_profile_versions WHERE application_id = ?
                   ORDER BY revision DESC""",
                (application_id,),
            )]
            return {"current": exposed_profile(row) if row else None, "revisions": revisions,
                    "duplicates": duplicates_for(connection, application_id),
                    # The flag sits on the later application and only holds that one up. Show it on the earlier one too.
                    "matched_by": [dict(item) for item in connection.execute(
                        """SELECT d.application_id, d.signal, d.resolution, a.name FROM resume_duplicates d
                           JOIN applications a ON a.id = d.application_id WHERE d.match_application_id = ? ORDER BY a.name, a.id""",
                        (application_id,))]}

    def update_profile(self, actor, opening_id, application_id, expected_version, expected_revision,
                       values: ResumeValues, justification, *, verify, acknowledge_unknowns):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"draft", "active"})
            application = application_for(connection, opening_id, application_id)
            check_version(application, expected_version)
            if application["stage"] not in {"parse_review", "ready_to_screen"} or application["linked_application_id"]:
                raise WorkflowError(409, "Only an unlinked application awaiting resume review can be edited or verified.")
            latest = current_profile(connection, application_id)
            if latest is None or latest["revision"] != expected_revision:
                raise WorkflowError(409, "This profile changed. Refresh and review the latest revision.")
            previous = ResumeProfile.model_validate_json(latest["content"])
            modified = [key for key in FIELDS if getattr(values, key) != getattr(previous.values, key)]
            flags = profile_flags(values)
            for key, notices in previous.flags.items():
                if key not in modified:
                    flags[key] = list(dict.fromkeys(flags.get(key, []) + notices))
            if verify and (not values.name or (values.email and not EMAIL.fullmatch(values.email))):
                raise WorkflowError(422, "Provide a candidate name and correct any invalid email before verification.")
            if verify and flags and not acknowledge_unknowns:
                raise WorkflowError(422, "Review the flagged fields and acknowledge any remaining uncertainties.")
            flag_contacts(connection, application, values, actor)
            unresolved = any(flag["resolution"] is None for flag in duplicates_for(connection, application_id))
            # Preserve newly detected matches and save the correction even if it still needs duplicate review.
            verified = verify and not unresolved
            profile = previous.model_copy(update={
                "values": values,
                "flags": flags,
                "corrected_fields": sorted(set(previous.corrected_fields) | set(modified)),
                "reviewed_fields": list(FIELDS) if verified else sorted(set(previous.reviewed_fields) | set(modified)),
            })
            revision = expected_revision + 1
            insert_profile(connection, application_id, latest["document_id"], revision, actor, profile,
                           verified_at=timestamp() if verified else None)
            if verified:
                connection.execute("UPDATE applications SET name = ?, email = ? WHERE id = ?",
                                   (values.name, values.email or None, application_id))
            next_stage = "ready_to_screen" if verified else "parse_review"
            if application["stage"] != next_stage:
                apply_stage(connection, application, next_stage, actor, justification)
            else:
                connection.execute("UPDATE applications SET version = version + 1 WHERE id = ?", (application_id,))
            original = previous.values.model_dump()
            corrected = values.model_dump()
            audit(connection, opening_id, actor, "resume.verified" if verified else "resume.corrected", justification,
                  {"profile_revision": expected_revision, "fields": {key: original[key] for key in modified}},
                  {"profile_revision": revision, "verified": verified, "fields": {key: corrected[key] for key in modified}},
                  application_id=application_id)
            return {"current": exposed_profile(current_profile(connection, application_id)),
                    "duplicates": duplicates_for(connection, application_id), "verification_held": verify and unresolved}

    def resolve_duplicate(self, actor, opening_id, application_id, flag_id, expected_version, resolution, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "recruiter")
            check_opening_state(opening, {"draft", "active"})
            application = application_for(connection, opening_id, application_id)
            check_version(application, expected_version)
            flag = one(connection, "SELECT * FROM resume_duplicates WHERE id = ? AND application_id = ?",
                       (flag_id, application_id))
            if flag["resolution"] is not None:
                raise WorkflowError(409, "This duplicate flag was already resolved.")
            if resolution == "link":
                target = application_for(connection, opening_id, flag["match_application_id"])
                inbound = connection.execute("SELECT 1 FROM applications WHERE linked_application_id = ?",
                                             (application_id,)).fetchone()
                if application["linked_application_id"] or target["linked_application_id"] or inbound:
                    raise WorkflowError(409, "Link directly to an unlinked candidate without creating a chain.")
                connection.execute("UPDATE applications SET linked_application_id = ? WHERE id = ?",
                                   (target["id"], application_id))
            connection.execute(
                """UPDATE resume_duplicates SET resolution = ?, resolved_by = ?, resolved_at = ?, justification = ?
                   WHERE id = ?""",
                (resolution, actor, timestamp(), justification, flag_id),
            )
            connection.execute("UPDATE applications SET version = version + 1 WHERE id = ?", (application_id,))
            if application["stage"] == "parse_pending":
                # Resolving an upload-time match leaves the original document and its parse work intact.
                connection.execute(
                    """UPDATE tasks SET application_version = application_version + 1
                       WHERE application_id = ? AND kind = 'parse_resume' AND application_version = ?
                       AND status IN ('queued', 'running', 'failed')""",
                    (application_id, expected_version),
                )
            audit(connection, opening_id, actor, "resume.duplicate_resolved", justification,
                  {"flag_id": flag_id, "resolution": None},
                  {"flag_id": flag_id, "resolution": resolution, "match_application_id": flag["match_application_id"]},
                  application_id=application_id)
            return duplicates_for(connection, application_id)
