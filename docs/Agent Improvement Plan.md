# Agent improvement plan

How to make HireVlo's agents better at finding the right candidate. Suggestions only: nothing here is built.
Written 23 December 2026 from the code, the recorded evals and small offline checks. For how the agents work today, see
[agents.md](agents.md) and [screening-agent.md](screening-agent.md).

> This document describes weaknesses in the product. The GitHub repository is public: decide before pushing it.

## Summary

The safety side is strong: agents prepare, people decide, evidence is cited and rules compute the score. What is missing is
proof that the agents pick the *right people*. The order that matters:

1. Fix three screening problems that hide or misrank good candidates.
2. Build a test set labelled by real recruiters.
3. Learn from what recruiters change and who gets hired.
4. Only then add new agent abilities or a stronger model.

More agents are not needed. The eight that exist cover the whole hiring flow.

## What "right candidate" should mean

Agree on these numbers first; every later change is judged by them.

| Measure | Why |
|---|---|
| **Good candidates missed**: people an expert would shortlist whom the system ranks low, drops or leaves waiting | The costliest mistake, and invisible today |
| **Shortlist precision**: share of suggested shortlists the recruiter keeps | Whether customers trust it |
| **Manual review rate**: share sent back with no suggestion | How much work is really saved |
| **Interview-to-offer rate**, by screening score | Whether the score predicts anything |
| **Consistency**: same resume, same result, whatever the name, college or wording | Fairness, and a legal risk |

## Phase 1: fix what is wrong now

Each of these was reproduced offline against the current code.

### 1.1 Work evidence is deleted by a privacy filter

**Fixed on 23 December 2026.**

`sanitized()` in `screening_rules.py` drops a whole resume line when it contains words such as *race*, *age* or *disability*.
These lines vanish before screening, and nobody is told:

- "Fixed **race** conditions in a Java payment service"
- "Support worker in a **disability** care home for 3 years"
- "Reduced average page **age** in the cache"

**Do:** remove only real personal statements ("Age: 34", "Date of birth"), keep the rest of the line, and show the recruiter
what was hidden. Test both kinds. This matters most for care, support and engineering roles.

### 1.2 Staying silent scores better than being partly qualified

**Fixed on 23 December 2026.** Preferred qualifications still have no effect on the score.

Criteria without evidence are left out of the score instead of lowering it. With five equal competencies and the default policy:

| Candidate | Score | Suggested |
|---|---|---|
| Shows 4, says nothing about the 5th | **100** | Shortlist |
| Shows 4, and partly shows the 5th | **90** | Shortlist |

So the more complete candidate ranks lower. Preferred qualifications have no effect on the score at all.

**Do:** show score and evidence coverage as one ranking, treat silence as "unknown, ask" and never as better than partial, and
give preferred qualifications a small tie-breaking weight that the hiring manager sees and approves.

### 1.3 Most unclear candidates land in one unsorted pile

**Fixed on 23 December 2026.**

If a mandatory requirement is anything less than fully shown, the result is "manual review". A gap counts only when the resume
literally says so ("No Python experience"), which people rarely write. That is the safe choice and should stay, but a nearly
perfect candidate and a weak one get the same label.

**Do:** keep the label, and add a reason and an order to the pile: *one question away*, *several things unknown*, *unlikely match*.

## Phase 2: measure against real recruiters

The evals are small and their labels were written by an AI assistant, not a recruiter:

| Agent | Cases today | Recorded result |
|---|---|---|
| Screening | 17 | Agent 20 of 24 criteria, **gate failed** on one unfair gap. Single call 17 of 24, **gate failed** on 4 cases |
| Resume check, replies | 10 each | Pass |
| Assessment design | 8 | Pass, but only checks that questions follow the rules, not that they are good |
| Answer review | 7 | Pass |
| Decision brief | 4 | Pass |
| Job setup | 3 | Pass |

Passing 3 to 10 made-up cases says little about real hiring.

**Do:**

1. **Have the existing labels reviewed** by a recruiter. This already blocks turning agents on.
2. **Grow screening to about 150 cases** over the 5 or 6 role types customers hire for: strong, borderline, weak, career
   changers, messy formats, and non-Indian resumes, since customers are abroad. Use made-up or consented resumes.
3. **Get two recruiters to label each one independently.** Where they disagree there is no single right answer, and the agent
   should say "unclear".
4. **Test ranking, not only labels:** given 20 resumes for one job, are the experts' top 5 in the agent's top 5?
5. **Keep a hidden set** that is never used while tuning prompts.
6. **Run the evals on every change** to a prompt, model or rule, and block a change that misses more good candidates.

## Phase 3: agent abilities worth adding

In order of expected value.

### 3.1 Ask the candidate instead of guessing

The largest gain in finding good people. When a promising candidate has one or two unknowns, the screening agent drafts up to
three short factual questions ("Which cloud platforms have you run in production, and for how long?"). The recruiter approves
them and the candidate answers in writing through the normal link. The answer becomes new, clearly marked evidence and the
candidate is screened again.

