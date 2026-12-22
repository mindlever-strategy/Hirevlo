"""A scripted chat model for the screening agent tests: it returns the next prepared message, so no test calls AWS."""

from typing import Any
from uuid import uuid4

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from pydantic import Field


def tool_call(name, tokens=(100, 20), **args):
    """A model turn that calls one tool."""
    return AIMessage(content="", tool_calls=[{"name": name, "args": args, "id": uuid4().hex}],
                     usage_metadata={"input_tokens": tokens[0], "output_tokens": tokens[1], "total_tokens": sum(tokens)})


def submit(*findings, tokens=(100, 40)):
    """A model turn that submits findings: (criterion_id, outcome, [evidence ids], rationale) or a ready dict."""
    items = [item if isinstance(item, dict) else
             {"criterion_id": item[0], "outcome": item[1], "evidence_ids": list(item[2]), "rationale": item[3] if len(item) > 3 else "Checked."}
             for item in findings]
    return tool_call("submit_findings", tokens, findings=items)


def text_turn(text, tokens=(50, 10)):
    return AIMessage(content=text, usage_metadata={"input_tokens": tokens[0], "output_tokens": tokens[1], "total_tokens": sum(tokens)})


class ScriptedModel(BaseChatModel):
    """Returns `script` in order. An item may be a message, an exception to raise, or a function of the messages.

    `seen` keeps the messages each call received, so a test can check what the model was shown."""

    script: list[Any]
    seen: list[Any] = Field(default_factory=list)

    @property
    def _llm_type(self):
        return "scripted"

    def bind_tools(self, tools, **kwargs):
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        position = len(self.seen)
        self.seen.append(list(messages))
        if position >= len(self.script):
            raise AssertionError(f"The script has no turn {position + 1}")
        item = self.script[position]
        if isinstance(item, BaseException):
            raise item
        message = item(messages) if callable(item) else item
        return ChatResult(generations=[ChatGeneration(message=message)])

    @property
    def calls(self) -> int:
        return len(self.seen)

    def shown_text(self) -> str:
        """Everything the model was shown, as one string."""
        return "\n".join(str(message.content) for call in self.seen for message in call)
