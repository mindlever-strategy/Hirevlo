"""The screening agent as an eval evaluator: `(criteria, evidence) -> Evaluation`, the same shape as `local_evaluate`
and `screening_model.model_evaluator`, so `evals.screening.run()` and `gate()` measure it unchanged.

Each case is one in-memory run: no database, no task, a throwaway checkpoint store. Cases go through the production
scoring path afterwards, so a fabricated evidence id or an unsupported gap fails the gate exactly as it would in the app.

    python -m interview_mvp.evals.screening --agent MODEL_ID     # real Bedrock calls: needs AWS access and costs money
"""

from uuid import uuid4

from ..screening_rules import ScreeningFailure
from .runtime import Budget, configured_chat_model
from .screening_graph import ScreeningAgent, evaluation_from


class AgentEvaluator:
    """Runs the screening graph once per case. `strict` turns findings that failed verification into a failed case
    (a halt in production is a manual review, but an eval must show that the model fabricated or overreached)."""

    def __init__(self, model, *, model_id="eval", budget=None, strict=True):
        self.model = model
        self.model_id = model_id
        self.budget = budget or Budget()
        self.strict = strict
        self.outcomes = []

    def __call__(self, criteria, evidence):
        from langgraph.checkpoint.memory import InMemorySaver

        agent = ScreeningAgent(model=self.model, model_id=self.model_id, criteria=criteria, evidence=evidence,
                               budget=self.budget, checkpointer=InMemorySaver())
        outcome, _ = agent.run(uuid4().hex)
        self.outcomes.append(outcome)
        if self.strict and outcome.halt == "verify":
            raise ScreeningFailure("The agent's findings failed verification: " + "; ".join(outcome.problems))
        return evaluation_from(outcome, criteria)

    def summary(self) -> str:
        runs = self.outcomes
        total = {name: sum(outcome.usage.get(name, 0) for outcome in runs) for name in ("steps", "tool_calls", "input_tokens", "output_tokens", "usd", "repairs")}
        halted = sum(1 for outcome in runs if outcome.halt)
        count = max(len(runs), 1)
        return (f"agent runs {len(runs)}, halted {halted}, repaired {total['repairs']}, "
                f"avg steps {total['steps'] / count:.1f}, avg tool calls {total['tool_calls'] / count:.1f}, "
                f"tokens in/out {total['input_tokens']}/{total['output_tokens']}, "
                f"est. usd {total['usd']:.4f} (zero unless INTERVIEW_MODEL_PRICING_JSON prices the model)")


def bedrock_agent_evaluator(model_id: str) -> AgentEvaluator:
    return AgentEvaluator(configured_chat_model(model_id), model_id=model_id, budget=Budget.from_env())
