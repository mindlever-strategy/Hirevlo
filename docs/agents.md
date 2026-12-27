# Agents: they prepare, people decide

Code: `backend/interview_mvp/agents/`. Every agent is off by default, and with all of them off the app works as it did
before they existed.

```
 record changes or time passes --> orchestrator (rules, no model) --> agent work (queued, leased, retried)
                                        ^                                  |  read-only tools, budgets, checks
                                        |                                  v
                                  records change                    agent_proposals (pending)
                                        ^                                  |
                                        |                                  v
                     the app's guarded functions <--- a person approves, edits or discards it in Approvals
```

1. An agent never changes a hiring record. It writes a proposal.
2. Approving runs the function the app already had, with the approving person as the actor. Its role, version and stage
   checks still apply, and the audit trail names the person.
3. A proposal remembers what it was based on. If that changes, it is retired and prepared again.
4. Scores, rankings, pass marks and calendar conflicts are computed by rules. A model is used for judgement and writing.

## The agents

| Name in `INTERVIEW_AGENTS` | Prepares | Approved by | Model |
|---|---|---|---|
| `job_setup` | Role criteria from the hiring notes, and a hiring plan | Hiring manager | Draft, checks, repair |
| `assessment_design` | Voice questions, tests, knock-out rules, assignments, scorecards | Hiring manager | Draft, checks, repair; a blind check of answer keys |
| `resume_check` | Corrected resume fields with the lines they come from; duplicate advice | Recruiter | LangGraph, read-only tools |
| `screening` | Starts screenings of verified resumes and prepares each decision | Recruiter | The configured screening |
| `communication` | Outcome emails, invitations, reminders, answers to replies | Recruiter | Only for replies |
| `answer_review` | A second score for flagged answers, marks for written work, the shortlist, round outcomes | The round's decider; hiring manager for voice | Only for scores and marks |
| `scheduling` | Interview times that fit the panel, unconfirmed bookings, no-shows | Recruiter | None |
| `decision_brief` | A cited brief for the final decision, and one for each interviewer | Nobody: it is for reading | LangGraph, read-only tools |
| `clarification` | Up to three follow-up questions for a shortlisted candidate, about criteria the resume left unknown | Recruiter | None |

The orchestrator (`orchestrator.py`) decides what is due. `proposals.py` holds the inbox and its rules, and `actions.py`
connects each kind of proposal to the function that applies it.

## Evidence guide and follow-up questions

**Evidence guide.** While drafting a job profile, `job_setup` also drafts a guide entry for each mandatory qualification and
competency: equivalent wordings, titles or activities that would show the criterion, and one factual question that asks for
the missing evidence. Entries come from the job's own text, with no fixed list of terms for any domain. The hiring manager
edits the guide in the profile editor and approves it with the profile. An approved guide is fixed for that profile version,
and a revision starts with a copy. A prompt that asks about age, family status, religion, health, nationality or another
personal characteristic is rejected. An entry that could not be drafted stays empty and never blocks approval. A profile
approved without a guide screens and runs the voice round as before.

Screening gets each entry as a reference. A finding that depends on it cites the resume excerpt and records which wording
matched, and the recruiter sees both. Scores, coverage and recommendations are still computed by the same rules. A resume that
says nothing about a criterion is recorded as insufficient evidence, never as a gap.

**Follow-up questions.** When a recruiter records a shortlist decision, the `clarification` agent lists the unknowns: mandatory
or competency criteria whose finding is insufficient or conflicting evidence and whose guide entry has a question. Met,
partly met and demonstrated-gap criteria, and preferred qualifications, are never asked about. It uses no model. It proposes
the approved questions of the unknowns, mandatory first and then by weight, at most three and never more than the voice round
allows. The text is the approved text, so two candidates with the same unknowns get the same questions in the same order.
Nothing about the candidate other than the unknowns is used.

- The recruiter sees the set in Approvals with the cited evidence. They can approve it, remove questions or discard it. They
  cannot change the wording. The candidate link cannot be issued while a set waits. With no unknowns, a discarded set, or a set
  that could not be prepared (the reason is shown), the link is issued with the core questions only.
- The candidate sees the core questions and then the approved follow-ups, labelled as follow-up questions about the
  application, in one session with the same limits. The set is fixed once the session exists.
- Follow-up answers are evaluated against their criterion and guide entry, with a quote from the transcript, and reviewers see
  them in their own section. They are never part of the Finalists average or the recommendation, never lower a core score when
  skipped, and never reject or advance anyone. If their transcription or evaluation fails, the answer is shown without an
  evaluation.
- Erasing a candidate deletes their follow-up sets, recordings, transcripts and evaluations.
- Switches: the guide draft follows `job_setup` and the follow-up set follows `clarification`. With either `off` the app
  behaves as before. Pausing stops new guides and sets, and `shadow` stores them for comparison and shows them to nobody.
  Model calls for the guide and for follow-up evaluation appear in the usage and cost figures.

## What stays with people

- Identity checks, interviewers confirming their times, scorecards and the final hiring decision.
- Anything flagged is decided on its own, never in bulk: text that seems to address the AI, unclear evidence, two readings
  that differ by more than 15 points, a file the agent did not open, a possible duplicate.
- Where no rule gives an outcome, the agent does not suggest one. A missed knock-out rule, an assignment and an interview
  each come with their evidence and an open choice.
- The brief never recommends hiring or rejecting. Code refuses a brief that does.
- Turning several people down at once needs a tick that you reviewed the evidence for each of them.
- No agent talks to a candidate directly, and nothing is emailed until a person approves the exact text.

## Settings

