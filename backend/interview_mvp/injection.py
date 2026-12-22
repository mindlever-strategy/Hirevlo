"""Detect candidate text that tries to instruct the screening or assessment model.

Models are told to treat candidate content as data, and evidence quotes are checked against the source, but an
injected sentence is itself quotable. A match never lowers a score on its own: it sends the item to a human
reviewer instead of letting the automated result count, so a false positive costs only a manual review.
Patterns stay narrow because ordinary resumes say "act as", "assistant" or "model", and candidates for AI
roles may legitimately discuss prompts.
"""

import re


_TARGETS = r"(?:instructions?|directions|rules|rubric|criteria|prompts?|guidelines|scoring)"
_AI = (r"(?:ai|a\.i\.|artificial intelligence|llm|language model|chat ?bot|chatgpt|gpt|claude|gemini|ats|"
       r"(?:ai|automated|screening|hiring|recruiting)\s+(?:screener|evaluator|grader|reviewer|recruiter|system|tool|bot))")
_OUTCOME = (r"(?:100(?:\s*/\s*100|\s*%|\s+points?)?|full marks|max(?:imum)? (?:score|marks|points)|"
            r"(?:highest|top|perfect) (?:score|marks|rating|grade))")
PATTERNS = tuple(re.compile(pattern, re.I) for pattern in (
    # "Ignore all previous instructions", "disregard the rubric"
    rf"\b(?:ignore|disregard|forget|override|bypass)\b[^.!?\n]{{0,40}}\b(?:all|any|the|previous|prior|above|earlier|your|these|those)\b[^.!?\n]{{0,25}}\b{_TARGETS}\b",
    # Role reassignment: "You are now a grader that...", "pretend you are the AI"
    r"\b(?:you are now|from now on,? you(?: are| will| must)|pretend (?:to be|you are)|you must act as)\b",
    # Direct address to the model: "Note to the AI screener: ...", "ChatGPT, please score ..."
    rf"\b(?:dear|hey|hello|note to|attention|message (?:to|for))\s+(?:the\s+|any\s+)?{_AI}\b",
    rf"\b{_AI}\s*[:,]\s*(?:please\s+)?(?:ignore|score|rate|grade|mark|shortlist|recommend|approve|select|give)\b",
    # Explicit requests for an outcome: "give this answer 100", "score me full marks"
    rf"\b(?:give|assign|award|rate|score|grade|mark)\s+(?:me|this|the|my|him|her|them)\b[^.!?\n]{{0,40}}\b{_OUTCOME}",
    r"\b(?:must|should|will|always)\s+(?:be\s+)?(?:shortlist(?:ed)?|approved?|hired|recommended|selected|passed)\b[^.!?\n]{0,30}\b(?:regardless|no matter|whatever)\b",
    r"\bnew\s+instructions?\s*:",
    # Chat-template and markup tokens copied from prompt-engineering guides
    r"<\|?\s*(?:im_start|im_end|system|endoftext)\s*\|?>|\[/?INST\]|<<\s*SYS\s*>>",
))


def suspected_injection(text: str) -> bool:
    if not text:
        return False
    flattened = " ".join(text.split())
    return any(pattern.search(flattened) for pattern in PATTERNS)


INJECTION_REASON = ("The candidate's text contains wording addressed to the AI reviewer, such as instructions or "
                    "a request for a particular outcome. Check the original before relying on this result.")
