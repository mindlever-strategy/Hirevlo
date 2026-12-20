from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .injection import INJECTION_REASON, suspected_injection
from .profile_schema import JobProfile, ScreeningPolicy
from .resume_profile import EMAIL, PHONE, ResumeProfile, relevant_months


OUTCOME = Literal["met", "partially_met", "demonstrated_gap", "insufficient_evidence"]
DISPOSITION = Literal["shortlist", "manual_review", "reject"]
CriteriaKind = Literal["mandatory", "preferred", "competency"]
ContactPattern = re.compile(
    r"\b(?:date of birth|birth\s*date|age|sex|gender|pronouns?|marital status|nationality|"
    r"ethnicity|race|religion|disability|citizenship|home address|postal address|passport|ssn)\b",
    re.I,
)
AGE = re.compile(r"\b\d{1,3}\s*[- ]?\s*years?\s+old\b", re.I)
WORDS = re.compile(r"[a-z0-9]+(?:[+#]+)?", re.I)
GENERIC = set((
    "a an and or the of in to for with on using demonstrated demonstrate strong knowledge experience "
    "ability expertise proficiency proficient hands practical minimum at least required preferred years year"
).split())


class ScreeningFailure(Exception):
    """An error that can be shown to a recruiter and retried."""


class ScreeningPart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Criterion(ScreeningPart):
    id: str
    kind: CriteriaKind
    label: str
    expected_evidence: str = ""
    weight: int = 0


class ScreeningEvidence(ScreeningPart):
    id: str
    field: str
    location: str
    excerpt: str
    document_id: str | None = None


class Finding(ScreeningPart):
    criterion_id: str
    outcome: OUTCOME
    evidence_ids: list[str] = Field(default_factory=list, max_length=8)
    rationale: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=600)]


class FindingSet(ScreeningPart):
    findings: list[Finding] = Field(max_length=90)


class ScreeningResult(ScreeningPart):
    recommendation: DISPOSITION
    score: float | None
    coverage: float
    reasons: list[str]
    criteria: list[Criterion]
    evidence: list[ScreeningEvidence]
    findings: list[Finding]
    policy: ScreeningPolicy
    approved_policy: bool
    source: str


@dataclass(frozen=True)
class Evaluation:
    findings: FindingSet
    source: str


def screening_criteria(profile: JobProfile):
    qualifications = [
        Criterion(id=f"{kind}-{index}", kind=kind, label=label)
        for kind in ("mandatory", "preferred")
        for index, label in enumerate(getattr(profile, kind), 1)
    ]
    return qualifications + [
        Criterion(id=f"competency-{index}", kind="competency", label=competency.name,
                  expected_evidence=competency.evidence, weight=competency.weight)
        for index, competency in enumerate(profile.competencies, 1)
    ]


def sanitized(text, profile):
    for identity in (profile.values.name, profile.values.email, profile.values.phone):
        if identity and len(identity) > 1:
            text = re.sub(r"(?<!\w)" + re.escape(identity) + r"(?!\w)", "", text, flags=re.I)
    text = EMAIL.sub("", text)
    text = PHONE.sub("", text)
    text = AGE.sub("", text)
    # Drop lines explicitly about personal characteristics. Job evidence remains visible in the original resume.
    return "" if ContactPattern.search(text) else " ".join(text.split())


