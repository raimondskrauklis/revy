# backend/app/integrations/moonshot_review.py
"""Moonshot Kimi review client — R4 (OpenAI-compatible chat completions)."""
from __future__ import annotations

import json
import time

import httpx

from app.constants.enums import GitHubReviewRunFailureClass
from app.core.config import settings
from app.core.exceptions import ServiceUnavailableError
from app.core.logging import get_logger
from app.integrations.judge_llm_errors import (
    JudgeParseError,
    parse_judge_payload,
    parse_llm_json_object,
    truncate_judge_response_text,
)
from app.integrations.judge_transport import (
    _set_judge_transport_context,
    record_judge_transport_failure,
)
from app.services.llm_call_recorder import (
    LlmAttemptCompleteContext,
    LlmAttemptFailContext,
    LlmAttemptStartContext,
    try_complete_attempt,
    try_fail_attempt,
    try_start_attempt,
)
from app.services.observability_failure import classify_failure_class

logger = get_logger(__name__)

MOONSHOT_API_URL = "https://api.moonshot.ai/v1/chat/completions"

PUBLISH_FORMATTER_API_CONTEXT = (
    "Publish formatter API (tests may call with these keyword arguments): "
    "format_summary_comment(*, generation_groups, pr_active_groups) in "
    "app.services.github_publish_formatter — generation_groups and pr_active_groups "
    "are valid parameter names, not typos."
)

REVIEW_SYSTEM_PROMPT = (
    "You are a senior code reviewer. Analyze the provided pull request context and "
    "return a single JSON object with shape "
    '{"findings":[{"severity":"info|warning|error|critical","category":'
    '"security|bug|performance|maintainability|other","title":"…","message":"…",'
    '"file_path":"optional/path","start_line":0,"end_line":0,'
    '"suggestion":"optional single-line replacement or omit",'
    '"potential_edge_case":false}]}. '
    "Set potential_edge_case to true only when the finding depends on a rare "
    "precondition, uncommon runtime state, or unusual input not evident in the "
    "diff; state the concrete trigger in message. Do not set it for style or bare "
    "speculation. Default false. "
    "start_line and end_line are new-file (post-change) line numbers in the diff. "
    "Include suggestion only for a concrete single-line fix on an anchored line; "
    "one physical line only — omit for architectural or multi-hunk fixes. "
    "Do not include style or lint findings. Return only valid JSON. "
    "Prioritize issues in the unified diff hunks below; use supplemental context "
    "only to validate cross-file impact. "
    f"{PUBLISH_FORMATTER_API_CONTEXT}"
)

ISSUE_COMMENT_FORMAT_SYSTEM_PROMPT = (
    "You format GitHub pull request review issue comments. "
    "Return ONLY raw GitHub-flavored markdown — no JSON wrapper, no code fences, "
    "no {\"body\": ...} or {\"review_comment\": ...} envelope. "
    "Use this section order: "
    "(1) `## Revy code review` markdown heading; "
    "(2) narrative paragraph (2-4 sentences: name top findings, merge-readiness); "
    "(3) **Merge recommendation:** one line verdict; "
    "(4) **Confidence score:** N/5 plus one-sentence rationale (why not higher/lower); "
    "(5) ### PR summary (lifetime) — heading stub only; do not render scan table, bullets, or <details> "
    "(deterministic post-process replaces the full lifetime block); "
    "(6) **Since last push:** resolution prose when provided; "
    "(7) ### Files needing attention bullet list; "
    "(8) ### This generation markdown heading with severity table (Severity | Category | Title | File — no message column); "
    "(9) ### Still open on PR markdown heading with severity table (same columns — PR-wide active findings); "
    "(10) <details><summary>Security review</summary>…</details> when security findings exist; "
    "(11) <details><summary>Important files changed</summary> table (File | Note)…</details>; "
    "(12) <details><summary>Review metadata</summary> with head_sha and revision…</details>. "
    "Use the provided confidence value and rationale hints. Do not use mermaid. "
    "Keep under 12000 characters."
)