Most parts exist: the *clarify* pause (today it asks the recruiter and is off), candidate links and approved email. It stays
within the rules: no calls, and nothing sent without approval. Ask everyone in the same situation the same way.

### 3.2 Make criteria precise before screening starts

A vague requirement makes every later step wrong. Before the manager approves, job setup should:

- challenge vague lines: "good communication" becomes something visible in a resume or an answer;
- question long mandatory lists: "is this truly required on day one?";
- say **where each criterion will be tested**: resume, eligibility question, test, voice or interview. Things a resume cannot
  show should not count against a resume;
- **trial the criteria** on the first 10 to 20 applicants and show the effect: "this requirement leaves 2 of 20; is that intended?"

### 3.3 Give a second opinion where it matters

Today only voice answers that the first reading flagged get a second reading, and in the demo setup both readings use the same model (Nova 2 Lite),
so they can share the same mistake.

- Use a **different** model as the second reader.
- Apply it to borderline scores, everyone just below the cut-off, and any suggested rejection.
- Send a random 5% of confident results to a person, or confident mistakes are never found.
- Disagreement goes to a person. Never average it away.

### 3.4 Use a stronger model only where it pays

Compare 3 or 4 models on the Phase 2 test set. Keep the cheap one for clear cases and send only unclear ones to the stronger
one. The recorded screening agent run cost about $0.04 for 17 resumes, so there is room, but let the test set decide.

### 3.5 Better question design

Track each published question: does everyone get it right, does nobody, does it separate people who later do well in the
interview? The assessment agent then suggests replacing weak questions between openings, never during one.

### 3.6 Smaller improvements

- **Search by meaning:** the agent's resume search matches words, so "Kubernetes" does not find "K8s". A reviewed synonym
  list, plus always reading every section before saying "no evidence", is enough. A resume is short: no vector database.
- **Say what would change the result:** each suggestion states the strongest evidence, the biggest unknown and the next step.

## Phase 4: learn from outcomes

Approvals already store what the agent suggested and what the person did (`agent_proposals`), and final decisions and interview
feedback are stored too. They are only counted per agent today.

```
agent suggests -> person approves, edits or discards -> interview -> hire
       ^                        |                          |          |
       |                        v                          v          v
  better prompts <--- reviewed examples <--- weekly review of corrections
  and rules            (added to the evals)
```

1. **Ask for one reason** when someone changes or discards a suggestion: wrong evidence, criteria unclear, strong elsewhere, other.
2. **Review corrections weekly** and turn repeated ones into eval cases.
3. **Ask customers after 90 days** whether they would hire the person again. One question is enough to start.
4. **Don't train automatically on recruiter decisions.** That copies their biases. People review each lesson first.
5. **Keep customers separate.** One customer's candidate data must not shape another's results without consent in the terms.
   Erasing a candidate must also erase any example made from them.

## Phase 5: fairness and reliability

- **Swap tests.** Same resume, different name, gender cue, college, graduation year or English style: the result must not
  change. Names and contact details are removed before screening, but **college names and years stay visible**, and years hint
  at age. Hide both unless the criteria need them.
- **Voice answers.** Check transcription accuracy across the accents of customers' candidates. A poor transcript must never
  lower a score.
- **Pass rates per step.** Differences between groups need a separate, voluntary and lawful way to collect that data.
- **Legal review.** Hiring AI is regulated in places HireVlo may sell to, such as the EU and New York City. Ask the lawyer who
  reviews the terms.
- **Drift.** Re-run the evals monthly and when a model version changes, and alert when edits or manual reviews jump.
- **Traces.** Keep prompt version, model and tools used with each result, so any suggestion can be explained later.

## What not to do

| Idea | Why not |
|---|---|
| More agents, or agents that debate each other | More cost and more ways to fail, with no evidence it picks better people |
| Automatic rejection | Breaks "AI prepares, people decide", and hides mistakes |
| Fine-tuning a model now | Needs thousands of reliable labels; there are none yet |
| A vector database for resumes | A resume is a page or two |
| One "AI fit score" | Cannot be explained to a customer or a candidate |

## Suggested order

| Step | Work | Needs from the owner | Move on when |
|---|---|---|---|
| 1 | Phase 1 fixes | Approve how scoring changes | The examples above pass as tests |
| 2 | Recruiter labels, larger test set | **A recruiter's time**, small Bedrock budget | Two recruiters agree on most cases |
| 3 | Criteria trial (3.2), candidate questions (3.1) | Approve the wording candidates see | Fewer manual reviews, no more good candidates missed |
| 4 | Second reader and model choice (3.3, 3.4) | Bedrock budget | The gate passes on the hidden set |
| 5 | Shadow on a pilot opening | A pilot customer who agrees | Suggestions match the recruiter's decisions |
| 6 | Turn agents on one at a time; start the learning loop | Go-ahead for each agent | Outcomes reviewed every month |

Fairness swap tests start at step 2 and run at every step after it.
