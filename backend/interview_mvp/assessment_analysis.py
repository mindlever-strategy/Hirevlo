"""Durable assessment processing, evidence review and comparable finalist rankings."""

import hashlib
import json
import logging
import time
from datetime import datetime, timezone

from .assessment import _latest_version, _shortlist_decision, planned_questions, version_settings
from .identity import finalist_identity_problems, identity_summary
from .plans import active_rounds, progress, voice_round
from .assessment_ai import AudioJob, AnswerEvaluation, TranscriptionRejected, validate_evaluation
from . import blobs
from .database import WorkflowError, audit, encode, identifier, one, timestamp
from .injection import suspected_injection
from .model_telemetry import model_context
from .workflow import application_for, check_opening_state, opening_for


logger = logging.getLogger(__name__)
LEASE_SECONDS = 180
MIN_TRANSCRIPT_CONFIDENCE = 0.80


class AssessmentWorker:
    def __init__(self, database, transcriber, evaluator, clock=time.time):
        self.database = database
        self.transcriber = transcriber
        self.evaluator = evaluator
        self.clock = clock

    def _claim(self):
        now = self.clock()
        with self.database.connect(write=True) as connection:
            row = connection.execute("""SELECT a.*, s.application_id, s.opening_id, s.assessment_id, s.decision_id,
                    r.mime_type, r.digest, v.questions, v.criteria_id, s.question_plan, s.clarifications
                FROM assessment_analysis a JOIN assessment_sessions s ON s.id = a.session_id
                JOIN assessment_answers r ON r.session_id = a.session_id AND r.question_index = a.question_index
                JOIN assessment_versions v ON v.id = s.assessment_id JOIN openings o ON o.id = s.opening_id
                WHERE s.submitted_at IS NOT NULL AND (a.status = 'queued' OR (a.status = 'running' AND a.lease_until <= ?))
                  AND a.next_at <= ? AND (o.state <> 'paused' OR a.cleanup_needed = 1)
                ORDER BY a.next_at, a.session_id, a.question_index LIMIT 1""", (now, now)).fetchone()
            if row is None:
                return None
            work = dict(row)
            opening = one(connection, "SELECT * FROM openings WHERE id = ?", (row["opening_id"],))
            application = application_for(connection, opening["id"], row["application_id"])
            decision = _shortlist_decision(connection, opening, application)
            if not row["cleanup_needed"] and (opening["state"] != "active" or decision is None or decision["id"] != row["decision_id"]
                                               or opening["active_criteria_id"] != row["criteria_id"]):
                connection.execute("UPDATE assessment_analysis SET status = 'cancelled', lease_token = NULL, lease_until = NULL, last_error = ? WHERE session_id = ? AND question_index = ?",
                                   ("Assessment is no longer current.", row["session_id"], row["question_index"]))
                return {}
            if row["cleanup_needed"] and (row["transcriber_id"] != self.transcriber.transcriber_id or
                    row["provider_bucket"] != self.transcriber.bucket or row["provider_region"] != self.transcriber.region):
                connection.execute("UPDATE assessment_analysis SET status = 'failed', last_error = ?, lease_token = NULL, lease_until = NULL WHERE session_id = ? AND question_index = ?",
                                   ("Restore the original transcription provider configuration to finish processing and cleanup.", row["session_id"], row["question_index"]))
                return {}
            token = identifier()
            if row["phase"] == "transcribe" and not row["cleanup_needed"]:
                work.update(provider_job=f"ims-audio-{row['session_id']}-{row['question_index']}-{row['digest'][:12]}",
                            provider_bucket=self.transcriber.bucket, provider_region=self.transcriber.region,
                            transcriber_id=self.transcriber.transcriber_id, cleanup_needed=int(self.transcriber.requires_cleanup))
            connection.execute("""UPDATE assessment_analysis SET status = 'running', lease_token = ?, lease_until = ?,
                provider_job = ?, provider_bucket = ?, provider_region = ?, transcriber_id = ?, cleanup_needed = ?
                WHERE session_id = ? AND question_index = ?""", (token, now + LEASE_SECONDS, work["provider_job"],
                    work["provider_bucket"], work["provider_region"], work["transcriber_id"], work["cleanup_needed"], row["session_id"], row["question_index"]))
            work["lease_token"] = token
            work["audio"] = blobs.read(connection, blobs.AUDIO, one(
                connection, f"SELECT {blobs.select_columns(connection, blobs.AUDIO)} FROM assessment_answers WHERE session_id = ? AND question_index = ?",
                (row["session_id"], row["question_index"]))) if row["phase"] == "transcribe" else b""
            return work

    def _finish(self, work, changes, *, event=None, finding=None):
        changes = dict(changes) | {"lease_token": None, "lease_until": None}
        with self.database.connect(write=True) as connection:
            values = list(changes.values())
            updated = connection.execute("UPDATE assessment_analysis SET " + ", ".join(key + " = ?" for key in changes) +
                                         " WHERE session_id = ? AND question_index = ? AND lease_token = ?",
                                         (*values, work["session_id"], work["question_index"], work["lease_token"]))
            if updated.rowcount and finding:
                # A follow-up finding is stored apart from the core score columns, in the same transaction as the row's completion.
                connection.execute("""INSERT INTO clarification_findings (session_id, question_index, criterion_id, outcome, quote, rationale, model_id, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(session_id, question_index) DO UPDATE SET criterion_id = excluded.criterion_id,
                    outcome = excluded.outcome, quote = excluded.quote, rationale = excluded.rationale, model_id = excluded.model_id,
                    created_at = excluded.created_at""",
                    (work["session_id"], work["question_index"], finding["criterion_id"] or "", finding["outcome"], finding["quote"],
                     finding["rationale"], finding["model_id"], timestamp()))
            if updated.rowcount and event:
                audit(connection, work["opening_id"], "system:assessment-worker", event, "Assessment answer processing",
                      None, {"session_id": work["session_id"], "question_index": work["question_index"],
                             "score": changes.get("score"), "requires_review": changes.get("requires_review")},
                      application_id=work["application_id"])

    def run_once(self):
        work = self._claim()
        if work is None:
            return False
        if not work:
            return True
        phase = work["phase"]
        try:
            job = AudioJob(work["provider_job"], work["mime_type"], work["audio"])
            if phase == "transcribe":
                result = self.transcriber.poll(job)
                if result is None:
                    self._finish(work, {"status": "queued", "next_at": self.clock() + 3, "failures": 0, "last_error": None})
                else:
                    transcription_review = result.requires_review if result.requires_review is not None else (
                        result.confidence is None or result.confidence < MIN_TRANSCRIPT_CONFIDENCE)
                    voices = getattr(result, "multiple_voices", None)
                    self._finish(work, {"status": "queued", "phase": "cleanup" if self.transcriber.requires_cleanup else "evaluate", "transcript": result.text,
                                        "confidence": result.confidence, "transcription_review": int(transcription_review),
                                        "voice_check": "unavailable" if voices is None else "multiple" if voices else "single",
                                        "next_at": 0, "failures": 0, "last_error": None})
            elif phase == "cleanup":
                self.transcriber.cleanup(job)
                if work["transcript"] is None:
                    self._finish(work, {"status": "failed", "phase": "transcribe", "cleanup_needed": 0, "next_at": 0},
                                 event="assessment.transcription_failed")
                else:
                    self._finish(work, {"status": "queued", "phase": "evaluate", "cleanup_needed": 0, "next_at": 0,
                                        "failures": 0, "last_error": None})
            elif phase == "evaluate" and work["question_index"] >= len(json.loads(work["questions"])):
                self._evaluate_follow_up(work)
            elif phase == "evaluate":
                transcript = work["transcript"] or ""
                question = planned_questions(work["questions"], work["question_plan"])[work["question_index"]]
                if transcript.strip():
                    with model_context(self.database, work["opening_id"], work["operation_id"], "assessment_evaluation"):
                        evaluated = self.evaluator(question["text"], question["rubric"], transcript)
                    result = validate_evaluation(evaluated.result, transcript)
                    model_id = evaluated.model_id
                else:
                    result = AnswerEvaluation(score=None, rationale="No reliable speech was transcribed. Listen to the recording before assigning a score.",
                                              evidence_quotes=[], strengths=[], gaps=[], requires_review=True)
                    model_id = None
                injected = suspected_injection(transcript)
                # A second speaker is a flag for a person to listen to, never a lower score.
                second_voice = work.get("voice_check") == "multiple"
                needs_review = result.requires_review or work["transcription_review"] or injected or second_voice
                evaluation = result.model_dump() | ({"injection_suspected": True} if injected else {}) | ({"multiple_voices": True} if second_voice else {})
                self._finish(work, {"status": "completed", "phase": "done", "evaluation": encode(evaluation), "score": result.score,
                                    "requires_review": int(needs_review), "model_id": model_id, "completed_at": timestamp(), "next_at": 0,
                                    "failures": 0, "last_error": None}, event="assessment.answer_evaluated")
        except TranscriptionRejected:
            self._finish(work, {"status": "queued" if self.transcriber.requires_cleanup else "failed",
                                "phase": "cleanup" if self.transcriber.requires_cleanup else "transcribe", "transcript": None, "next_at": 0,
                                "last_error": "Transcription failed. Inspect the recording and retry."})
        except Exception as error:
            failures = work["failures"] + 1
            code = getattr(error, "response", {}).get("Error", {}).get("Code") or type(error).__name__
            logger.warning("Assessment %s step failed (%s)", phase, code)
            self._finish(work, {"status": "failed" if failures >= 3 else "queued", "next_at": self.clock() + min(60, 3 ** failures),
                                "last_error": f"{phase.capitalize()} needs attention ({code[:100]}).", "failures": failures},
                         event="assessment.analysis_failed" if failures >= 3 else None)
        return True


    def _evaluate_follow_up(self, work):
        """Judge a follow-up answer against its criterion. The result goes to clarification_findings and never to the score."""
        transcript = work["transcript"] or ""
        extra = json.loads(work["clarifications"] or "[]")
        item = extra[work["question_index"] - len(json.loads(work["questions"]))]
        if transcript.strip():
            evaluate = getattr(self.evaluator, "follow_up", None)
            if evaluate is None:
                raise RuntimeError("No follow-up evaluator is configured.")
            with model_context(self.database, work["opening_id"], work["operation_id"], "clarification_evaluation"):
                found = evaluate(item["prompt"], item.get("rubric") or "", transcript)
            # The quote rule is enforced here as well, whatever the evaluator returned.
            quote = (found.quote or "").strip()
            if quote and " ".join(quote.casefold().split()) in " ".join(transcript.casefold().split()):
                outcome, rationale = found.outcome, found.rationale
            else:
                quote, outcome, rationale = None, "unclear", found.rationale if found.outcome == "unclear" else \
                    "The evaluation did not cite text from the transcript, so a person should read the answer."
            finding = {"criterion_id": item.get("criterion_id"), "outcome": outcome, "quote": quote or None,
                       "rationale": rationale, "model_id": found.model_id}
        else:
            finding = {"criterion_id": item.get("criterion_id"), "outcome": "unclear", "quote": None,
                       "rationale": "No reliable speech was transcribed. Listen to the recording.", "model_id": None}
        self._finish(work, {"status": "completed", "phase": "done", "evaluation": None, "score": None,
                            "requires_review": int(bool(work["transcription_review"])), "model_id": finding["model_id"],
                            "completed_at": timestamp(), "next_at": 0, "failures": 0, "last_error": None},
                     event="assessment.answer_evaluated", finding=finding)


