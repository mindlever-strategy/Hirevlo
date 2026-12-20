"""Agents: multi-step, tool-using runs on LangGraph and Bedrock.

Rules every agent here follows (see the plan, "Guiding rules"):
- An agent proposes; `Workflow` and the existing guarded functions dispose. Tools are read-only.
- Scores stay deterministic: `screening_rules.scored_result` computes them, never the model.
- A run is a `tasks` row of kind `agent_run`, so leases, retries, cancellation, pause and audit are reused.
- Budgets (steps, tools, tokens, dollars, seconds) are hard limits. A breach is a manual review, never a guess.

Importing this package must stay cheap: `mode` is imported by the workflow on every start and must not import
LangGraph or LangChain. Everything heavy loads inside the functions that need it.
"""
