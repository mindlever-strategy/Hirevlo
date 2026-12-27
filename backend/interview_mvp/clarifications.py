"""Choose follow-up questions for criteria that screening left unknown.

Pure functions: the result depends only on the unknowns and the approved evidence guide.
No model is called and no personal field of the application is read.
"""
from dataclasses import dataclass
import hashlib
import json

from .profile_schema import GuideEntry, JobProfile, guide_criteria


MAX_FOLLOW_UPS = 3
MAX_QUESTIONS = 10      # the limit on a whole round, core and follow-up questions together
UNKNOWN = "insufficient_evidence"
KIND_RANK = {"mandatory": 0, "competency": 1}


@dataclass(frozen=True)
class Unknown:
    criterion_id: str
    kind: str                  # "mandatory" or "competency"
    weight: int                # competency weight, 0 for mandatory
    label: str


@dataclass(frozen=True)
class Question:
    criterion_id: str
    label: str
    prompt: str                # copied from the guide entry, never reworded
    rubric: str                # built from the label and equivalents
    result_id: str
    guide_digest: str          # hash of the entry, for later explanation


@dataclass(frozen=True)
class Selection:
    questions: list[Question]
    not_asked: int


def _field(item, name, default=None):
    return item.get(name, default) if isinstance(item, dict) else getattr(item, name, default)


def _usable_entries(profile: JobProfile) -> dict[str, GuideEntry]:
    """Guide entries that name a current mandatory or competency criterion and carry a prompt."""
    criteria = guide_criteria(profile)
    entries = {}
    for entry in profile.evidence_guide:
        if (entry.criterion_id in criteria and entry.label == criteria[entry.criterion_id]
                and entry.prompt.strip() and entry.criterion_id not in entries):
            entries[entry.criterion_id] = entry
    return entries


def _kind(criterion_id: str) -> str | None:
    kind = criterion_id.rsplit("-", 1)[0]
    return kind if kind in KIND_RANK else None


def _position(order: dict[str, int], criterion_id: str) -> int:
    return order.get(criterion_id, len(order))


def _digest(entry: GuideEntry) -> str:
    text = json.dumps(entry.model_dump(), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _rubric(entry: GuideEntry) -> str:
    text = f"Criterion: {entry.label}."
    if entry.equivalents:
        text += " Equivalent wordings: " + "; ".join(entry.equivalents) + "."
    return text


def unknowns(result, profile: JobProfile) -> list[Unknown]:
    """Mandatory and competency criteria with no usable evidence and an approved prompt to ask."""
    entries = _usable_entries(profile)
    weights = {f"competency-{index}": item.weight or 0 for index, item in enumerate(profile.competencies, 1)}
    found, seen = [], set()
    for finding in _field(result, "findings", []) or []:
        criterion_id = _field(finding, "criterion_id")
        if (_field(finding, "outcome") != UNKNOWN or criterion_id in seen
                or criterion_id not in entries or _kind(criterion_id) is None):
            continue
        seen.add(criterion_id)
        kind = _kind(criterion_id)
        found.append(Unknown(criterion_id, kind, weights.get(criterion_id, 0) if kind == "competency" else 0,
                             entries[criterion_id].label))
    return found


def select(found: list[Unknown], profile: JobProfile, result_id: str, core_count: int) -> Selection:
    """Mandatory first, then higher weight, then criterion order. At most three and at most 10 - core_count."""
    entries = _usable_entries(profile)
    order = {criterion_id: index for index, criterion_id in enumerate(guide_criteria(profile))}
    unique = {item.criterion_id: item for item in found if item.criterion_id in entries}
    ranked = sorted(unique.values(), key=lambda item: (
        KIND_RANK.get(item.kind, len(KIND_RANK)), -item.weight, _position(order, item.criterion_id), item.criterion_id,
    ))
    room = max(0, min(MAX_FOLLOW_UPS, MAX_QUESTIONS - core_count))
    questions = [
        Question(criterion_id=item.criterion_id, label=entries[item.criterion_id].label,
                 prompt=entries[item.criterion_id].prompt, rubric=_rubric(entries[item.criterion_id]),
                 result_id=result_id, guide_digest=_digest(entries[item.criterion_id]))
        for item in ranked[:room]
    ]
    return Selection(questions=questions, not_asked=len(ranked) - len(questions))