def _analysis_rows(connection, session_id, *, follow_ups=False):
    """Per-answer analysis. Follow-up answers (indexes after the core questions) are left out unless asked for,
    so scoring, comparison, briefs and answer review only ever see core answers."""
    rows = _all_analysis_rows(connection, session_id)
    if follow_ups:
        return rows
    core = json.loads(one(connection, """SELECT v.questions FROM assessment_sessions s JOIN assessment_versions v ON v.id = s.assessment_id
                                         WHERE s.id = ?""", (session_id,))["questions"])
    return [row for row in rows if row["question_index"] < len(core)]


def _all_analysis_rows(connection, session_id):
    written = connection.execute("""SELECT a.*, s.username reviewer FROM assessment_text_answers a
        LEFT JOIN staff s ON s.id=a.reviewer_id WHERE session_id=? ORDER BY question_index""", (session_id,)).fetchall()
    if written:
        return [{"question_index": row["question_index"], "phase": "done", "status": "completed", "last_error": None,
                 "transcript": row["response"], "confidence": None, "score": None, "requires_review": True,
                 "model_id": None, "transcriber_id": "written_alternative", "transcription_review": False,
                 "completed_at": row["saved_at"], "reviewed_score": row["reviewed_score"], "review_reason": row["review_reason"],
                 "reviewed_at": row["reviewed_at"], "reviewer": row["reviewer"], "voice_check": "unavailable", "evaluation": None,
                 "response_mode": "text"} for row in written]
    rows = connection.execute("""SELECT a.*, r.score AS reviewed_score, r.justification AS review_reason, r.reviewed_at,
            staff.username AS reviewer FROM assessment_analysis a
            LEFT JOIN assessment_answer_reviews r ON r.session_id = a.session_id AND r.question_index = a.question_index
            LEFT JOIN staff ON staff.id = r.reviewer_id WHERE a.session_id = ? ORDER BY a.question_index""", (session_id,))
    return [{key: row[key] for key in ("question_index", "phase", "status", "last_error", "transcript", "confidence", "score",
                                       "requires_review", "model_id", "transcriber_id", "transcription_review", "completed_at", "reviewed_score", "review_reason", "reviewed_at", "reviewer",
                                       "voice_check")}
            | {"evaluation": json.loads(row["evaluation"]) if row["evaluation"] else None} for row in rows]


