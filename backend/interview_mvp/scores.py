"""Phase C: one comparable 0-100 score per round, and a weighted overall score per candidate.

The overall score only summarises; it never moves anyone on. Rounds without a score (resume screen,
knock-out questions, manual steps, or work not yet marked) are left out rather than counted as zero, and
the result says how much of the plan's weight it covers.
"""

import json

from .database import WorkflowError, audit


def _scorecard_score(scorecard):
    values = list(scorecard.values())
    return round((sum(values) / len(values) - 1) * 25, 2)  # 1-5 ratings mapped onto 0-100


def round_scores(connection, opening, rounds):
    """{application_id: {round_id: score}} for every scored round of the opening's active plan."""
    from .assessment_analysis import _comparison
    from .rounds import _summary
    scores = {}
    for round_ in rounds:
        if round_["kind"] == "async_voice":
            for candidate in _comparison(connection, opening, round_["id"])["candidates"]:
                if candidate["score"] is not None:
                    scores.setdefault(candidate["application_id"], {})[round_["id"]] = candidate["score"]
        elif round_["kind"] in {"written_test", "take_home"}:
            for session in connection.execute("SELECT * FROM round_sessions WHERE round_id = ?", (round_["id"],)):
                content = json.loads(connection.execute("SELECT content FROM round_content WHERE id = ?", (session["content_id"],)).fetchone()[0])
                score = _summary(connection, session, round_["kind"], content).get("score")
                if score is not None:
                    scores.setdefault(session["application_id"], {})[round_["id"]] = score
        elif round_["kind"] == "live_interview":
            for decision in connection.execute("""SELECT application_id, scorecard FROM round_decisions d WHERE round_id = ? AND scorecard IS NOT NULL
                    AND rowid = (SELECT rowid FROM round_decisions WHERE application_id = d.application_id AND round_id = d.round_id
                                 ORDER BY decided_at DESC, rowid DESC LIMIT 1)""", (round_["id"],)):
                scores.setdefault(decision["application_id"], {})[round_["id"]] = _scorecard_score(json.loads(decision["scorecard"]))
    return scores


def overall(rounds, scores):
    weights = {round_["id"]: round_["weight"] for round_ in rounds if round_["weight"]}
    total = sum(weights.values())
    counted = {round_id: weight for round_id, weight in weights.items() if round_id in scores}
    if not counted:
        return {"overall": None, "weight_covered": 0}
    value = sum(scores[round_id] * weight for round_id, weight in counted.items()) / sum(counted.values())
    return {"overall": round(value, 2), "weight_covered": round(sum(counted.values()) * 100 / total)}


def set_weights(connection, opening, rounds, weights, actor, justification, expected_weights=None):
    by_id = {round_["id"]: round_ for round_ in rounds}
    if set(weights) - set(by_id):
        raise WorkflowError(404, "Round not found in this opening's hiring plan.")
    if any(value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 100) for value in weights.values()):
        raise WorkflowError(422, "Weights are whole numbers from 0 to 100.")
    previous = {round_id: by_id[round_id]["weight"] for round_id in weights}
    if expected_weights is None:
        expected_weights = dict.fromkeys(weights)
    if previous != expected_weights:
        raise WorkflowError(409, "Round weights changed. Refresh and review the current weights.")
    for round_id, value in weights.items():
        connection.execute("UPDATE hiring_rounds SET weight = ? WHERE id = ?", (value, round_id))
    audit(connection, opening["id"], actor, "plan.weights_changed", justification, {"weights": previous}, {"weights": weights})
