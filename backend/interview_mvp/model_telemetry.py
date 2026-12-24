from contextlib import contextmanager
from contextvars import ContextVar
from decimal import Decimal, DecimalException
import json
import logging
import os
import time

from .database import DATABASE_ERRORS, identifier, timestamp
from .metricai_export import SKIPPED, reporting_enabled


_context = ContextVar("model_call_context", default=None)
logger = logging.getLogger(__name__)


@contextmanager
def model_context(database, opening_id, operation_id, stage):
    token = _context.set((database, opening_id, operation_id, stage))
    try:
        yield
    finally:
        _context.reset(token)


def estimated_cost(model_id, input_tokens, output_tokens, environ=os.environ):
    if input_tokens is None or output_tokens is None:
        return None
    try:
        pricing = json.loads(environ.get("INTERVIEW_MODEL_PRICING_JSON", "{}"))[model_id]
        rate_in = Decimal(str(pricing["input_per_million_usd"]))
        rate_out = Decimal(str(pricing["output_per_million_usd"]))
        if not all(rate.is_finite() and rate >= 0 for rate in (rate_in, rate_out)):
            return None
        estimate = (rate_in * input_tokens + rate_out * output_tokens) / Decimal(1_000_000)
        return float(estimate) if estimate <= Decimal("1000000000") else None
    except (ValueError, TypeError, KeyError, DecimalException):
        return None


def known_tokens(value):
    return value if type(value) is int and 0 <= value < 2**53 else None


def record_model_call(database, opening_id, operation_id, stage, model_id, outcome, latency_ms, input_tokens, output_tokens):
    """Write one `model_calls` row. A telemetry failure never fails the call it describes."""
    model_id = str(model_id)[:500]
    try:
        with database.connect(write=True) as connection:
            connection.execute(
                """INSERT INTO model_calls (id, opening_id, operation_id, stage, model_id, outcome, latency_ms,
                   input_tokens, output_tokens, estimated_usd, recorded_at, exported_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (identifier(), opening_id, operation_id, stage, model_id, outcome, latency_ms, input_tokens,
                 output_tokens, estimated_cost(model_id, input_tokens, output_tokens), timestamp(),
                 None if reporting_enabled() else SKIPPED),        # switching reporting on later never sends older usage
            )
    except DATABASE_ERRORS:
        # The provider result remains usable. Report the telemetry write failure without candidate data.
        logger.warning("Unable to persist model-call telemetry")


def observed_converse(converse, **request):
    context = _context.get()
    if context is None:
        return converse(**request)
    database, opening_id, operation_id, stage = context
    started = time.monotonic()
    outcome = "failed"
    response = None
    try:
        response = converse(**request)
        outcome = "completed"
        return response
    finally:
        elapsed = round((time.monotonic() - started) * 1000)
        usage = response.get("usage") if isinstance(response, dict) else None
        usage = usage if isinstance(usage, dict) else {}
        record_model_call(database, opening_id, operation_id, stage, request.get("modelId", "unknown"), outcome, elapsed,
                          known_tokens(usage.get("inputTokens")), known_tokens(usage.get("outputTokens")))