def _session_round(connection, opening_id, session_id):
    return one(connection, """SELECT v.round_id FROM assessment_sessions s JOIN assessment_versions v ON v.id = s.assessment_id
                              WHERE s.id = ? AND s.opening_id = ?""", (session_id, opening_id))["round_id"]


def _comparison(connection, opening, round_id=None, *, members=None):
    round_ = voice_round(connection, opening, round_id)
    published = _latest_version(connection, opening, published=True, round_id=round_["id"]) if round_ else None
    if published is None:
        return {"assessment_id": None, "round_id": round_["id"] if round_ else None, "candidates": [], "recommended": [], "approved": None,
                "snapshot": None, "tie_at_cutoff": False, "finalist_count": version_settings(None)["finalist_count"]}
    questions = json.loads(published["questions"])
    finalist_count = version_settings(published)["finalist_count"]
    candidates = []
    members = members if members is not None else {}
    # Ranking depends on the rounds before this one. It must not depend on its own approval.
    earlier = [row for row in active_rounds(connection, opening) if row["position"] < round_["position"]]
    for session in connection.execute("SELECT * FROM assessment_sessions WHERE assessment_id = ? ORDER BY rowid", (published["id"],)):
        application = application_for(connection, opening["id"], session["application_id"])
        decision = _shortlist_decision(connection, opening, application)
        prior = progress(connection, opening, application, rounds=earlier, members=members)
        if (decision is None or decision["id"] != session["decision_id"]
                or prior["outcome"] != "ready_for_final_review"):
            continue
        answers = _analysis_rows(connection, session["id"])
        scores = [answer["reviewed_score"] if answer["reviewed_score"] is not None else
                  answer["score"] if answer["status"] == "completed" and not answer["requires_review"] else None for answer in answers]
        # A timed question left unanswered when its time ran out counts as 0 and is shown as missed.
        timed = version_settings(published)["prep_seconds"] is not None
        missed = sorted(set(range(len(questions))) - {answer["question_index"] for answer in answers}) if session["submitted_at"] and timed else []
        ready = bool(session["submitted_at"]) and len(scores) + len(missed) == len(questions) and all(score is not None for score in scores)
        score = round(sum(scores) / len(questions), 2) if ready else None
        # Follow-up answers are reported apart and never enter the score, ranking, readiness or snapshot.
        found = {row["question_index"]: row for row in connection.execute(
            "SELECT * FROM clarification_findings WHERE session_id = ?", (session["id"],))}
        given = {row["question_index"]: row for row in _analysis_rows(connection, session["id"], follow_ups=True)}
        follow_ups = []
        for offset, item in enumerate(json.loads(session["clarifications"] or "[]")):
            index = len(questions) + offset
            answer, finding = given.get(index), found.get(index)
            follow_ups.append({"question_index": index, "criterion_id": item.get("criterion_id"), "label": item.get("label"),
                               "prompt": item.get("prompt"),
                               "unanswered": answer is None or not (answer["transcript"] or "").strip() and answer["status"] != "failed",
                               "transcript": answer["transcript"] if answer else None,
                               "outcome": finding["outcome"] if finding else None, "quote": finding["quote"] if finding else None,
                               "rationale": finding["rationale"] if finding else None})
        candidates.append({"session_id": session["id"], "application_id": application["id"], "name": application["name"],
                           "follow_ups": follow_ups,
                           "submitted_at": session["submitted_at"], "score": score, "answers": answers, "rank": None, "missed": missed,
                           "questions": planned_questions(published["questions"], session["question_plan"]),
                           "identity": identity_summary(connection, session, published),
                           "blocked_by_round_id": prior["blocked_by_round_id"]})
    candidates.sort(key=lambda item: (item["score"] is None, -(item["score"] or 0), item["name"].casefold(), item["session_id"]))
    ranked = [candidate for candidate in candidates if candidate["score"] is not None]
    for index, candidate in enumerate(ranked):
        candidate["rank"] = index + 1 if index == 0 or ranked[index - 1]["score"] != candidate["score"] else ranked[index - 1]["rank"]
    # Recommend the top N. When candidates tie across the cutoff, recommend only those clearly above it and
    # leave the tied places to the hiring manager.
    cutoff = finalist_count - 1
    tie = len(ranked) > finalist_count and ranked[cutoff]["score"] == ranked[finalist_count]["score"]
    recommended = [candidate["session_id"] for candidate in ranked[:finalist_count]
                   if not tie or candidate["score"] > ranked[cutoff]["score"]]
    snapshot = hashlib.sha256(encode({"assessment_id": published["id"], "candidates": [{
        "session_id": item["session_id"], "score": item["score"], "submitted_at": item["submitted_at"],
        "review": [(answer["question_index"], answer["status"], answer["completed_at"], answer["reviewed_at"], answer["reviewed_score"]) for answer in item["answers"]],
    } for item in candidates]}).encode()).hexdigest()
    previous = connection.execute("SELECT * FROM assessment_finalist_approvals WHERE assessment_id = ? ORDER BY rowid DESC LIMIT 1", (published["id"],)).fetchone()
    approved = None
    if previous:
        approved_members = [dict(row) for row in connection.execute(
                        """SELECT f.session_id, f.rank, f.score, s.application_id, a.name FROM assessment_finalists f
                            JOIN assessment_sessions s ON s.id = f.session_id JOIN applications a ON a.id = s.application_id
                            WHERE f.approval_id = ? ORDER BY f.rank""", (previous["id"],))]
        approved = {"id": previous["id"], "approved_at": previous["approved_at"], "justification": previous["justification"],
                    "snapshot_current": previous["snapshot"] == snapshot and not finalist_identity_problems(
                        connection, [(item["session_id"], item["name"]) for item in approved_members]),
                    "members": approved_members}
    return {"assessment_id": published["id"], "round_id": round_["id"], "revision": published["revision"], "questions": questions, "candidates": candidates,
            "recommended": recommended, "approved": approved, "snapshot": snapshot, "tie_at_cutoff": tie,
            "finalist_count": finalist_count}


