# Screening agent (LangGraph + Bedrock)

Code: `backend/interview_mvp/agents/`. Plan: Part A of the agentic-layer plan. Status: built and tested with a scripted
model only. The other agents and the approval inbox: `docs/agents.md`. Real Bedrock behaviour, cost and latency per candidate have **not** been measured.

## What it does

A multi-step run over one verified resume: `load -> investigate <-> tools -> verify -> (clarify) -> finalize`.
The model investigates with four read-only tools (`search_resume`, `get_section`, `get_evidence`, `months_of_experience`)
and ends by calling `submit_findings`. It produces a `FindingSet` only. `screening_rules.scored_result` still computes
score, coverage and recommendation, and a recruiter still decides.

- **verify** re-checks every finding with the rules `scored_result` enforces: cited evidence ids exist, a
  `demonstrated_gap` cites an excerpt that `explicit_gap` accepts, one finding per criterion. The model gets two chances
  to repair; then the run becomes a manual review.
- **Injection**: every tool result goes through `injection.suspected_injection`. A hit withholds that result from the
  model and forces `manual_review` with `INJECTION_REASON`.
- **Budgets** (steps, tool calls, tokens, dollars, seconds; env `INTERVIEW_AGENT_MAX_STEPS`, `_MAX_TOOL_CALLS`,
  `_MAX_TOKENS`, `_MAX_USD`, `_MAX_SECONDS`) are checked before each model call and tool call. A breach is a manual
  review that says which limit was reached. The dollar limit only works when `INTERVIEW_MODEL_PRICING_JSON` prices the model.
- **Resume after a crash**: the checkpoint (thread id = task id) is kept until the run finishes. A retried task continues
  from it and does not repeat model calls or tools.
- **Clarify** (off by default, `INTERVIEW_AGENT_CLARIFY=1`): when a mandatory criterion has no evidence, the run pauses
  with `interrupt()`. The worker records the task as `failed` with a message starting "Waiting for a recruiter's answer".
  A recruiter on the opening answers with `python -m interview_mvp.agents answer TASK_ID USERNAME proceed|reinvestigate`
  and the task resumes from its checkpoint.

## Modes

`INTERVIEW_SCREENING_MODE=single|shadow|agent`, default `single` (nothing changes). `shadow` and `agent` need a model id
(`INTERVIEW_AGENT_MODEL_ID`, else `INTERVIEW_SCREENING_MODEL_ID`); without one the mode is `single`.

| Mode | `queue_screening` creates | Recommendation comes from |
|---|---|---|
| single | `screen_candidate` | the existing evaluator |
| shadow | `screen_candidate` + `agent_run` (`shadow: true`) | the existing evaluator; the agent result is stored in `agent_results` with `binding = 0` |
| agent | `agent_run` (same `screen:` operation id) | the agent, scored by `scored_result` |

A shadow run ignores the application's stage and version (it only reads), so it still runs after the screening
finished. It stays current while the approved criteria and the verified resume revision it was queued for do.

## Operating it

```powershell
python -m interview_mvp.agents --db .local\recruiting.db report                 # shadow vs recommended, per criterion, plus cost
# The same summary, per opening, is on the opening's Activity & controls tab (Operations panel) for its staff.
python -m interview_mvp.evals.screening --agent MODEL_ID                         # eval gate on real Bedrock: billed, needs AWS access
python -m interview_mvp.evals.screening                                          # offline baseline (rules fallback)
```

Cut over only when the eval gate passes on real Bedrock and the shadow report shows agreement, cost and latency within
budget. The agent has its own worker loop in `create_app`, so a long run does not hold up resume parsing or email.

## Storage

Migration `018_agent_runs.sql`: `agent_steps` (one row per model call, tool call and verify: tool, args hash, result
summary of ids and counts only, ms, cost) and `agent_results`. Both cascade from `tasks`, so candidate erasure removes
them. Model calls are also written to `model_calls` (stage `agent_run`), which erasure already clears.
Checkpoints live in `agent-checkpoints.sqlite` beside the database (`INTERVIEW_AGENT_CHECKPOINTER=sqlite|postgres|memory`;
`INTERVIEW_AGENT_CHECKPOINT_PATH`, `INTERVIEW_AGENT_CHECKPOINT_URL`). They hold candidate text from tool results: finished
runs delete their thread, and candidate erasure (`privacy.erase_candidate`) purges the threads of the candidate's remaining `agent_run` tasks inside its transaction, so a failed purge rolls the erasure back.

## First real Bedrock runs (2026-12-20)

Model `us.amazon.nova-2-lite-v1:0`, us-east-1, the 17 synthetic cases in `evals/screening_cases.json`. The labels are
still an assistant draft: a recruiter has to review them before these numbers count as evidence.

| Evaluator | Criteria agree | Recommendations | Injections caught | False met | False gap | Failed cases | Gate |
|---|---|---|---|---|---|---|---|
| Rules baseline (offline) | 62.5% | n/a | 2/2 | 0 | 0 | 0 | baseline |
| Single Bedrock call | 17/24 (70.8%) | 4/5 | 2/2 | 0 | 0 | 4 | FAIL (failed cases) |
| Screening agent | 20/24 (83.3%) | 5/5 | 2/2 | 0 | 1 | 0 | FAIL (one unfair reject) |

Agent cost: 17 runs, 3.5 steps and 3.4 tool calls per run on average, 105,738 input and 3,182 output tokens,
about $0.04 in all (about 4 seconds a run). It repaired its own answer twice and never halted.

What failed and why:
- **Single call, 4 failed cases** (`quantitative-short`, `negation-of-adjacent-skill`, `silence-is-not-a-gap`,
  `end-to-end-no-evidence`): the model claimed an outcome without citing evidence, or a gap the excerpts don't show.
  `scored_result` refused each answer, so the application goes to a recruiter. Safe, but it is manual work; the
  pilot's recruiter-facing path is this single call.
- **Agent, 1 false gap** (`conflicting-evidence`): the resume lists "Java, Spring" and also says "No Java experience in
  production". The draft label is `insufficient_evidence`; the agent said `demonstrated_gap`, and the explicit-gap
  check let it through because the denial is explicit. Whether that is a gap is a recruiter's call on the label.
- Both evaluators read "No Docker experience, Kubernetes experience" as insufficient evidence for Kubernetes (label:
  met). The excerpt is ambiguous; another label for the recruiter to confirm.

Neither evaluator passes the gate yet, so the pilot keeps the single call for recruiters and the agent in shadow.
Re-run both after the recruiter has reviewed the labels.
