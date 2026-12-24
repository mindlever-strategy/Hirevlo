"""Remove what a resume says about the candidate as a person, and keep what it says about their work.

"Age: 34" goes. "Fixed race conditions" and "Support worker in a disability care home" stay: dropping a line because it
contains such a word would lose real evidence, most of all for care, support and engineering roles. Only the part of a line that
makes the statement is removed. These are patterns, not understanding: an unusual wording can get through, which is why the
evaluator is also told to ignore personal characteristics.
"""

import re

LABELS = {
    "age": "age", "date of birth": "date of birth", "birth date": "date of birth", "birthdate": "date of birth", "dob": "date of birth",
    "sex": "gender", "gender": "gender", "pronoun": "gender", "pronouns": "gender", "marital status": "marital status",
    "nationality": "nationality", "citizenship": "nationality", "ethnicity": "ethnicity", "race": "ethnicity", "religion": "religion",
    "disability": "disability", "disabilities": "disability", "home address": "address", "postal address": "address", "permanent address": "address",
    "passport": "identity number", "passport no": "identity number", "passport number": "identity number", "ssn": "identity number",
}
_NAMES = "|".join(sorted(map(re.escape, LABELS), key=len, reverse=True))
_DATE = (r"(?:\d{1,4}[./-]\d{1,2}[./-]\d{1,4}|\d{1,2}(?:st|nd|rd|th)?\s+[a-z]{3,9}\.?,?\s+\d{4}|"
         r"[a-z]{3,9}\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+\d{4}|\d{4})")
_FAITHS = r"(?:christian|catholic|hindu|muslim|sikh|jewish|buddhist|jain|atheist)"
_GENDERS = r"(?:male|female|man|woman|non-binary|transgender)"

# Values that can contain a comma or full stop, removed before the line is split into parts.
_WHOLE = (
    ("date of birth", re.compile(rf"\b(?:date of birth|birth\s?date|d\.?o\.?b\.?|born(?:\s+on)?)\s*[:=–-]?\s*{_DATE}(?!\w)", re.I)),
    ("address", re.compile(r"\b(?:home|postal|permanent) address\s*(?:[:=–-]|(?=\d))[^|;•\n]*", re.I)),
    ("identity number", re.compile(r"\b(?:passport|ssn|social security)\s*(?:no\.?|number)?\s*[:#]?\s*(?=[a-z-]*\d)[a-z0-9][a-z0-9-]{5,}", re.I)),
    ("age", re.compile(r"\b\d{1,3}\s*[- ]?\s*years?\s+old\b", re.I)),
    ("age", re.compile(rf"\b\d{{2}}-years?-old(?=\s+{_GENDERS}\b)", re.I)),
    ("age", re.compile(r"(?<=\bi am a )\d{2}-years?-old\b", re.I)),
)
_PARTS = re.compile(r"([|;•·\n\t]|,(?=\s)|\.(?=\s|$)|\s{2,})")
# "Age: 34", at the start of a part or straight after another label. "Average page age: 34 ms" is work.
_LABELLED = re.compile(rf"(?:^|:)\s*(?:my\s+)?({_NAMES})\s*(?:[:=]|\s[–—-]\s)\s*\S", re.I)
# A part of a line that says nothing else.
_ALONE = tuple((kind, re.compile(rf"\s*(?:{pattern})\s*", re.I)) for kind, pattern in (
    ("age", r"aged?\s+\d{2}"),
    ("gender", rf"(?:(?:sex|gender)\s+)?{_GENDERS}|(?:he/him|she/her|they/them)(?:/\w+)?"),
    ("marital status", r"(?:marital status\s+)?(?:married|unmarried|divorced|widowed|single)"),
    ("nationality", r"nationality\s+\w+|\w+\s+nationality|(?:dual|us|uk|indian|british|american|canadian|australian)\s+citizenship"),
    ("ethnicity", r"(?:race|ethnicity)\s+(?:asian|black|white|caucasian|hispanic|latino|latina|mixed)"),
    ("religion", rf"(?:religion\s+)?{_FAITHS}"),
    ("disability", r"(?:registered\s+)?disabled|person with an?\s+(?:\w+\s+)?disability"),
))
_SAID = (
    ("disability", re.compile(r"\bi(?:\s+am|['’]m)\s+(?:an?\s+)?(?:\w+\s+)?(?:disabled|deaf|blind)(?![-\w])", re.I)),
    ("disability", re.compile(r"\bi\s+(?:have|live with)\s+(?:an?\s+)?(?:\w+\s+)?disabilit(?:y|ies)(?=\s*(?:$|(?:and|but|which|that)\b))", re.I)),
    ("religion", re.compile(rf"\bi(?:\s+am|['’]m)\s+(?:an?\s+)?(?:\w+\s+)?{_FAITHS}(?![-\w])", re.I)),
    ("gender", re.compile(rf"\bi(?:\s+am|['’]m|\s+identify as)\s+(?:an?\s+)?(?:\w+\s+)?{_GENDERS}(?![-\w])", re.I)),
    ("marital status", re.compile(r"\bi(?:\s+am|['’]m)\s+(?:married|unmarried|divorced|widowed|single)(?![-\w])", re.I)),
)
_MINE = re.compile(rf"\bmy\s+({_NAMES})\s+(?:is|was|are)\b", re.I)


def _statement(part):
    """What this part of a line says about the person, or None."""
    labelled = _LABELLED.search(part) or _MINE.search(part)
    if labelled:
        return LABELS[labelled[1].lower()]
    return (next((kind for kind, pattern in _ALONE if pattern.fullmatch(part)), None)
            or next((kind for kind, pattern in _SAID if pattern.search(part)), None))


def without_personal_details(text):
    """(the text without them, what kinds were removed)."""
    kinds = []
    for kind, pattern in _WHOLE:
        text, count = pattern.subn("", text)
        kinds += [kind] if count else []
    pieces = _PARTS.split(text)
    kept = []
    for index in range(0, len(pieces), 2):
        kind = _statement(pieces[index])
        if kind:
            kinds.append(kind)
        else:
            kept += pieces[index:index + 2]
    text = "".join(kept)
    if kinds:
        text = re.sub(r"^\s*(?:[,;|•·.–—-]+\s+)+", "", text).strip(" \t\n,;|•·–—-")       # not the dot of ".NET"
        text = text if re.search(r"\w", text) else ""
    return " ".join(text.split()), list(dict.fromkeys(kinds))