class AssessmentAnalysis:
    def __init__(self, database):
        self.database = database

    def comparison(self, actor, opening_id, round_id=None):
        with self.database.connect() as connection:
            return _comparison(connection, opening_for(connection, opening_id, actor), round_id)

    def retry(self, actor, opening_id, session_id, question_index, justification):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor)
            session = one(connection, "SELECT * FROM assessment_sessions WHERE id = ? AND opening_id = ?", (session_id, opening_id))
            row = one(connection, "SELECT * FROM assessment_analysis WHERE session_id = ? AND question_index = ?", (session_id, question_index))
            if row["status"] != "failed" or (opening["state"] != "active" and not row["cleanup_needed"]):
                raise WorkflowError(409, "Only failed assessment processing or cleanup can be retried.")
            connection.execute("UPDATE assessment_analysis SET status = 'queued', failures = 0, next_at = 0, last_error = NULL WHERE session_id = ? AND question_index = ?",
                               (session_id, question_index))
            audit(connection, opening_id, actor, "assessment.analysis_retried", justification, None,
                  {"session_id": session_id, "question_index": question_index}, application_id=session["application_id"])
            round_id = _session_round(connection, opening_id, session_id)
        return self.comparison(actor, opening_id, round_id)

    def review(self, actor, opening_id, session_id, question_index, score, justification, expected_reviewed_at=None):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"active"})
            round_id = _session_round(connection, opening_id, session_id)
            current = _comparison(connection, opening, round_id)
            candidate = next((item for item in current["candidates"] if item["session_id"] == session_id), None)
            answer = next((item for item in candidate["answers"] if item["question_index"] == question_index), None) if candidate else None
            if not answer or not (answer["status"] == "completed" or (answer["status"] == "failed" and answer["phase"] == "evaluate")):
                raise WorkflowError(409, "Review a completed or failed evaluation for the current assessment.")
            if answer["reviewed_at"] != expected_reviewed_at:
                raise WorkflowError(409, "The reviewed score has changed. Refresh and review the current evaluation.")
            previous = answer["reviewed_score"] if answer["reviewed_score"] is not None else answer["score"]
            if answer.get("response_mode") == "text":
                if not candidate["submitted_at"]:
                    raise WorkflowError(409, "Review written responses after the candidate submits.")
                connection.execute("""UPDATE assessment_text_answers SET reviewed_score=?,reviewer_id=?,review_reason=?,reviewed_at=?
                    WHERE session_id=? AND question_index=?""", (score, actor, justification, datetime.now(timezone.utc).isoformat(), session_id, question_index))
            else:
                connection.execute("""INSERT INTO assessment_answer_reviews VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(session_id, question_index) DO UPDATE SET score = excluded.score, reviewer_id = excluded.reviewer_id,
                justification = excluded.justification, reviewed_at = excluded.reviewed_at""",
                (session_id, question_index, score, actor, justification, datetime.now(timezone.utc).isoformat()))
            audit(connection, opening_id, actor, "assessment.score_reviewed", justification, {"score": previous},
                  {"session_id": session_id, "question_index": question_index, "score": score}, application_id=candidate["application_id"])
        return self.comparison(actor, opening_id, round_id)

    def approve(self, actor, opening_id, snapshot, session_ids, justification, round_id=None):
        with self.database.connect(write=True) as connection:
            opening = opening_for(connection, opening_id, actor, "hiring_manager")
            check_opening_state(opening, {"active"})
            comparison = _comparison(connection, opening, round_id)
            if comparison["snapshot"] != snapshot or comparison["assessment_id"] is None:
                raise WorkflowError(409, "The assessment ranking changed. Refresh and review the current evidence.")
            ready = [item for item in comparison["candidates"] if item["score"] is not None]
            selected = [item for item in ready if item["session_id"] in session_ids]
            expected = min(comparison["finalist_count"], len(ready))
            if expected == 0 or len(set(session_ids)) != len(session_ids) or len(selected) != expected or len(session_ids) != expected:
                raise WorkflowError(422, f"Select exactly {expected} eligible scored candidate{'s' if expected != 1 else ''} "
                                         "from the current ranking.")
            if any(item["blocked_by_round_id"] for item in selected):
                raise WorkflowError(409, "Review and reapprove the earlier voice round before approving these candidates.")
            unchecked = finalist_identity_problems(connection, [(item["session_id"], item["name"]) for item in selected])
            if unchecked:
                raise WorkflowError(409, "Review identity evidence first. Each finalist checked with photos needs a Consistent identity review: "
                                         + ", ".join(unchecked) + ".")
            if comparison["approved"] and comparison["approved"]["snapshot_current"] and {item["session_id"] for item in comparison["approved"]["members"]} == set(session_ids):
                return comparison
            if comparison["approved"]:
                # Approving a different shortlist takes people out of the next round. Refuse if any of them has started it.
                dropped = {item["application_id"] for item in comparison["approved"]["members"]} - {item["application_id"] for item in selected}
                if dropped and _started_after(connection, opening, comparison["round_id"], dropped):
                    raise WorkflowError(409, "A candidate you are removing has already started the next round.")
            approval_id = identifier()
            connection.execute("INSERT INTO assessment_finalist_approvals VALUES (?, ?, ?, ?, ?, ?, ?)",
                               (approval_id, opening_id, comparison["assessment_id"], snapshot, actor, timestamp(), justification))
            for index, item in enumerate(selected, 1):
                connection.execute("INSERT INTO assessment_finalists VALUES (?, ?, ?, ?)", (approval_id, item["session_id"], index, item["score"]))
            audit(connection, opening_id, actor, "assessment.finalists_approved", justification, None,
                  {"approval_id": approval_id, "application_ids": [item["application_id"] for item in selected], "assessment_id": comparison["assessment_id"],
                   "round_id": comparison["round_id"]})
        return self.comparison(actor, opening_id, comparison["round_id"])


