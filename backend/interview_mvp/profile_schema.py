import json
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError


Line = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Paragraph = Annotated[str, StringConstraints(strip_whitespace=True, max_length=4000)]
LINES = {"responsibilities", "mandatory", "preferred"}
TEXT = {"role_summary", "experience", "availability"}
AREAS = ("role_summary", "responsibilities", "mandatory", "preferred", "competencies", "experience", "availability")
QUESTIONS = {
    "role_summary": "What outcome should this hire own in the first three months?",
    "responsibilities": "Which day-to-day responsibilities should be listed in the job description?",
    "mandatory": "Which qualifications must candidates meet to be shortlisted?",
    "preferred": "Which qualifications are useful but optional? Confirm if there are none.",
    "competencies": "What should reviewers evaluate, and how should they divide the 100 points?",
    "experience": "What relevant experience or equivalent evidence would satisfy this role?",
    "availability": "What start date, working hours, or availability constraints apply?",
}
PROTECTED = (r"\b(?:age|aged|gender|male|female|married|marital|children|pregnan\w*|religio\w*|caste|nationality|disabilit\w*|"
             r"date of birth|sexual orientation|ethnicity|race(?! condition))\b")


# Health is protected in candidate-facing prompts only. Job text may legitimately name a field such as "health care",
# so the shared PROTECTED pattern (also used on requirements and generated content) is left unchanged.
PROTECTED_IN_PROMPTS = PROTECTED + r"|\bhealth\b"


class ProfilePart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Competency(ProfilePart):
    name: Line = ""
    evidence: Line = ""
    weight: int | None = None


class Clarification(ProfilePart):
    field: Line
    question: Line
    answer: Line = ""


class ScreeningPolicy(ProfilePart):
    shortlist_min_score: Annotated[int, Field(ge=1, le=100)] = 75
    minimum_coverage: Annotated[int, Field(ge=1, le=100)] = 80
    reject_on_mandatory_gap: bool = True


class GuideEntry(ProfilePart):
    criterion_id: Line
    label: Line
    equivalents: list[Line] = Field(default_factory=list, max_length=12)
    prompt: Line = ""


class JobProfile(ProfilePart):
    role_summary: Paragraph = ""
    responsibilities: list[Line] = Field(default_factory=list, max_length=30)
    mandatory: list[Line] = Field(default_factory=list, max_length=30)
    preferred: list[Line] = Field(default_factory=list, max_length=30)
    competencies: list[Competency] = Field(default_factory=list, max_length=30)
    experience: Paragraph = ""
    availability: Paragraph = ""
    clarifications: list[Clarification] = Field(default_factory=list, max_length=30)
    screening_policy: ScreeningPolicy = Field(default_factory=ScreeningPolicy)
    evidence_guide: list[GuideEntry] = Field(default_factory=list, max_length=60)


def normalized(value: str) -> str:
    return " ".join(re.findall(r"\w+", value.casefold()))


def clarification_key(item: Clarification):
    return item.field, normalized(item.question)


def profile_from_record(content: str) -> tuple[JobProfile, bool]:
    data = json.loads(content)
    if not isinstance(data, dict) or not all(key in data for key in AREAS):
        return JobProfile(role_summary=str(data.get("notes", ""))[:4000] if isinstance(data, dict) else ""), True
    try:
        return JobProfile.model_validate(data), False
    except ValidationError:
        return JobProfile(), True


def ambiguity_questions(profile: JobProfile) -> list[Clarification]:
    gaps = set()
    for name in ("role_summary", "responsibilities", "experience", "availability"):
        if not getattr(profile, name):
            gaps.add(name)
    if not profile.mandatory and not profile.preferred:
        gaps.update(("mandatory", "preferred"))
    if not profile.competencies or any(item.weight is None or not item.evidence for item in profile.competencies):
        gaps.add("competencies")
    if re.search(r"\b(some|adequate|a few|a couple of|significant|reasonable)\b", profile.experience, flags=re.I):
        gaps.add("experience")
    if re.fullmatch(r"asap\.?|soon\.?|tbd\.?|immediately\.?", profile.availability, flags=re.I):
        gaps.add("availability")
    questions = [Clarification(field=name, question=QUESTIONS[name]) for name in AREAS if name in gaps]
    preferred = {normalized(item) for item in profile.preferred}
    for item in profile.mandatory:
        if normalized(item) and normalized(item) in preferred:
            questions.append(Clarification(
                field="mandatory", question=f"Should “{item[:425]}” be mandatory or preferred?",
            ))
    return questions


