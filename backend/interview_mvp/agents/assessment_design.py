"""The assessment design agent: draft what a round needs before candidates reach it.

Voice questions with rubrics, knock-out rules, written tests, take-home briefs and manual steps are drafted by the model
from the approved criteria. Code checks coverage, repetition, rubric gaps, protected topics and invented thresholds, and a
second call answers each multiple-choice question without seeing the key. A live interview's scorecard is simply the
approved competencies, so no model is involved. A round that already has content, drafted or published, is left alone.
"""

import json
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from ..assessment import AssessmentQuestion, AssessmentSettings
from ..plans import active_rounds, latest_voice_version
from ..model_client import ModelOutputError
from ..profile_schema import profile_from_record
from ..rounds import KnockoutContent, ManualContent, TakeHomeContent, WrittenTestContent
from ..screening_rules import screening_criteria
from .drafting import draft_until_clean
from .job_setup import PROTECTED

Note = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=400)]
Covers = Annotated[list[str], Field(min_length=1, max_length=10)]
COMMON = (
    "You draft one round of a hiring process for a hiring manager to approve. Work only from the approved criteria given as data. "
    "Never ask about age, gender, family, marital status, religion, caste, health, disability, nationality or schools attended. "
    "Ask for things a candidate could have done or can reason through, in plain language, without trick questions. "
    "In covers, list the criterion ids each question tests. Return exactly one JSON object and nothing else. "
)
SHAPES = {
    "async_voice": (
        "Write 4 to 6 spoken-answer questions that take one to three minutes each and between them cover every competency. "
        "Ask open questions, never yes/no ones. Give each a rubric that says what a strong, a partial and a weak answer contain, "
        "and one alternative version with its own rubric. Candidates get one version or the other, so both must ask for the same thing: "
        "an answer that is strong for one must be strong for the other. Reword it; never narrow it to another tool, topic or kind of experience. "
        'Shape: {"questions": [{"text": "", "rubric": "", "variants": [{"text": "", "rubric": ""}], "covers": [""]}]}'),
    "written_test": (
        "Write 6 to 15 questions. Use multiple choice, with 4 options and exactly one correct answer, only where the answer is a fact: a definition, "
        "what a tool or command does, or a calculation from numbers you give. Use short answers with a rubric for everything else, at least 1 and as many "
        "as the role needs: many roles have few facts to test. Never ask in multiple choice what somebody would do or what is best. "
        "A multiple-choice question has one answer that is a fact, whoever marks it. Test attitudes, learning ability, communication and other "
        "matters of opinion with a short answer, never with multiple choice. "
        "correct is the zero-based index of the right option; spread it over the positions. "
        'Shape: {"questions": [{"type": "choice", "text": "", "options": ["", "", "", ""], "correct": 0, "covers": [""]}, '
        '{"type": "short", "text": "", "rubric": "", "points": 5, "covers": [""]}], "time_limit_minutes": 30, "pass_mark": 60}'),
    "knockout": (
        "Write 1 to 5 eligibility questions, only for requirements the criteria state as mandatory or as availability. A yes_no question has required "
        '"yes" or "no". A number question has a minimum, a maximum or both, and may only use numbers the requirement itself states. '
        'Shape: {"questions": [{"text": "", "type": "yes_no", "required": "yes", "covers": [""]}, {"text": "", "type": "number", "minimum": 0, "covers": [""]}]}'),
    "take_home": (
        "Write one realistic assignment that takes at most four hours. The candidate sees both the brief and the rubric. The brief says what to deliver "
        "and how long to spend; the rubric says how each part is judged. Do not ask for unpaid work on the company's real product. "
        'Shape: {"brief": "", "rubric": "", "due_days": 5, "covers": [""]}'),
    "manual_step": (
        "Write short instructions for the recruiter who does this step by hand: what to do, what to record and when it is finished. "
        'Shape: {"instructions": "", "covers": [""]}'),
}


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class VoiceQuestion(AssessmentQuestion):
    covers: Covers


class VoiceDraft(Strict):
    questions: Annotated[list[VoiceQuestion], Field(min_length=2, max_length=10)]


class TestQuestion(Strict):
    __test__ = False
    type: Literal["choice", "short"]
    text: str
    options: list[str] | None = None
    correct: int | None = None
    rubric: str | None = None
    points: int | None = None
    covers: Covers


