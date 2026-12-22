from calendar import month_abbr
from datetime import date
import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .resume_documents import Source


Short = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Month = Annotated[str, StringConstraints(pattern=r"^(19|20)\d{2}-(0[1-9]|1[0-2])$")]
FIELDS = ("name", "email", "phone", "education", "experience", "skills", "projects", "certifications")
EMAIL = re.compile(r"[a-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.I)
PHONE = re.compile(r"(?<!\w)(?:\+\d{1,3}[\s.-]*)?(?:\(\d{2,4}\)|\d{2,5})[\s.-]+\d[\d\s.-]{5,16}\d(?!\w)")
MONTHS = {name.lower(): index for index, name in enumerate(month_abbr) if name}
DATE = re.compile(
    r"(?<!\w)(?:"
    r"(?P<named>Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)\.?\s+(?P<named_y>(?:19|20)\d{2})"
    r"|(?P<year>(?:19|20)\d{2})[-/.](?P<month>0?[1-9]|1[0-2])(?!\d)"
    r"|(?P<month_first>0?[1-9]|1[0-2])[-/.](?P<month_y>(?:19|20)\d{2})"
    r"|(?P<years_only>(?:19|20)\d{2})|(?P<current>present|current|now|ongoing))\b", re.I,
)
SECTION_NAMES = {
    "education": "education", "academic background": "education", "qualifications": "education",
    "experience": "experience", "work experience": "experience", "employment history": "experience",
    "work history": "experience", "employment": "experience", "internship experience": "experience",
    "professional experience": "experience", "internships": "experience", "relevant experience": "experience",
    "skills": "skills", "technical skills": "skills", "core skills": "skills", "technical expertise": "skills",
    "projects": "projects", "selected projects": "projects", "personal projects": "projects",
    "certifications": "certifications", "certificates": "certifications", "licenses and certifications": "certifications",
    "availability": None, "notice period": None, "languages": None, "hobbies": None, "personal details": None, "declaration": None,
    "objective": None, "career objective": None, "contact": None, "contact details": None,
    "summary": None, "professional summary": None, "profile": None, "interests": None, "references": None,
}
UNLISTED = object()


class ResumePart(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Employment(ResumePart):
    role: Short
    kind: Literal["employment", "internship", "unknown"] = "unknown"
    start: Month | None = None
    end: Month | None = None
    current: bool = False
    relevant: bool | None = None


class ResumeValues(ResumePart):
    name: Short = ""
    email: Short = ""
    phone: Short = ""
    education: list[Short] = Field(default_factory=list, max_length=40)
    experience: list[Employment] = Field(default_factory=list, max_length=40)
    skills: list[Short] = Field(default_factory=list, max_length=40)
    projects: list[Short] = Field(default_factory=list, max_length=40)
    certifications: list[Short] = Field(default_factory=list, max_length=40)


class Evidence(ResumePart):
    location: Short
    excerpt: Annotated[str, StringConstraints(max_length=600)]
    method: Literal["text", "model"]


class ResumeProfile(ResumePart):
    values: ResumeValues
    evidence: dict[str, list[Evidence]] = Field(default_factory=dict)
    flags: dict[str, list[str]] = Field(default_factory=dict)
    corrected_fields: list[str] = Field(default_factory=list)
    reviewed_fields: list[str] = Field(default_factory=list)


def name_key(value):
    return " ".join(re.findall(r"\w+", value.casefold()))


def phone_key(value):
    return "".join(item for item in value if item.isascii() and item.isdigit())


def profile_flags(values: ResumeValues):
    flags = {key: ["No value was found or supplied."] for key in FIELDS if not getattr(values, key)}
    if values.email and not EMAIL.fullmatch(values.email):
        flags["email"] = ["Check the email address."]
    if values.phone and not 7 <= len(phone_key(values.phone)) <= 15:
        flags["phone"] = ["Check the phone number."]
    if any((not role.start or (not role.end and not role.current)) for role in values.experience):
        flags.setdefault("experience", []).append("One or more roles lack a month-level start or end date.")
    anchor = today_month()
    if any((role.start and role.end and role.start > role.end) or (role.current and role.end)
           or (role.start and role.start > anchor) or (role.end and role.end > anchor) for role in values.experience):
        flags.setdefault("experience", []).append("One or more roles have conflicting or future dates.")
    if any(role.relevant is None for role in values.experience):
        flags.setdefault("experience", []).append("Confirm which roles are relevant to this opening.")
    return flags


def today_month():
    return date.today().strftime("%Y-%m")


def month_index(value):
    year, month = map(int, value.split("-"))
    return year * 12 + month - 1


def relevant_months(roles, as_of=None):
    anchor = month_index(as_of or today_month())
    intervals = []
    incomplete = False
    for role in roles:
        if role.relevant is False:
            continue
        if role.relevant is None or not role.start or (not role.end and not role.current) or (role.end and role.current):
            incomplete = True
            continue
        start = month_index(role.start)
        end = anchor if role.current else month_index(role.end)
        if start > end or end > anchor:
            incomplete = True
            continue
        intervals.append((start, end))
    total = 0
    previous_end = -1
    for start, end in sorted(intervals):
        total += max(0, end - max(start, previous_end + 1) + 1)
        previous_end = max(previous_end, end)
    return {"months": total, "incomplete": incomplete or not roles,
            "as_of": as_of or today_month()}


def source_ref(source):
    return Evidence(location=source.location, excerpt=source.text, method=source.method)


def date_month(match):
    if match["named"]:
        return f"{match['named_y']}-{MONTHS[match['named'].lower()[:3]]:02}"
    if match["year"]:
        return f"{match['year']}-{int(match['month']):02}"
    if match["month_first"]:
        return f"{match['month_y']}-{int(match['month_first']):02}"
    return None


def experience_kind(label, section):
    if "internship" in section or re.search(r"\bintern(?:ship)?\b", label, re.I):
        return "internship"
    return "employment" if label != "Role title unclear" else "unknown"


def parse_jobs(lines, opening_title):
    jobs, refs = [], []
    heading = None
    opening = name_key(opening_title)
    for line in lines:
        dates = list(DATE.finditer(line.text))
        if not dates:
            heading = line
            continue
        first = dates[0]
        label = line.text[:first.start()].strip(" –—-|,(")
        if not label and heading:
            label = heading.text.strip()
            refs.append(source_ref(heading))
        heading = None
        second = dates[1] if len(dates) >= 2 else None
        label = label or "Role title unclear"
        job = Employment(role=label[:500], kind=experience_kind(label, line.section),
                         start=date_month(first), end=date_month(second) if second else None,
                         current=bool(second and second["current"]),
                         relevant=True if opening and f" {opening} " in f" {name_key(label)} " else None)
        jobs.append(job)
        refs.append(source_ref(line))
        if len(jobs) == 40:
            break
    if not jobs and lines:
        jobs.append(Employment(role=lines[0].text[:500], kind=experience_kind(lines[0].text, lines[0].section)))
        refs.append(source_ref(lines[0]))
    return jobs, refs[:60]


def partition(sources):
    sections = {field: [] for field in ("education", "experience", "skills", "projects", "certifications")}
    current = None
    heading = ""
    for source in sources:
        text = source.text.lstrip("•*- ")
        label, separator, remainder = text.partition(":")
        normalized_label = name_key(label)
        category = SECTION_NAMES.get(normalized_label, UNLISTED)
        if category is not UNLISTED:
            current = category
            heading = normalized_label
            if current and separator and remainder.strip():
                sections[current].append(Source(remainder.strip(), source.location, source.method, heading))
        elif current:
            sections[current].append(Source(text, source.location, source.method, heading))
    return sections


def structured_profile(sources, opening_title):
    sections = partition(sources)
    evidence: dict[str, list[Evidence]] = {}
    values = ResumeValues()
    names = [(source, source.text.removeprefix("Name:").strip())
             for source in sources[:5] if 2 <= len(source.text.split()) <= 6
             and len(source.text) <= 75 and not EMAIL.search(source.text)
             and not any(character.isdigit() for character in source.text)
             and name_key(source.text) not in SECTION_NAMES
             and name_key(source.text) not in {"resume", "cv", "curriculum vitae"}]
    if names:
        evidence["name"] = [source_ref(names[0][0])]
        values.name = names[0][1]
    contacts = {"email": {}, "phone": {}}
    for source in sources[:60]:
        for match in EMAIL.finditer(source.text):
            contacts["email"].setdefault(match[0].lower(), source_ref(source))
        if DATE.search(source.text) and not re.search(r"\b(phone|tel|mobile)\b", source.text, re.I):
            continue
        for match in PHONE.finditer(source.text):
            digits = phone_key(match[0])
            if 7 <= len(digits) <= 15:
                contacts["phone"].setdefault(("+" if match[0].startswith("+") else "") + digits, source_ref(source))
    for field, found in contacts.items():
        if found:
            setattr(values, field, next(iter(found)))
            evidence[field] = list(found.values())[:5]
    for field in ("education", "skills", "projects", "certifications"):
        entries = {}
        for line in sections[field]:
            parts = re.split(r"[,;•|]", line.text) if field == "skills" else [line.text]
            for part in parts:
                label = part.strip()[:500]
                if label:
                    entries.setdefault(label, source_ref(line))
        if entries:
            setattr(values, field, list(entries)[:40])
            evidence[field] = list(entries.values())[:40]
    values.experience, refs = parse_jobs(sections["experience"], opening_title)
    if refs:
        evidence["experience"] = refs
    flags = profile_flags(values)
    for field, found in contacts.items():
        if len(found) > 1:
            flags.setdefault(field, []).append("Multiple contact values were found. Verify the correct one.")
    return ResumeProfile(values=values, evidence=evidence, flags=flags)
