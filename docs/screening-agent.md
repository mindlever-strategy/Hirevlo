# Screening agent (LangGraph + Bedrock)

Code: `backend/interview_mvp/agents/`. Plan: Part A of the agentic-layer plan. Status: built and tested with a scripted
model only. Real Bedrock behaviour, cost and latency per candidate have **not** been measured.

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
runs delete their thread, but a cancelled or erased run does not, so erasure should call
`agents.runtime.purge_threads(database, task_ids)` (not done: `privacy.py` belongs to the database migration work).