_K2_RECOVERY_BUDGET = 65_536
_K2_THINKING_MODEL_PREFIXES = (
    "kimi-k2.7-code",
    "kimi-k2.6",
    "kimi-k2.5",
)
# Self-hosted DeepSeek on kp-ai (512K / 524288 context) — no third-party 32k cap.
_RDI_RECOVERY_BUDGET = 131_072
_DEEPSEEK_MODEL_PREFIXES = (
    "deepseek-v41",
    "deepseek-v4",
    "deepseek",
)


def _normalized_model_id(model_id: str) -> str:
    return model_id.strip()


def _model_basename(model: str) -> str:
    return model.strip().lower().rsplit("/", 1)[-1]


def _uses_k2_thinking_params(model: str) -> bool:
    basename = _model_basename(model)
    return any(basename.startswith(prefix) for prefix in _K2_THINKING_MODEL_PREFIXES)


def _uses_k3_params(model: str) -> bool:
    return _model_basename(model).startswith("kimi-k3")


def _uses_claude_chat_params(model: str) -> bool:
    # RTU LiteLLM rejects temperature != 1 for Claude (fable / sonnet / opus).
    return _model_basename(model).startswith("claude-")


def _uses_deepseek_params(model: str) -> bool:
    basename = _model_basename(model)
    return any(basename.startswith(prefix) for prefix in _DEEPSEEK_MODEL_PREFIXES)


def _reasoning_effort_for_profile(profile: str) -> str:
    normalized = (profile or "standard").strip().lower()
    if normalized == "critical":
        return "max"
    if normalized == "deep":
        return "high"
    return "high"


class LlmResponseTruncatedError(ServiceUnavailableError):
    def __init__(self) -> None:
        super().__init__(message="Review model response truncated", error_code="llm_truncated")


def can_retry_with_larger_budget(model: str) -> bool:
    if _uses_deepseek_params(model):
        return settings.revy_rdi_max_tokens < _RDI_RECOVERY_BUDGET
    return (
        _uses_k2_thinking_params(model)
        and settings.revy_moonshot_max_completion_tokens < _K2_RECOVERY_BUDGET
    )


def _token_count(usage: object, key: str) -> int | None:
    value = usage.get(key) if isinstance(usage, dict) else None
    return value if isinstance(value, int) else None


def _chat_completions_url() -> str:
    configured = getattr(settings, "moonshot_chat_completions_url", None)
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return MOONSHOT_API_URL


def _chat_completion_body(
    *,
    model: str,
    profile: str,
    messages: list[dict[str, str]],
    json_response: bool = True,
    recover_truncation: bool = False,
    provider: str,
) -> dict[str, object]:
    body: dict[str, object] = {
        "model": model,
        "messages": messages,
    }
    if json_response:
        body["response_format"] = {"type": "json_object"}
    if _uses_k3_params(model):
        # K3 API default max_completion_tokens is 131072 when omitted — do not cap lower.
        body["reasoning_effort"] = _reasoning_effort_for_profile(profile)
        return body
    if _uses_k2_thinking_params(model):
        # K2 thinking: reasoning_content + content share budget; API default ~1024 when omitted.
        budget = settings.revy_moonshot_max_completion_tokens
        body["max_completion_tokens"] = max(budget, _K2_RECOVERY_BUDGET) if recover_truncation else budget
        return body
    if _uses_deepseek_params(model):
        # Self-hosted DeepSeek spends reasoning tokens before visible content.
        # RDI LiteLLM proxy maps max_completion_tokens incorrectly -> use max_tokens.
        budget = settings.revy_rdi_max_tokens
        body["max_tokens"] = max(budget, _RDI_RECOVERY_BUDGET) if recover_truncation else budget
        if provider.strip().lower() == "moonshot":
            # Moonshot-hosted model: keep the legacy 0.2 temperature.
            body["temperature"] = 0.2
        else:
            # DeepSeek guidance: temperature=1.0, top_p=0.95 (RDI / self-hosted path).
            body["temperature"] = 1.0
            body["top_p"] = 0.95
        return body
    if _uses_claude_chat_params(model):
        # RTU: "does not support temperature=0.2. Only temperature=1 is supported."
        return body
    # Legacy Moonshot path keeps its original 0.2 temperature; do not silently
    # change it when tuning DeepSeek (switch back to Moonshot needs 0.2).
    body["temperature"] = 0.2
    return body