def prompt_problems(prompt: str) -> list[str]:
    prompt = prompt.strip()
    if not prompt:
        return []
    problems = []
    if prompt.count("?") != 1 or not prompt.endswith("?"):
        problems.append("Write the prompt as exactly one question ending with a question mark.")
    if len(prompt) > 300:
        problems.append("Keep the prompt to 300 characters or fewer.")
    found = re.search(PROTECTED_IN_PROMPTS, prompt, re.I)
    if found:
        problems.append(f"Remove the personal characteristic “{found.group()}” from the prompt.")
    return problems


def guide_criteria(profile: JobProfile) -> dict[str, str]:
    criteria = {f"mandatory-{index}": label for index, label in enumerate(profile.mandatory, 1)}
    criteria.update({f"competency-{index}": item.name for index, item in enumerate(profile.competencies, 1)})
    return criteria


def guide_issues(profile: JobProfile) -> list[str]:
    criteria = guide_criteria(profile)
    issues, seen = [], set()
    for entry in profile.evidence_guide:
        name = entry.label[:80] or entry.criterion_id
        if entry.criterion_id not in criteria:
            issues.append(f"Evidence guide entry “{name}” does not match a mandatory qualification or competency.")
            continue
        if entry.label != criteria[entry.criterion_id]:
            issues.append(f"Evidence guide entry “{name}” no longer matches its criterion “{criteria[entry.criterion_id][:80]}”.")
        if entry.criterion_id in seen:
            issues.append(f"Evidence guide has more than one entry for “{name}”.")
        seen.add(entry.criterion_id)
        issues.extend(f"Evidence guide entry “{name}”: {problem}" for problem in prompt_problems(entry.prompt))
    return issues


def approval_issues(profile: JobProfile) -> list[str]:
    issues = []
    for field, label in (("role_summary", "role summary"), ("experience", "experience requirements"),
                         ("availability", "availability requirements")):
        if not getattr(profile, field):
            issues.append(f"Specify {label}.")
    if not any(profile.responsibilities):
        issues.append("Add at least one responsibility.")
    if not any(profile.mandatory + profile.preferred):
        issues.append("Add at least one mandatory or preferred qualification.")
    mandatory = {normalized(item) for item in profile.mandatory if normalized(item)}
    preferred = {normalized(item) for item in profile.preferred if normalized(item)}
    if mandatory & preferred:
        issues.append("A qualification cannot be listed as both mandatory and preferred.")
    if len(mandatory) != len(profile.mandatory) or len(preferred) != len(profile.preferred):
        issues.append("Remove blank or duplicate qualifications within each list.")
    names = [normalized(item.name) for item in profile.competencies]
    if not names or not all(names) or len(set(names)) != len(names):
        issues.append("Provide at least one competency and use a distinct name for each.")
    if any(not item.evidence for item in profile.competencies):
        issues.append("Specify the evidence reviewers should look for for each competency.")
    weights = [item.weight for item in profile.competencies]
    if not weights or any(weight is None or weight < 1 or weight > 100 for weight in weights):
        issues.append("Set each competency weight to a whole number from 1 to 100.")
    elif sum(weights) != 100:
        issues.append("Competency weights must total 100.")
    if any(not item.field or not item.question or not item.answer for item in profile.clarifications):
        issues.append("Answer all open clarification questions before approving.")
    if any(item.field in {"experience", "availability"} and getattr(profile, item.field)
           for item in ambiguity_questions(profile)):
        issues.append("Replace vague experience or availability language with the agreed requirement.")
    issues.extend(guide_issues(profile))
    return issues


def merged_questions(proposed: list[Clarification], required: list[Clarification]) -> list[Clarification]:
    questions = {}
    for item in required + proposed:
        if item.question and item.field and clarification_key(item) not in questions:
            questions[clarification_key(item)] = item
    return list(questions.values())[:30]