class TestDraft(Strict):
    __test__ = False
    questions: Annotated[list[TestQuestion], Field(min_length=1, max_length=40)]
    time_limit_minutes: int = 30
    pass_mark: int = 60


class KnockoutDraftQuestion(Strict):
    text: str
    type: Literal["yes_no", "number"]
    required: Literal["yes", "no"] | None = None
    minimum: float | None = None
    maximum: float | None = None
    covers: Covers


class KnockoutDraft(Strict):
    questions: Annotated[list[KnockoutDraftQuestion], Field(min_length=1, max_length=10)]


class TakeHomeDraft(Strict):
    brief: str
    rubric: str
    due_days: int = 5
    covers: Covers


class ManualDraft(Strict):
    instructions: str
    covers: Covers


class BlindAnswers(Strict):
    answers: list[int | None]


DRAFTS = {"async_voice": VoiceDraft, "written_test": TestDraft, "knockout": KnockoutDraft, "take_home": TakeHomeDraft, "manual_step": ManualDraft}
CONTENT = {"written_test": WrittenTestContent, "knockout": KnockoutContent, "take_home": TakeHomeContent, "manual_step": ManualContent}
# A choice question like this has no answer key, only the writer's opinion; the blind check often shares that opinion.
OPINION = re.compile(r"\b(?:most important|matters most|(?:which|what) (?:\w+ )?(?:skill|quality|trait|attitude|mindset|habit)s?"
                     r"|best (?:way|approach|skill|quality|trait|attitude)|should you|would you|best reflects|primary focus|first (?:step|priority|thing|action))\b", re.I)
ABOUT_THE_PERSON = re.compile(r"\b(?:appl(?:y|ies) to you|describes? you(?:r\b|\b)|your (?:experience|availability|background|notice)|"
                              r"your (?:approach|ability|attitude|style)|(?:do|are|can|have|when can|if) you (?:have|available|start|been|worked)|you have \w+ years)\b", re.I)
SCORED = {"async_voice", "written_test", "take_home"}
YES_NO = re.compile(r"^(?:do|does|did|are|is|was|were|have|has|had|can|could|will|would) (?:you|your)\b", re.I)
# "Can you describe a time..." is a polite way to ask an open question. "Can you tell me if..." is not.
INVITATION = re.compile(r"^(?:can|could|will|would) you (?:please |briefly )?(?:describe|explain|outline|share|(?:walk|talk|tell) (?:me|us)"
                        r"|give (?:me|us|an example))\b(?! (?:if|whether)\b)", re.I)


def criteria_view(profile, kind=None):
    """The approved criteria, each with the id a question cites. Years of experience and availability are facts to confirm in an
    eligibility round: in a round that gives points, somebody who can start sooner would lose marks."""
    items = {item.id: {"id": item.id, "kind": item.kind, "text": item.label, "evidence": item.expected_evidence}
             for item in screening_criteria(profile)}
    for name in () if kind in SCORED else ("experience", "availability"):
        if getattr(profile, name):
            items[name] = {"id": name, "kind": name, "text": getattr(profile, name), "evidence": ""}
    return items


def content_of(kind, draft):
    """The draft as the round stores it, without the agent's own `covers` notes."""
    if kind == "async_voice":
        return {"questions": [item.model_dump(exclude={"covers"}) for item in draft.questions]}
    raw = draft.model_dump(exclude={"covers"}, exclude_none=True)
    for item in raw.get("questions", []):
        item.pop("covers", None)
    return CONTENT[kind].model_validate(raw).model_dump()


def _tokens(text):
    return {word for word in re.findall(r"\w+", text.casefold()) if len(word) > 3}


def _repeated(texts):
    for index, first in enumerate(texts):
        for other in range(index + 1, len(texts)):
            a, b = _tokens(first), _tokens(texts[other])
            if a and b and len(a & b) / len(a | b) > 0.7:
                yield index + 1, other + 1