def _extract_message_content(choice: dict, *, model: str) -> str:
    finish_reason = choice.get("finish_reason")
    if finish_reason == "length":
        raise LlmResponseTruncatedError()
    message = choice.get("message")
    if not isinstance(message, dict):
        raise ServiceUnavailableError(
            message="Moonshot review response invalid",
            error_code="llm_error",
        )
    content = message.get("content")
    if isinstance(content, str) and content.strip():
        return content
    reasoning_content = message.get("reasoning_content")
    reasoning_chars = len(reasoning_content) if isinstance(reasoning_content, str) else 0
    logger.error(
        "moonshot_review_empty_content",
        extra={
            "model": model,
            "finish_reason": finish_reason,
            "has_reasoning_content": bool(reasoning_content),
            "reasoning_content_chars": reasoning_chars,
        },
    )
    raise ServiceUnavailableError(
        message="Moonshot review response invalid",
        error_code="llm_error",
    )


def _log_moonshot_error(response: httpx.Response, *, model: str) -> None:
    if response.status_code < 400:
        return
    logger.error(
        "moonshot_review_request_failed",
        extra={
            "status_code": response.status_code,
            "model": model,
            "body": response.text[:2000],
        },
    )


async def _complete_chat(
    client: httpx.AsyncClient,
    *,
    profile: str,
    system_prompt: str,
    user_prompt: str,
    model_id: str | None = None,
    timeout_seconds: float | None = None,
    json_response: bool = True,
    recover_truncation: bool = False,
    recorder: LlmAttemptStartContext | None = None,
    api_url: str | None = None,
    api_key: str | None = None,
    provider: str,
) -> str:
    if (api_url or "").strip():
        key = (api_key or "").strip()
    else:
        key = (api_key or settings.moonshot_api_key or "").strip()
    if not key:
        raise ServiceUnavailableError(
            message="LLM API is not configured",
            error_code="llm_disabled",
        )

    if model_id and model_id.strip():
        resolved_model = model_id
    elif api_url:
        resolved_model = settings.revy_rtu_model_for_profile(profile)
    else:
        resolved_model = settings.revy_moonshot_model_for_profile(profile)
    model = _normalized_model_id(resolved_model)
    url = (api_url or "").strip() or _chat_completions_url()
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    attempt_id = None
    attempt_started = time.monotonic()
    if recorder is not None:
        attempt_id = await try_start_attempt(recorder)
    body = _chat_completion_body(
        model=model,
        profile=profile,
        messages=messages,
        json_response=json_response,
        recover_truncation=recover_truncation,
        provider=provider,
    )
    try:
        response = await client.post(
            url,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=timeout_seconds
            or settings.revy_revision_llm_http_timeout_seconds(profile),
        )
        _log_moonshot_error(response, model=model)
        response.raise_for_status()
        data = response.json()
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise ServiceUnavailableError(
                message="Moonshot review response invalid",
                error_code="llm_error",
            )
        first = choices[0]
        if not isinstance(first, dict):
            raise ServiceUnavailableError(
                message="Moonshot review response invalid",
                error_code="llm_error",
            )
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        metadata = {
            "response_model": data.get("model") if isinstance(data.get("model"), str) else None,
            "input_tokens": _token_count(usage, "prompt_tokens"),
            "output_tokens": _token_count(usage, "completion_tokens"),
            "finish_reason": first.get("finish_reason") if isinstance(first.get("finish_reason"), str) else None,
            "wait_ms": int((time.monotonic() - attempt_started) * 1000),
            "http_status": response.status_code,
        }
        try:
            content = _extract_message_content(first, model=model)
        except LlmResponseTruncatedError:
            logger.warning(
                "review_model_response_truncated",
                extra={
                    **metadata,
                    "model": model,
                    "max_completion_tokens": body.get("max_completion_tokens"),
                    "reasoning_tokens": _token_count(usage.get("completion_tokens_details"), "reasoning_tokens"),
                },
            )
            if attempt_id is not None:
                await try_fail_attempt(
                    attempt_id,
                    context=LlmAttemptFailContext(
                        failure_class=GitHubReviewRunFailureClass.truncated,
                        **metadata,
                    ),
                )
            raise
        if attempt_id is not None:
            await try_complete_attempt(
                attempt_id,
                context=LlmAttemptCompleteContext(**metadata, response_text=content),
            )
        return content
    except httpx.TimeoutException as exc:
        if attempt_id is not None:
            await try_fail_attempt(
                attempt_id,
                context=LlmAttemptFailContext(
                    failure_class=GitHubReviewRunFailureClass.timeout,
                    wait_ms=int((time.monotonic() - attempt_started) * 1000),
                ),
                exc=exc,
            )
        raise
    except httpx.HTTPError as exc:
        if attempt_id is not None:
            http_status = (
                exc.response.status_code
                if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None
                else None
            )
            await try_fail_attempt(
                attempt_id,
                context=LlmAttemptFailContext(
                    failure_class=classify_failure_class(exc),
                    wait_ms=int((time.monotonic() - attempt_started) * 1000),
                    http_status=http_status,
                ),
                exc=exc,
            )
        raise
    except LlmResponseTruncatedError:
        raise
    except ServiceUnavailableError as exc:
        if attempt_id is not None:
            await try_fail_attempt(
                attempt_id,
                context=LlmAttemptFailContext(
                    failure_class=GitHubReviewRunFailureClass.parse_error,
                    wait_ms=int((time.monotonic() - attempt_started) * 1000),
                ),
                exc=exc,
            )
        raise
    except ValueError as exc:
        if attempt_id is not None:
            await try_fail_attempt(
                attempt_id,
                context=LlmAttemptFailContext(
                    failure_class=GitHubReviewRunFailureClass.parse_error,
                    wait_ms=int((time.monotonic() - attempt_started) * 1000),
                ),
                exc=exc,
            )
        raise
    except OSError as exc:
        if attempt_id is not None:
            await try_fail_attempt(
                attempt_id,
                context=LlmAttemptFailContext(
                    failure_class=classify_failure_class(exc),
                    wait_ms=int((time.monotonic() - attempt_started) * 1000),
                ),
                exc=exc,
            )
        raise