def screening_evidence(profile: ResumeProfile, document_id: str, revision: int):
    sources = []
    seen = set()
    fields = ("experience", "skills", "projects", "certifications", "education")
    for field in fields:
        references = profile.evidence.get(field, [])
        for reference in references:
            excerpt = sanitized(reference.excerpt, profile)
            if not excerpt or (field, reference.location, excerpt) in seen:
                continue
            seen.add((field, reference.location, excerpt))
            sources.append(ScreeningEvidence(
                id=f"e{len(sources) + 1}", field=field, location=reference.location,
                excerpt=excerpt, document_id=document_id,
            ))
        if field in profile.corrected_fields:
            # The current values were verified by a recruiter. Keep manual evidence visibly distinct.
            corrected = getattr(profile.values, field)
            for value in corrected:
                text = value.role if field == "experience" else value
                excerpt = sanitized(text, profile)
                if excerpt and (field, None, excerpt) not in seen:
                    seen.add((field, None, excerpt))
                    sources.append(ScreeningEvidence(
                        id=f"e{len(sources) + 1}", field=field,
                        location=f"Verified profile revision {revision}", excerpt=excerpt,
                    ))
    for role in profile.values.experience:
        label = sanitized(role.role, profile)
        if label and role.start and (role.end or role.current):
            relevance = {True: "relevant to this role", False: "not relevant to this role", None: "relevance unconfirmed"}
            sources.append(ScreeningEvidence(
                id=f"e{len(sources) + 1}", field="experience", location=f"Verified profile revision {revision}",
                excerpt=f"{label} · {role.start} to {role.end or 'present'} · {relevance[role.relevant]}",
            ))
    duration = relevant_months(profile.values.experience)
    if duration["months"]:
        qualification = "At least " if duration["incomplete"] else ""
        sources.append(ScreeningEvidence(
            id=f"e{len(sources) + 1}", field="experience", location=f"Verified profile revision {revision}",
            excerpt=f"{qualification}{duration['months']} non-overlapping months of verified relevant experience.",
        ))
    return sources


def tokens(text):
    return {word.lower() for word in WORDS.findall(text)} - GENERIC


def explicit_gap(criterion, excerpt):
    """Recognize an explicit statement of absence for the same qualification."""
    anchors = tokens(criterion.label)
    if not anchors:
        return False
    negatives = (
        r"\b(?:no|without|lacks?)\s+([^,.;|\n]{1,95})",
        r"\b(?:never|not)\s+(?:used|worked with|worked in|provided|done|earned|held)\s+([^,.;|\n]{1,80})",
        r"\b0\s+(?:years?|months?)\s+(?:of\s+)?([^,.;|\n]{1,80})",
    )
    for pattern in negatives:
        for match in re.finditer(pattern, excerpt, flags=re.I):
            clause = re.split(r"\b(?:but|however|although|except)\b", match[1], maxsplit=1, flags=re.I)[0]
            non_applicant_context = re.search(r"\b(?:required|necessary|needed|issues?|problems?)\b", clause, re.I)
            if anchors <= tokens(clause) and not non_applicant_context:
                return True
    return False


def local_evaluate(criteria, evidence):
    findings = []
    for criterion in criteria:
        relevant = []
        gaps = []
        anchors = tokens(criterion.label)
        expected = tokens(criterion.expected_evidence)
        for reference in evidence:
            words = tokens(reference.excerpt)
            if explicit_gap(criterion, reference.excerpt):
                gaps.append(reference)
            elif anchors and anchors <= words:
                relevant.append((reference, bool(expected and expected <= words)))
        quantitative = bool(re.search(r"\b\d+\s*(?:years?|months?)\b", criterion.label, re.I))
        complete = [reference for reference, demonstrates_expected in relevant
                    if not quantitative and (criterion.kind != "competency" or demonstrates_expected)]
        if gaps and not relevant:
            outcome, refs = "demonstrated_gap", gaps
            rationale = "The cited evidence explicitly states that this qualification is absent."
        elif gaps and relevant:
            outcome, refs = "insufficient_evidence", [gaps[0], relevant[0][0]]
            rationale = "The evidence contains conflicting statements about this qualification."
        elif complete:
            outcome, refs = "met", complete
            rationale = "The cited work, skill, or verified correction directly supports this criterion."
        elif relevant:
            outcome, refs = "partially_met", [item[0] for item in relevant]
            rationale = "The evidence mentions this area. The specified scope or level still needs review."
        else:
            outcome, refs = "insufficient_evidence", []
            rationale = "The verified profile contains no usable evidence for this criterion."
        findings.append(Finding(criterion_id=criterion.id, outcome=outcome,
                                evidence_ids=[item.id for item in refs[:3]], rationale=rationale))
    return Evaluation(FindingSet(findings=findings), "local")


