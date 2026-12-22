# backend/app/integrations/judge_transport.py
"""Judge LLM transport context — shared by Anthropic and OpenAI-compatible judge paths."""
from __future__ import annotations

import time
from contextvars import ContextVar
from typing import Any

import httpx

from app.core.exceptions import ServiceUnavailableError

_judge_transport_context: ContextVar[dict[str, object] | None] = ContextVar(
    "judge_transport_context",
    default=None,
)


def get_judge_transport_log_fields() -> dict[str, object]:
    """Last judge HTTP attempt fields for failure log enrichment (T1)."""
    ctx = _judge_transport_context.get()
    if ctx is None:
        return {}
    return dict(ctx)


def judge_token_usage_from_transport() -> tuple[int | None, int | None]:
    """Input/output token counts from the last judge HTTP attempt."""
    transport = get_judge_transport_log_fields()
    input_tokens = transport.get("input_tokens")
    output_tokens = transport.get("output_tokens")
    return (
        input_tokens if isinstance(input_tokens, int) else None,
        output_tokens if isinstance(output_tokens, int) else None,
    )


def judge_raw_response_with_usage(raw: dict[str, Any]) -> dict[str, Any]:
    """Attach usage block from transport context for manifest persistence."""
    input_tokens, output_tokens = judge_token_usage_from_transport()
    if input_tokens is None and output_tokens is None:
        return raw
    usage: dict[str, int] = {}
    if input_tokens is not None:
        usage["input_tokens"] = input_tokens
    if output_tokens is not None:
        usage["output_tokens"] = output_tokens
    return {**raw, "usage": usage}


def _set_judge_transport_context(fields: dict[str, object]) -> None:
    _judge_transport_context.set(fields)


def record_judge_transport_failure(
    transport_base: dict[str, object],
    *,
    started: float,
    exc: httpx.HTTPError | ServiceUnavailableError,
) -> None:
    duration_ms = int((time.perf_counter() - started) * 1000)
    if isinstance(exc, ServiceUnavailableError):
        parse_error = exc.message
    else:
        parse_error = str(exc) or type(exc).__name__
    fields: dict[str, object] = {
        **transport_base,
        "duration_ms": duration_ms,
        "parse_error": parse_error,
        "error_type": type(exc).__name__,
    }
    if isinstance(exc, ServiceUnavailableError):
        preview = exc.details.get("response_body_preview")
        if isinstance(preview, str) and preview:
            fields["response_body_preview"] = preview
            fields["response_chars"] = len(preview)
    _set_judge_transport_context(fields)
