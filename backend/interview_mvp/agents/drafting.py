"""Draft, check, repair: how an agent writes something structured without tools.

The model writes, plain code checks, and the problems go back to the model at most twice. A draft that still has problems
is returned with them, so the caller decides whether a person may see it flagged or not at all.
"""

import json

from ..model_client import ModelOutputError, structured_converse

ATTEMPTS = 3
SHAPE = "That was not valid. Return exactly one JSON object in the shape described, and nothing else."


def text(role, value):
    return {"role": role, "content": [{"text": value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}]}


def _repair(task, draft, problems):
    return [text("user", task), text("assistant", draft.model_dump(mode="json")),
            text("user", "Fix these problems and return the whole JSON object again:\n- " + "\n- ".join(problems[:20]))]


def draft_until_clean(converse, model_id, answer_model, system, task, problems_with, *, attempts=ATTEMPTS, max_tokens=4000):
    """Returns (draft or None, problems left). A failed call propagates: the queue retries it."""
    messages = [text("user", task)]
    draft, problems = None, ["The model returned nothing usable."]
    for _ in range(attempts):
        try:
            candidate = structured_converse(converse, answer_model, modelId=model_id, system=[{"text": system}], messages=messages,
                                            inferenceConfig={"temperature": 0, "maxTokens": max_tokens})
        except ModelOutputError:
            raise
        except ValueError:
            # Not the shape we asked for. The reply itself is not echoed back; ask again with a hint. An earlier draft and what
            # was wrong with it are kept, or the next attempt would start over and make the same mistakes.
            if draft is None:
                messages = [text("user", task), text("assistant", "{}"), text("user", SHAPE)]
            else:
                messages = _repair(task, draft, problems)
                messages[-1]["content"].append({"text": "You already tried to fix them once. " + SHAPE})
            continue
        draft, problems = candidate, problems_with(candidate)
        if not problems:
            break
        messages = _repair(task, draft, problems)
    return draft, problems
