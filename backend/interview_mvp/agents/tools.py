"""Read-only tools the screening agent investigates with.

They only read the evidence `screening_rules.screening_evidence` already built from the recruiter-verified profile
(contact details and personal characteristics are removed there). A tool cannot write, call the network or see
anything outside that list. Every tool result passes `injection.suspected_injection` in the graph before the model
reads it.
"""

import json
import re

from langchain_core.tools import StructuredTool
from pydantic import BaseModel, Field

from ..screening_rules import FindingSet, ScreeningEvidence, tokens

FIELDS = ("experience", "skills", "projects", "certifications", "education")
MAX_ITEMS = 25
MAX_EXCERPT = 500
MONTHS = re.compile(r"(At least )?(\d+) non-overlapping months of verified relevant experience", re.I)
SUBMIT = "submit_findings"


class SearchResume(BaseModel):
    query: str = Field(min_length=1, max_length=200, description="Skills, tools or topics to look for, as plain words.")
    limit: int = Field(default=5, ge=1, le=10)


class GetSection(BaseModel):
    field: str = Field(description="One of: " + ", ".join(FIELDS))


class GetEvidence(BaseModel):
    evidence_id: str = Field(description="An evidence id returned by another tool, such as e3.")


class NoArguments(BaseModel):
    pass


def shown(item: ScreeningEvidence) -> dict:
    return {"id": item.id, "field": item.field, "location": item.location, "excerpt": item.excerpt[:MAX_EXCERPT]}


def related(query_tokens, excerpt_tokens) -> int:
    """How many query words appear in the excerpt, treating a long shared prefix as a match (Postgres / PostgreSQL)."""
    def match(word):
        return word in excerpt_tokens or (len(word) >= 4 and any(
            other.startswith(word) or word.startswith(other) for other in excerpt_tokens if len(other) >= 4))
    return sum(match(word) for word in query_tokens)


class ScreeningTools:
    """The evidence list and the four tools over it."""

    def __init__(self, evidence: list[ScreeningEvidence]):
        self.evidence = list(evidence)
        self.by_id = {item.id: item for item in self.evidence}

    def search_resume(self, query: str, limit: int = 5) -> dict:
        wanted = tokens(query)
        scored = sorted(((related(wanted, tokens(item.excerpt)), item) for item in self.evidence),
                        key=lambda pair: (-pair[0], pair[1].id))
        results = [shown(item) for score, item in scored if score > 0][:min(limit, MAX_ITEMS)]
        return {"results": results, "searched": sorted(wanted)}

    def get_section(self, field: str) -> dict:
        if field not in FIELDS:
            return {"error": f"Unknown section {field!r}. Use one of: {', '.join(FIELDS)}."}
        return {"results": [shown(item) for item in self.evidence if item.field == field][:MAX_ITEMS]}

    def get_evidence(self, evidence_id: str) -> dict:
        item = self.by_id.get(evidence_id)
        return {"results": [shown(item)]} if item else {"error": f"No evidence with id {evidence_id!r}."}

    def months_of_experience(self) -> dict:
        for item in self.evidence:
            found = MONTHS.search(item.excerpt)
            if found:
                return {"months": int(found[2]), "at_least": bool(found[1]), "results": [shown(item)]}
        return {"months": None, "note": "No verified duration of relevant experience is recorded."}

    def outline(self) -> dict:
        """What exists, without any candidate text: the model asks for the rest."""
        return {"evidence_items": len(self.evidence),
                "sections": {field: sum(item.field == field for item in self.evidence) for field in FIELDS}}

    def tools(self) -> list[StructuredTool]:
        return [
            StructuredTool.from_function(
                self.search_resume, name="search_resume", args_schema=SearchResume,
                description="Find resume evidence that mentions the given skills or topics. Returns evidence ids and excerpts."),
            StructuredTool.from_function(
                self.get_section, name="get_section", args_schema=GetSection,
                description="List every evidence item of one resume section (experience, skills, projects, certifications, education)."),
            StructuredTool.from_function(
                self.get_evidence, name="get_evidence", args_schema=GetEvidence,
                description="Read one evidence item by id, for example to confirm what it says before citing it."),
            StructuredTool.from_function(
                self.months_of_experience, name="months_of_experience", args_schema=NoArguments,
                description="The recruiter-verified months of relevant experience, with the evidence item that states it."),
            StructuredTool.from_function(
                lambda **findings: "submitted", name=SUBMIT, args_schema=FindingSet,
                description=("Finish: submit exactly one finding per criterion. Call this once, alone, after investigating. "
                             "Cite only evidence ids that the tools returned.")),
        ]


def summarize(result: dict) -> str:
    """A step summary without candidate text: ids and counts only."""
    if "error" in result:
        return "error"
    ids = [item["id"] for item in result.get("results", [])]
    months = f"months={result['months']}; " if "months" in result else ""
    return f"{months}{len(ids)} item(s)" + (": " + ",".join(ids) if ids else "")


def render(result: dict) -> str:
    return json.dumps(result, ensure_ascii=False)