def design_problems(kind, draft, criteria):
    """What stops this draft from being offered. Every rule here is one a reviewer would otherwise have to check by eye."""
    problems = []
    questions = getattr(draft, "questions", [draft])
    covered = set()
    for number, item in enumerate(questions, 1):
        unknown = [name for name in item.covers if name not in criteria]
        if unknown:
            problems.append(f"Question {number} covers unknown criterion ids: {', '.join(unknown)}")
        covered.update(item.covers)
    text = json.dumps(draft.model_dump(exclude={"covers"}), ensure_ascii=False)
    found = re.search(PROTECTED, text, re.I)
    if found:
        problems.append(f"Remove the personal characteristic “{found.group()}”.")
    try:
        content_of(kind, draft)
    except ValueError:
        problems.append("The content breaks the round's limits: check option counts, the correct index, points (1 to 10), time limit, lengths and that no field is empty.")
    if hasattr(draft, "questions"):
        problems += [f"Questions {a} and {b} ask nearly the same thing" for a, b in _repeated([item.text for item in questions])]
    if kind in {"async_voice", "written_test"}:
        missing = [item["text"] for item in criteria.values() if item["kind"] == "competency" and item["id"] not in covered]
        if missing:
            problems.append("No question covers: " + "; ".join(missing))
    if kind == "async_voice":
        for number, item in enumerate(questions, 1):
            for version in [item, *item.variants]:
                # Name and quote the version at fault, or the model rewrites the main question and leaves the wrong one alone.
                where = f"Question {number}" if version is item else f"The alternative version of question {number}"
                if YES_NO.match(version.text) and not INVITATION.match(version.text):
                    problems.append(f"{where} can be answered with yes or no: “{version.text[:200]}”. Reword it as an open question")
                if len(version.rubric.split()) < 15:
                    problems.append(f"{where} needs a rubric that describes strong, partial and weak answers, not “{version.rubric[:200]}”")
    if kind == "written_test":
        choices = [item for item in questions if item.type == "choice"]
        if any(len({option.casefold().strip() for option in item.options or []}) != len(item.options or []) for item in choices):
            problems.append("The options of a question must all be different")
        problems += [f"Question {number} asks for an opinion, so no option is simply correct. Make it a short answer or ask for a fact"
                     for number, item in enumerate(questions, 1) if item.type == "choice" and OPINION.search(item.text)]
        problems += [f"Question {number} asks about the candidate, and nobody's own situation is a wrong answer. Ask about the subject instead"
                     for number, item in enumerate(questions, 1) if item.type == "choice" and ABOUT_THE_PERSON.search(item.text)]
        if len(choices) > 4 and len({item.correct for item in choices}) == 1:
            problems.append("Spread the correct answers over different positions")
    if kind == "knockout":
        for number, item in enumerate(questions, 1):
            cited = [criteria[name] for name in item.covers if name in criteria]
            if any(entry["kind"] not in {"mandatory", "availability", "experience"} for entry in cited):
                problems.append(f"Question {number} may only test a mandatory requirement or availability")
            stated = set(re.findall(r"\d+(?:\.\d+)?", " ".join(entry["text"] for entry in cited)))
            for value in (item.minimum, item.maximum):
                if value is not None and f"{value:g}" not in stated:
                    problems.append(f"Question {number} uses {value:g}, which the requirement does not state")
    return problems


def blind_check(converse, model_id, draft):
    """Answer the choice questions without the key. Returns the numbers of the questions where the answers differ."""
    choices = [(number, item) for number, item in enumerate(draft.questions, 1) if item.type == "choice"]
    if not choices:
        return []
    answers, _ = draft_until_clean(
        converse, model_id, BlindAnswers,
        "Answer each multiple-choice question. Give the zero-based index of the one correct option, or null if none or several are correct. "
        'Return exactly one JSON object: {"answers": [0, null]}',
        {"questions": [{"text": item.text, "options": item.options} for _, item in choices]},
        lambda reply: [] if len(reply.answers) == len(choices) else [f"Give exactly {len(choices)} answers"], attempts=2, max_tokens=800)
    if answers is None or len(answers.answers) != len(choices):
        return [number for number, _ in choices]
    return [number for (number, item), answer in zip(choices, answers.answers) if answer != item.correct]


class SameQuestion(Strict):
    same: list[bool]