async def complete_review(
    client: httpx.AsyncClient,
    *,
    profile: str,
    user_prompt: str,
    model_id: str | None = None,
    timeout_seconds: float | None = None,
    api_url: str | None = None,
    api_key: str | None = None,
    recorder: LlmAttemptStartContext | None = None,
    recover_truncation: bool = False,
    provider: str,
) -> str:
    return await _complete_chat(
        client,
        profile=profile,
        system_prompt=REVIEW_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        model_id=model_id,
        timeout_seconds=timeout_seconds,
        json_response=True,
        recover_truncation=recover_truncation,
        recorder=recorder,
        api_url=api_url,
        api_key=api_key,
        provider=provider,
    )


async def complete_issue_comment_markdown(
    client: httpx.AsyncClient,
    *,
    profile: str,
    user_prompt: str,
    model_id: str | None = None,
    timeout_seconds: float | None = None,
    recorder: LlmAttemptStartContext | None = None,
    api_url: str | None = None,
    api_key: str | None = None,
    provider: str,
) -> str:
    """OpenAI-compatible chat completion for Greptile-shaped PR issue comments — markdown only."""
    return await _complete_chat(
        client,
        profile=profile,
        system_prompt=ISSUE_COMMENT_FORMAT_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        model_id=model_id,
        timeout_seconds=timeout_seconds,
        json_response=False,
        recorder=recorder,
        api_url=api_url,
        api_key=api_key,
        provider=provider,
    )