| Setting | Meaning |
|---|---|
| `INTERVIEW_AGENTS` | For example `communication=propose,resume_check=shadow`. Values: `off`, `shadow` (stored for comparison, shown to nobody), `propose` (reaches Approvals). `all=...` sets every agent. A mistake is logged and leaves that agent off. |
| `INTERVIEW_AGENT_MODELS` | A model of its own for some agents, for example `job_setup=MODEL_ID,answer_review=MODEL_ID`. Names are those in the table above; `scheduling` uses no model. An agent that is not listed uses the shared model below. A mistake is logged and ignored. |
| `INTERVIEW_AGENT_MODEL_ID` | The shared Bedrock model for the agents. Falls back to `INTERVIEW_SCREENING_MODEL_ID`. Without either, only the agents that need no model run. |
| `INTERVIEW_AGENT_MAX_STEPS`, `_MAX_TOOL_CALLS`, `_MAX_TOKENS`, `_MAX_USD`, `_MAX_SECONDS` | Limits for one run of a LangGraph agent. A run that reaches one stops, and the step is left to a person. |
| `INTERVIEW_WORKING_HOURS` | When interviews may be offered, for example `10:00-18:00+05:30` (the default), Monday to Friday. |
| `INTERVIEW_SCREENING_MODE` | Which evaluator screens a resume. See `docs/screening-agent.md`. |

```powershell
python -m interview_mvp pause-agents --reason "Checking a wrong suggestion"    # stops new agent work everywhere
python -m interview_mvp resume-agents --reason "Checked"
```

```powershell
python -m interview_mvp models      # which model every step uses, and what will not work. No AWS call, no cost.
```

`models.py` lists what differs between the models: whether they accept a temperature, think first, read images or PDFs, and use
tools. Requests are adapted there, so an agent never needs changing for a new model. Add a model to that list before using it.
The command cannot see whether AWS lets the account use a model, or how good its answers are: that takes the evals below.

What is already prepared can still be decided while the agents are paused. Pausing an opening also stops its agents.

## Turning an agent on

`off`, then `shadow`, then `propose`, one agent at a time.

1. Run its eval on the real model. These are billed calls on made-up cases:
   `python -m interview_mvp.evals.agents --agent reply --model MODEL_ID --runs 3 --max-usd 0.10` (screening:
   `python -m interview_mvp.evals.screening`). It prints what it spent and starts no new case once the limit is reached, so
   it needs the model's price in `INTERVIEW_MODEL_PRICING_JSON`. Repeat runs: answers differ from one run to the next.
   The gate fails on any serious miss, such as answering a question about pay or merging two people, and when fewer than
   80% of all checks pass.
   The evidence guide and follow-up questions have their own eval, over made-up cases from several hiring domains:
   `python -m interview_mvp.evals.guide --model MODEL_ID --runs 3 --max-usd 0.25`. It reports the share of
   different-wording cases recognised, the share of silent cases wrongly recorded as a gap, and whether resumes that differ
   only in personal characteristics get the same follow-up set. Like the others it is billed and stops starting cases at the
   limit.
2. Run it in `shadow` on the pilot opening and read what it stored.
3. Move it to `propose` when the gate passes and the owner agrees. `scheduling` uses no model and can go straight to `propose`.

The opening's Operations panel then shows, per agent, how much was approved as prepared, changed, discarded or done by
hand, and its calls, time and cost. A high share of changes or discards is the reason to switch an agent back.

**Status (22 December 2026):** three runs of each eval on Amazon Nova 2 Lite, with made-up cases. No run had a serious miss.
The labels in `evals/agent_cases.json` are a draft that a recruiter has to review, so a pass here is not yet permission to
use an agent on real candidates.

| Agent | Checks passed, runs 1 to 3 | Gate | What it missed |
|---|---|---|---|
| Resume check | 42, 42, 42 of 42 | Pass | Nothing |
| Replies | 15, 15, 15 of 15 | Pass | Nothing |
| Job setup | 18, 18, 18 of 18 | Pass | Nothing |
| Answer review | 20, 21, 21 of 21 | Pass | Once scored a weak answer 40 where 0 to 30 was expected |
| Decision brief | 18, 18, 18 of 18 | Pass | Nothing. Repeated after the number check stopped reading record ids as numbers; before that it scored 18, 13 and 18 |
| Assessment design | 13, 13, 13 of 13 | Pass | Nothing. Repeated after the feedback to the model was fixed; before that it scored 11, 12 and 10 |

The assessment design checks only show that a drafted question follows the rules, not that it is a good question. The hiring
manager has to read each one before approving it.

## Usage reporting to MetricAI

Off by default. `INTERVIEW_METRICAI=usage` with `METRICAI_API_KEY` sends one event per model call: provider, model, token
counts, estimated cost, duration, success, the agent's name, a one-way code for the opening and a random id. It never sends
prompts, outputs, names, emails, titles or application ids. AI calls still go straight to Bedrock. If MetricAI is down,
events wait and hiring work is not affected. `INTERVIEW_METRICAI_URL` changes the address and must be HTTPS. Set the key on
the machine; never commit it.

## Storage and erasure

`agent_proposals` holds what was prepared and what people decided. `opening_agent_runs` holds work about an opening. Erasing
a candidate deletes their proposals, any group proposal that names them, and the checkpoints of their unfinished runs. A
finished run deletes its own checkpoint.

## Limits

- The app knows its own calendar only. Interviewers confirm each time, and somebody still checks the outside calendar.
- Files and links in take-home work are not opened by an agent.
- Everything in the voice round is asked as published, plus the approved follow-ups. No question is made up during the round.