def scored_result(criteria, evidence, evaluation, policy, *, approved_policy):
    indexed = {item.id: item for item in criteria}
    sources = {item.id: item for item in evidence}
    provided = {}
    for finding in evaluation.findings.findings:
        if finding.criterion_id not in indexed or finding.criterion_id in provided:
            raise ScreeningFailure("Screening returned an unknown or duplicate criterion. Review the profile and retry.")
        criterion = indexed[finding.criterion_id]
        refs = finding.evidence_ids
        if len(refs) != len(set(refs)) or any(ref not in sources for ref in refs):
            raise ScreeningFailure("Screening returned an invalid evidence reference. Retry or review the resume.")
        if not refs and finding.outcome != "insufficient_evidence":
            raise ScreeningFailure("A screening finding is missing its evidence reference. Retry or review the resume.")
        if finding.outcome == "demonstrated_gap" and not any(explicit_gap(criterion, sources[ref].excerpt) for ref in refs):
            raise ScreeningFailure("A demonstrated gap lacked explicit supporting evidence. Retry or review the resume.")
        provided[criterion.id] = finding
    if set(provided) != set(indexed):
        raise ScreeningFailure("Screening did not return all criteria. Retry or review the resume.")
    findings = [provided[criterion.id] for criterion in criteria]
    assessable = 0
    weighted = 0
    missing_mandatory = []
    gaps = []
    points = {"met": 2, "partially_met": 1, "demonstrated_gap": 0}
    for criterion, finding in zip(criteria, findings):
        if finding.outcome in points:
            assessable += criterion.weight
            weighted += criterion.weight * points[finding.outcome]
        if criterion.kind == "mandatory":
            if finding.outcome == "demonstrated_gap":
                gaps.append(criterion.label)
            elif finding.outcome != "met":
                missing_mandatory.append(criterion.label)
    total_weight = sum(criterion.weight for criterion in criteria)
    raw_score = Decimal(weighted * 50) / assessable if assessable else None
    raw_coverage = Decimal(assessable * 100) / total_weight if total_weight else Decimal(0)
    score = float(raw_score.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP)) if raw_score is not None else None
    coverage = float(raw_coverage.quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
    reasons = []
    recommendation = "manual_review"
    if not approved_policy:
        reasons.append("The active job version predates screening policy approval.")
    if raw_coverage < policy.minimum_coverage or raw_score is None:
        reasons.append("Evidence coverage is below the approved threshold or no weighted criterion is assessable.")
    if missing_mandatory:
        reasons.append("Review mandatory qualifications with incomplete or conflicting evidence: " + ", ".join(missing_mandatory))
    if any(finding.outcome == "insufficient_evidence" and finding.evidence_ids for finding in findings):
        reasons.append("Resolve ambiguous or conflicting cited evidence before disposition.")
    if any(suspected_injection(item.excerpt) for item in evidence):
        # Any excerpt sent to the model counts, cited or not: an injected line can sway findings without being cited.
        reasons.append(INJECTION_REASON)
    if not reasons:
        if gaps:
            if policy.reject_on_mandatory_gap:
                recommendation = "reject"
            reasons.append("The evidence documents a gap on mandatory qualifications: " + ", ".join(gaps))
        elif raw_score is not None and raw_score >= policy.shortlist_min_score:
            recommendation = "shortlist"
            reasons.append("Mandatory criteria, evidence coverage, and score meet the approved screening policy.")
        else:
            reasons.append("The score is below the approved shortlist threshold.")
    cited = {item for finding in findings for item in finding.evidence_ids}
    return ScreeningResult(recommendation=recommendation, score=score, coverage=coverage, reasons=reasons,
                           criteria=criteria, evidence=[item for item in evidence if item.id in cited], findings=findings,
                           policy=policy, approved_policy=approved_policy, source=evaluation.source)