async def judge_finding(
    client: httpx.AsyncClient,
    *,
    user_prompt: str,
    model_id: str | None = None,
    timeout_seconds: float | None = None,
    system_prompt: str | None = None,
    api_url: str | None = None,
    api_key: str | None = None,
) -> dict:
    """OpenAI-compatible judge completion — used by the RDI provider."""
    from app.integrations.anthropic_review import JUDGE_SYSTEM_PROMPT

    _set_judge_transport_context({})
    key = (api_key or "").strip() or (settings.effective_rdi_api_key or "")
    if not key:
        raise ServiceUnavailableError(
            message="Judge LLM API is not configured",
            error_code="llm_disabled",
        )
    model = _normalized_model_id(model_id or settings.revy_rdi_model_judge)
    url = (api_url or "").strip() or settings.rdi_chat_completions_url
    timeout = timeout_seconds or settings.revy_revision_llm_http_timeout_seconds("standard")
    transport_base: dict[str, object] = {
        "profile": "rdi",
        "chat_completions_url": url,
        "model_id": model,
    }
    body = _chat_completion_body(
        model=model,
        profile="standard",
        messages=[
            {"role": "system", "content": system_prompt or JUDGE_SYSTEM_PROMPT},
            {"role": "user", "content": user_prompt},
        ],
        json_response=True,
        provider="rdi",
    )
    logger.info("judge_llm_request_started", extra=transport_base)
    started = time.perf_counter()
    try:
        response = await client.post(
            url,
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            json=body,
            timeout=timeout,
        )
        _log_moonshot_error(response, model=model)
        response.raise_for_status()
        data = response.json()
    except (httpx.HTTPError, ServiceUnavailableError) as exc:
        record_judge_transport_failure(transport_base, started=started, exc=exc)
        raise
    choices = data.get("choices") if isinstance(data, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        exc = ServiceUnavailableError(
            message="Moonshot review response invalid",
            error_code="llm_error",
            details={
                "response_body_preview": truncate_judge_response_text(json.dumps(data)),
            },
        )
        record_judge_transport_failure(transport_base, started=started, exc=exc)
        raise exc
    first = choices[0]
    usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
    usage_fields: dict[str, int] = {}
    input_tokens = _token_count(usage, "prompt_tokens")
    output_tokens = _token_count(usage, "completion_tokens")
    if input_tokens is not None:
        usage_fields["input_tokens"] = input_tokens
    if output_tokens is not None:
        usage_fields["output_tokens"] = output_tokens
    try:
        text = _extract_message_content(first, model=model)
    except ServiceUnavailableError as exc:
        duration_ms = int((time.perf_counter() - started) * 1000)
        transport_fields = {
            **transport_base,
            "duration_ms": duration_ms,
            "response_chars": 0,
            "parse_error": "judge_empty_text",
            "content_block_types": [],
            **usage_fields,
        }
        _set_judge_transport_context(transport_fields)
        raise JudgeParseError(
            "judge_empty_text",
            response_text=truncate_judge_response_text(json.dumps(data)),
        ) from exc
    duration_ms = int((time.perf_counter() - started) * 1000)
    transport_fields = {
        **transport_base,
        "duration_ms": duration_ms,
        "response_chars": len(text),
        **usage_fields,
    }
    _set_judge_transport_context(transport_fields)
    logger.info("judge_llm_request_completed", extra=transport_fields)
    return parse_judge_payload(text)


def parse_review_json(raw: str) -> list[dict]:
    """Parse LLM JSON payload — raises ValueError on invalid shape."""
    payload = parse_llm_json_object(raw)
    if not isinstance(payload, dict):
        raise ValueError("review_json_not_object")
    findings = payload.get("findings")
    if findings is None:
        return []
    if not isinstance(findings, list):
        raise ValueError("review_json_findings_not_list")
    return [item for item in findings if isinstance(item, dict)]
