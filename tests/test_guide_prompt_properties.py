import re

from hypothesis import given, settings, strategies as st

from interview_mvp.profile_schema import JobProfile, GuideEntry, guide_issues, prompt_problems

TERMS = ["age", "aged", "gender", "male", "female", "married", "marital", "children", "pregnant", "pregnancy",
         "religion", "religious", "caste", "nationality", "disability", "disabilities", "date of birth",
         "sexual orientation", "ethnicity", "race", "health"]
SAFE_WORDS = ["you", "describe", "when", "did", "your", "team", "ship", "a", "release", "budget", "audit", "ledger",
              "patient", "ward", "rota", "which", "tools", "used", "for", "reconciling", "invoices", "how", "often"]
words = st.lists(st.sampled_from(SAFE_WORDS), min_size=1, max_size=20).map(" ".join)


@st.composite
def prompts_with_term(draw):
    term = draw(st.sampled_from(TERMS))
    term = draw(st.sampled_from([term, term.upper(), term.title()]))
    before, after = draw(words), draw(words)
    return term, f"{before} {term} {after}?"


# Feature: evidence-guides-and-clarification-questions, Property 2: Prompts that ask about a personal characteristic are rejected
# **Validates: Requirements 1.4, 9.5**
@settings(max_examples=200)
@given(prompts_with_term())
def test_prompt_with_protected_term_is_rejected(case):
    term, prompt = case
    problems = prompt_problems(prompt)
    assert any(term.casefold() in problem.casefold() for problem in problems), problems


# Feature: evidence-guides-and-clarification-questions, Property 2: Prompts that ask about a personal characteristic are rejected
# **Validates: Requirements 1.4, 9.5**
@settings(max_examples=200)
@given(words)
def test_single_clean_question_has_no_problems(text):
    assert prompt_problems(text + "?") == []


def test_health_care_in_a_criterion_is_not_a_prompt_problem():
    profile = JobProfile(mandatory=["Experience in health care administration"], evidence_guide=[
        GuideEntry(criterion_id="mandatory-1", label="Experience in health care administration",
                   prompt="Which health care settings have you administered?")])
    # A prompt may not ask about health, but the criterion label itself is not validated as a prompt.
    issues = guide_issues(profile)
    assert not any("Experience in health care administration" in issue and "personal characteristic" in issue
                   for issue in issues if "label" in issue)
    assert prompt_problems("Which ward rota systems have you used?") == []
