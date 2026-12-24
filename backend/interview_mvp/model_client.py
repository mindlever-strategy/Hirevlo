"""Shared plumbing for every Bedrock model call: the client, reading a response, and parsing JSON output.

Before this module, four call sites each carried their own copy of the boto3 client setup, the stop-reason check,
the text extraction and the "strip the code fence, then validate" step. The agent runtime (agents/) calls the same
helpers, so a change to timeouts, telemetry or output rules is made once.

Call sites keep their own error types and messages: a failed call and an unreadable answer are different problems
for a recruiter. Use `observed_converse` for the call and `parse_response` for the answer, or `structured_converse`
when one error for both is enough.
"""

import re
from typing import Callable, TypeVar

from pydantic import BaseModel

from .model_telemetry import observed_converse
from .models import fitted, read_timeout as timeout_for


T = TypeVar("T", bound=BaseModel)
COMPLETE = {"end_turn", "stop_sequence"}
FENCED_JSON = re.compile(r"\x60{3}(?:json)?\s*(.*?)\s*\x60{3}", re.I | re.S)


class ModelOutputError(ValueError):
    """The model answered, but not with a complete, well-formed response."""


def bedrock_converse(read_timeout: int = 65, connect_timeout: int = 5) -> Callable[..., dict]:
    """A `converse(**request)` function for Bedrock, which adapts each request to its model (see `models`).
    boto3 loads on first use so importing the app does not need AWS."""
    def converse(**request):
        import boto3
        from botocore.config import Config

        client = boto3.client("bedrock-runtime", config=Config(
            connect_timeout=connect_timeout, read_timeout=timeout_for(request.get("modelId", ""), read_timeout),
            retries={"total_max_attempts": 1},
        ))
        return client.converse(**fitted(request))

    return converse


def response_text(response) -> str:
    """The answer text of a complete response. Resume reading may return it as citation blocks, so both are read."""
    try:
        if response["stopReason"] not in COMPLETE:
            raise ModelOutputError("Incomplete model response")
        chunks = []
        for block in response["output"]["message"]["content"]:
            if "text" in block:
                chunks.append(block["text"])
            elif "citationsContent" in block:
                chunks.extend(item["text"] for item in block["citationsContent"]["content"] if "text" in item)
    except (KeyError, TypeError, AttributeError) as error:
        raise ModelOutputError("Malformed model response") from error
    return "".join(chunks).strip()


def parse_json(text: str, model: type[T]) -> T:
    """Validate JSON text against a pydantic model, accepting one surrounding code fence."""
    fenced = FENCED_JSON.fullmatch(text)
    return model.model_validate_json(fenced[1] if fenced else text)


def parse_response(response, model: type[T]) -> T:
    """The model's complete answer as a validated object. Raises ValueError (ModelOutputError or pydantic's) otherwise."""
    return parse_json(response_text(response), model)


def structured_converse(converse, model: type[T], **request) -> T:
    """Call the model with telemetry and return its validated answer. Call failures propagate unchanged."""
    return parse_response(observed_converse(converse, **request), model)