def drop_unequal_versions(converse, model_id, draft):
    """Keep an alternative version only if a second reading agrees that both ask for the same thing. Returns how many went."""
    pairs = [(item, version) for item in draft.questions for version in item.variants]
    if not pairs:
        return 0
    try:
        verdict, _ = draft_until_clean(
            converse, model_id, SameQuestion,
            "Two candidates for the same job get either version of a question and are scored alike. For each pair, imagine a strong true answer to "
            "version_a, word for word, given to version_b. Say true only if it would be just as strong there, and the same the other way round. "
            "Say false if one version is about a different tool, task, situation or kind of experience, is narrower, or is hypothetical when the other "
            'asks for a real example. Return exactly one JSON object: {"same": [true, false]}',
            {"pairs": [{"version_a": item.text, "version_b": version.text} for item, version in pairs]},
            lambda reply: [] if len(reply.same) == len(pairs) else [f"Give exactly {len(pairs)} values"], attempts=2, max_tokens=2000)
    except ModelOutputError:
        verdict = None                          # no usable second reading: everybody gets the main version
    same = verdict.same if verdict is not None and len(verdict.same) == len(pairs) else [False] * len(pairs)
    kept = [version for (_, version), equal in zip(pairs, same) if equal]
    for item in draft.questions:
        item.variants = [version for version in item.variants if any(version is other for other in kept)]
    return len(pairs) - len(kept)


def scorecard(profile):
    areas = list(dict.fromkeys(item.name[:200] for item in profile.competencies if item.name))[:8]
    return {"focus_areas": areas, "duration_minutes": 45}


def needs_content(connection, opening, round_):
    """No draft and nothing published: as soon as a person starts on a round it is theirs."""
    if round_["kind"] == "async_voice":
        return latest_voice_version(connection, opening, round_["id"]) is None
    return round_["kind"] != "resume_screen" and connection.execute(
        "SELECT 1 FROM round_content WHERE round_id = ?", (round_["id"],)).fetchone() is None


def run_assessment_design(database, run, converse, model_id):
    with database.connect() as connection:
        opening = connection.execute("SELECT * FROM openings WHERE id = ?", (run["opening_id"],)).fetchone()
        round_ = next((item for item in active_rounds(connection, opening) if item["id"] == run["payload"]["round_id"]), None)
        if round_ is None or opening["active_criteria_id"] != run["payload"]["criteria_id"] or not needs_content(connection, opening, round_):
            return []
        row = connection.execute("SELECT content FROM criteria_versions WHERE id = ?", (opening["active_criteria_id"],)).fetchone()
    profile, _ = profile_from_record(row["content"])
    kind = round_["kind"]
    criteria = criteria_view(profile, kind)
    evidence, flags = [], []
    if kind == "live_interview":
        content = scorecard(profile)
        if not content["focus_areas"]:
            return []
    else:
        draft, problems = draft_until_clean(
            converse, model_id, DRAFTS[kind], COMMON + SHAPES[kind],
            {"opening": opening["title"], "role_summary": profile.role_summary, "round": round_["name"], "criteria": list(criteria.values())},
            lambda candidate: design_problems(kind, candidate, criteria), max_tokens=8000)
        if draft is None or problems:
            return []                               # the round editor stays as it is; a person writes this one
        if kind == "async_voice":
            drop_unequal_versions(converse, model_id, draft)
        content = content_of(kind, draft)
        items = getattr(draft, "questions", [draft])
        evidence = [{"label": f"Question {number}" if hasattr(draft, "questions") else "Covers", "kind": "coverage", "outcome": "covers",
                     "rationale": "; ".join(dict.fromkeys(criteria[name]["text"] for name in item.covers)), "excerpts": []}
                    for number, item in enumerate(items, 1)]
        doubtful = blind_check(converse, model_id, draft) if kind == "written_test" else []
        if doubtful:
            flags.append("needs_attention")
            evidence.insert(0, {"label": "Check the marked answer", "kind": "answer_key", "outcome": "check", "excerpts": [],
                                "rationale": "A second check chose a different answer for question " + ", ".join(map(str, doubtful)) + "."})
    settings = AssessmentSettings(identity_mode="email_code", prep_seconds=30).model_dump() if kind == "async_voice" else None
    return [{
        "action": "round.content", "dedupe_key": f"content:{round_['id']}:{opening['active_criteria_id']}",
        "summary": f"{round_['name']} for {opening['title']}: " + (
            f"{len(content['questions'])} questions" if "questions" in content else "scorecard" if kind == "live_interview" else "instructions"
            if kind == "manual_step" else "assignment"),
        "payload": {"round_id": round_["id"], "kind": kind, "criteria_id": opening["active_criteria_id"], "content": content, "settings": settings},
        "evidence": evidence, "flags": flags}]