def _started_after(connection, opening, round_id, application_ids):
    """True when any of these candidates has a session or decision in a round after this one."""
    later = [row["id"] for row in connection.execute(
        """SELECT id FROM hiring_rounds WHERE plan_id = ? AND position > (SELECT position FROM hiring_rounds WHERE id = ?)""",
        (opening["active_plan_id"], round_id))]
    if not later:
        return False
    marks, ids = ",".join("?" * len(later)), list(application_ids)
    people = ",".join("?" * len(ids))
    return connection.execute(
        f"""SELECT EXISTS (SELECT 1 FROM assessment_sessions s JOIN assessment_versions v ON v.id = s.assessment_id
                           WHERE v.round_id IN ({marks}) AND s.application_id IN ({people}))
            OR EXISTS (SELECT 1 FROM round_decisions WHERE round_id IN ({marks}) AND application_id IN ({people}))
            OR EXISTS (SELECT 1 FROM round_sessions WHERE round_id IN ({marks}) AND application_id IN ({people}))
            OR EXISTS (SELECT 1 FROM interview_bookings WHERE round_id IN ({marks}) AND application_id IN ({people})
                       AND (slot_id IS NOT NULL OR expires_at > ?))""",
        (*later, *ids, *later, *ids, *later, *ids, *later, *ids, time.time())).fetchone()[0]
