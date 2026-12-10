# backend/app/integrations/voyage_embeddings.py
"""Voyage AI embeddings client — R3 indexing."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from uuid import UUID

import httpx

from app.constants.enums import (
    GitHubReviewRunFailureClass,
    LlmCallOperationName,
    LlmCallStepType,
)
from app.core.config import settings
from app.core.exceptions import ServiceUnavailableError
from app.core.logging import get_logger
from app.services.llm_call_recorder import (
    LlmAttemptCompleteContext,
    LlmAttemptFailContext,
    LlmAttemptStartContext,
    try_complete_attempt,
    try_fail_attempt,
    try_start_attempt,
)

logger = get_logger(__name__)

VOYAGE_API_URL = "https://api.voyageai.com/v1/embeddings"
BATCH_SIZE = 128
VOYAGE_API_MAX_BATCH_TOKENS = 320_000
# Pack below the API cap; server counts tokens after truncation.
VOYAGE_BATCH_TOKEN_BUDGET = 280_000
_BATCH_TOKEN_LIMIT_MARKER = "TOO_MANY_TOKENS_IN_BATCH"
MAX_EMBED_REQUEST_RETRIES = 5
RETRYABLE_STATUS_CODES = frozenset({429, 503})
_FLEXIBLE_DIMENSION_MODEL_PREFIXES = (
    "voyage-code-3",
    "voyage-code-4",
    "voyage-4",
    "voyage-3-large",
    "voyage-3.5",
)


def _estimate_text_tokens(text: str) -> int:
    stripped = text.strip()
    if not stripped:
        return 1
    return max(1, (len(stripped) + 3) // 4)


def pack_embedding_batches(
    texts: list[str],
    *,
    max_items: int = BATCH_SIZE,
    token_budget: int = VOYAGE_BATCH_TOKEN_BUDGET,
) -> list[list[str]]:
    if max_items < 1:
        msg = "max_items must be at least 1"
        raise ValueError(msg)
    if token_budget < 1:
        msg = "token_budget must be at least 1"
        raise ValueError(msg)
    batches: list[list[str]] = []
    current: list[str] = []
    current_tokens = 0
    for text in texts:
        tokens = _estimate_text_tokens(text)
        if tokens > token_budget:
            if current:
                batches.append(current)
                current = []
                current_tokens = 0
            batches.append([text])
            continue
        exceeds_items = bool(current) and len(current) >= max_items
        exceeds_tokens = bool(current) and current_tokens + tokens > token_budget
        if exceeds_items or exceeds_tokens:
            batches.append(current)
            current = [text]
            current_tokens = tokens
        else:
            current.append(text)
            current_tokens += tokens
    if current:
        batches.append(current)
    return batches


def _is_batch_token_limit_response(response: httpx.Response) -> bool:
    if response.status_code != 400:
        return False
    body = response.text
    if _BATCH_TOKEN_LIMIT_MARKER in body:
        return True
    lowered = body.lower()
    return "max allowed tokens per submitted batch" in lowered


@dataclass(slots=True)
class _EmbedAttemptNoAllocator:
    next_no: int

    def take(self) -> int:
        value = self.next_no
        self.next_no += 1
        return value


@dataclass(frozen=True, slots=True)
class VoyageEmbedRecorderContext:
    pipeline_run_id: UUID
    index_job_id: UUID
    request_model: str
    output_dimension: int | None = None
    attempt_no: int = 0


def _model_supports_output_dimension(model: str) -> bool:
    normalized = model.strip().lower()
    return any(normalized.startswith(prefix) for prefix in _FLEXIBLE_DIMENSION_MODEL_PREFIXES)


def _retry_after_seconds(response: httpx.Response, attempt: int) -> float:
    retry_after = response.headers.get("Retry-After")
    if retry_after:
        try:
            return max(float(retry_after), 1.0)
        except ValueError:
            pass
    return min(60.0, 2.0**attempt)


def _log_voyage_error(response: httpx.Response) -> None:
    if response.status_code < 400:
        return
    logger.error(
        "voyage_embeddings_request_failed",
        extra={
            "status_code": response.status_code,
            "model": settings.revy_embedding_model,
            "body": response.text[:2000],
        },
    )


def _embed_http_status(exc: BaseException) -> int | None:
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        return exc.response.status_code
    cause = exc.__cause__
    if isinstance(cause, httpx.HTTPStatusError) and cause.response is not None:
        return cause.response.status_code
    return None


def _embed_attempt_failure_class(
    exc: BaseException,
) -> GitHubReviewRunFailureClass | None:
    if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
        if exc.response.status_code == 429:
            return GitHubReviewRunFailureClass.rate_limit
        return GitHubReviewRunFailureClass.provider_error
    if isinstance(exc, httpx.TimeoutException):
        return GitHubReviewRunFailureClass.timeout
    if isinstance(exc, RuntimeError):
        cause = exc.__cause__
        if isinstance(cause, httpx.TimeoutException):
            return GitHubReviewRunFailureClass.timeout
        if isinstance(cause, httpx.HTTPStatusError) and cause.response is not None:
            if cause.response.status_code == 429:
                return GitHubReviewRunFailureClass.rate_limit
            return GitHubReviewRunFailureClass.provider_error
    if isinstance(exc, ServiceUnavailableError):
        return GitHubReviewRunFailureClass.parse_error
    return None


def _embed_attempt_fail_context(
    exc: BaseException,
    *,
    wait_ms: int,
) -> LlmAttemptFailContext:
    return LlmAttemptFailContext(
        failure_class=_embed_attempt_failure_class(exc),
        wait_ms=wait_ms,
        http_status=_embed_http_status(exc),
    )


async def _post_embeddings(
    client: httpx.AsyncClient,
    *,
    api_key: str,
    body: dict[str, object],
) -> httpx.Response:
    last_exc: BaseException | None = None
    for attempt in range(MAX_EMBED_REQUEST_RETRIES):
        try:
            response = await client.post(
                VOYAGE_API_URL,
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                },
                json=body,
                timeout=60.0,
            )
        except httpx.HTTPError as exc:
            last_exc = exc
            if attempt >= MAX_EMBED_REQUEST_RETRIES - 1:
                raise RuntimeError("voyage_embeddings_retry_exhausted") from exc
            wait_seconds = min(60.0, 2.0**attempt)
            if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
                wait_seconds = _retry_after_seconds(exc.response, attempt)
            logger.warning(
                "voyage_embeddings_request_retry",
                extra={
                    "attempt": attempt + 1,
                    "wait_seconds": wait_seconds,
                    "model": settings.revy_embedding_model,
                },
            )
            await asyncio.sleep(wait_seconds)
            continue
        if response.status_code not in RETRYABLE_STATUS_CODES:
            return response
        if attempt >= MAX_EMBED_REQUEST_RETRIES - 1:
            _log_voyage_error(response)
            response.raise_for_status()
        wait_seconds = _retry_after_seconds(response, attempt)
        logger.warning(
            "voyage_embeddings_rate_limited",
            extra={
                "status_code": response.status_code,
                "attempt": attempt + 1,
                "wait_seconds": wait_seconds,
                "model": settings.revy_embedding_model,
            },
        )
        await asyncio.sleep(wait_seconds)
    raise RuntimeError("voyage_embeddings_retry_exhausted") from last_exc


def _embedding_request_body(
    texts: list[str],
    *,
    input_type: str,
    model: str,
    output_dimension: int | None = None,
) -> dict[str, object]:
    body: dict[str, object] = {
        "input": texts,
        "model": model,
        "input_type": input_type,
    }
    if _model_supports_output_dimension(model):
        dimension = output_dimension if output_dimension is not None else settings.revy_embedding_dimensions
        body["output_dimension"] = dimension
    return body


def _require_embeddings_enabled() -> None:
    if not settings.embeddings_enabled:
        raise ServiceUnavailableError(
            message="Embeddings API is not configured",
            error_code="embeddings_disabled",
        )


def _parse_embedding_vectors(data: object) -> list[list[float]]:
    if not isinstance(data, dict):
        raise ServiceUnavailableError(
            message="Voyage embeddings response invalid",
            error_code="embeddings_error",
        )
    items = data.get("data")
    if not isinstance(items, list):
        raise ServiceUnavailableError(
            message="Voyage embeddings response invalid",
            error_code="embeddings_error",
        )
    vectors: list[list[float]] = []
    for item in items:
        if isinstance(item, dict) and isinstance(item.get("embedding"), list):
            vectors.append(item["embedding"])
            continue
        raise ServiceUnavailableError(
            message="Voyage embeddings response invalid",
            error_code="embeddings_error",
        )
    return vectors


async def _embed_document_batch(
    client: httpx.AsyncClient,
    *,
    api_key: str,
    batch: list[str],
    model: str,
    dimension: int | None,
    recorder: VoyageEmbedRecorderContext | None,
    attempt_allocator: _EmbedAttemptNoAllocator | None,
) -> list[list[float]]:
    attempt_id = None
    attempt_started = time.monotonic()
    attempt_no = attempt_allocator.take() if attempt_allocator is not None else 0
    if recorder is not None:
        attempt_id = await try_start_attempt(
            LlmAttemptStartContext(
                pipeline_run_id=recorder.pipeline_run_id,
                review_run_id=None,
                index_job_id=recorder.index_job_id,
                step_type=LlmCallStepType.index_embed,
                operation_name=LlmCallOperationName.embeddings,
                attempt_no=attempt_no,
                provider="voyage",
                request_model=model,
                batch_size=len(batch),
            )
        )
    try:
        response = await _post_embeddings(
            client,
            api_key=api_key,
            body=_embedding_request_body(
                batch,
                input_type="document",
                model=model,
                output_dimension=dimension,
            ),
        )
        if _is_batch_token_limit_response(response):
            if len(batch) <= 1:
                _log_voyage_error(response)
                response.raise_for_status()
            mid = len(batch) // 2
            logger.warning(
                "voyage_embeddings_batch_token_limit_split",
                extra={
                    "status_code": response.status_code,
                    "batch_size": len(batch),
                    "model": model,
                    "left_size": mid,
                    "right_size": len(batch) - mid,
                    "body": response.text[:500],
                },
            )
            token_exc = httpx.HTTPStatusError(
                "voyage batch token limit",
                request=response.request,
                response=response,
            )
            if attempt_id is not None:
                await try_fail_attempt(
                    attempt_id,
                    context=_embed_attempt_fail_context(
                        token_exc,
                        wait_ms=int((time.monotonic() - attempt_started) * 1000),
                    ),
                    exc=token_exc,
                )
                attempt_id = None
            left = await _embed_document_batch(
                client,
                api_key=api_key,
                batch=batch[:mid],
                model=model,
                dimension=dimension,
                recorder=recorder,
                attempt_allocator=attempt_allocator,
            )
            right = await _embed_document_batch(
                client,
                api_key=api_key,
                batch=batch[mid:],
                model=model,
                dimension=dimension,
                recorder=recorder,
                attempt_allocator=attempt_allocator,
            )
            return left + right

        _log_voyage_error(response)
        response.raise_for_status()
        vectors = _parse_embedding_vectors(response.json())
        if attempt_id is not None:
            await try_complete_attempt(
                attempt_id,
                context=LlmAttemptCompleteContext(
                    wait_ms=int((time.monotonic() - attempt_started) * 1000),
                    http_status=response.status_code,
                ),
            )
        return vectors
    except (
        httpx.HTTPStatusError,
        httpx.TimeoutException,
        ServiceUnavailableError,
        ValueError,
        RuntimeError,
        OSError,
    ) as exc:
        if attempt_id is not None:
            await try_fail_attempt(
                attempt_id,
                context=_embed_attempt_fail_context(
                    exc,
                    wait_ms=int((time.monotonic() - attempt_started) * 1000),
                ),
                exc=exc,
            )
        raise


async def embed_texts(
    client: httpx.AsyncClient,
    texts: list[str],
    *,
    request_model: str | None = None,
    output_dimension: int | None = None,
    recorder: VoyageEmbedRecorderContext | None = None,
) -> list[list[float]]:
    _require_embeddings_enabled()
    if not texts:
        return []

    api_key = settings.voyage_api_key
    if not api_key:
        raise ServiceUnavailableError(
            message="Embeddings API is not configured",
            error_code="embeddings_disabled",
        )

    model = request_model or settings.revy_embedding_model
    dimension = output_dimension
    if dimension is None and recorder is not None:
        dimension = recorder.output_dimension
    vectors: list[list[float]] = []
    attempt_allocator = (
        _EmbedAttemptNoAllocator(next_no=recorder.attempt_no) if recorder is not None else None
    )
    for batch in pack_embedding_batches(texts):
        batch_vectors = await _embed_document_batch(
            client,
            api_key=api_key,
            batch=batch,
            model=model,
            dimension=dimension,
            recorder=recorder,
            attempt_allocator=attempt_allocator,
        )
        vectors.extend(batch_vectors)
    return vectors


async def embed_query(client: httpx.AsyncClient, query: str) -> list[float]:
    _require_embeddings_enabled()
    api_key = settings.voyage_api_key
    if not api_key:
        raise ServiceUnavailableError(
            message="Embeddings API is not configured",
            error_code="embeddings_disabled",
        )

    model = settings.revy_embedding_model
    response = await _post_embeddings(
        client,
        api_key=api_key,
        body=_embedding_request_body([query], input_type="query", model=model),
    )
    _log_voyage_error(response)
    response.raise_for_status()
    data = response.json()
    items = data.get("data")
    if not isinstance(items, list) or not items:
        raise ServiceUnavailableError(
            message="Voyage embeddings response invalid",
            error_code="embeddings_error",
        )
    embedding = items[0].get("embedding") if isinstance(items[0], dict) else None
    if not isinstance(embedding, list):
        raise ServiceUnavailableError(
            message="Voyage embeddings response invalid",
            error_code="embeddings_error",
        )
    return embedding
