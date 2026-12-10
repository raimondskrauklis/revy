# backend/tests/unit/test_voyage_embeddings.py
"""Voyage embeddings client — R3."""
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from app.core.exceptions import ServiceUnavailableError
from app.integrations import voyage_embeddings


@pytest.mark.asyncio
async def test_embed_texts_disabled_raises():
    client = AsyncMock()
    with patch("app.integrations.voyage_embeddings.settings") as mock_settings:
        mock_settings.embeddings_enabled = False
        with pytest.raises(ServiceUnavailableError) as exc:
            await voyage_embeddings.embed_texts(client, ["hello"])
    assert exc.value.error_code == "embeddings_disabled"


@pytest.mark.asyncio
async def test_embed_texts_returns_vectors():
    client = AsyncMock()
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json = MagicMock(return_value={"data": [{"embedding": [0.1, 0.2]}]})
    client.post = AsyncMock(return_value=response)

    with patch("app.integrations.voyage_embeddings.settings") as mock_settings:
        mock_settings.embeddings_enabled = True
        mock_settings.voyage_api_key = "key"
        mock_settings.revy_embedding_model = "voyage-code-3"
        mock_settings.revy_embedding_dimensions = 1024
        vectors = await voyage_embeddings.embed_texts(client, ["hello"])

    assert vectors == [[0.1, 0.2]]
    payload = client.post.await_args.kwargs["json"]
    assert payload["model"] == "voyage-code-3"
    assert payload["output_dimension"] == 1024


@pytest.mark.asyncio
async def test_embed_texts_omits_output_dimension_for_fixed_dim_models():
    client = AsyncMock()
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json = MagicMock(return_value={"data": [{"embedding": [0.1, 0.2]}]})
    client.post = AsyncMock(return_value=response)

    with patch("app.integrations.voyage_embeddings.settings") as mock_settings:
        mock_settings.embeddings_enabled = True
        mock_settings.voyage_api_key = "key"
        mock_settings.revy_embedding_model = "voyage-3-lite"
        mock_settings.revy_embedding_dimensions = 512
        await voyage_embeddings.embed_texts(client, ["hello"])

    payload = client.post.await_args.kwargs["json"]
    assert "output_dimension" not in payload


def test_parse_embedding_vectors_requires_expected_count():
    data = {"data": [{"embedding": [0.1]}]}
    with pytest.raises(ServiceUnavailableError) as exc:
        voyage_embeddings._parse_embedding_vectors(data, expected_count=2)
    assert exc.value.error_code == "embeddings_error"


@pytest.mark.asyncio
async def test_embed_texts_raises_on_malformed_embedding_item():
    client = AsyncMock()
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json = MagicMock(return_value={"data": [{"not_embedding": True}]})
    client.post = AsyncMock(return_value=response)

    with patch("app.integrations.voyage_embeddings.settings") as mock_settings:
        mock_settings.embeddings_enabled = True
        mock_settings.voyage_api_key = "key"
        mock_settings.revy_embedding_model = "voyage-code-3"
        mock_settings.revy_embedding_dimensions = 1024
        with pytest.raises(ServiceUnavailableError) as exc:
            await voyage_embeddings.embed_texts(client, ["hello"])

    assert exc.value.error_code == "embeddings_error"


@pytest.mark.asyncio
async def test_embed_texts_retries_rate_limited_response():
    client = AsyncMock()
    rate_limited = MagicMock()
    rate_limited.status_code = 429
    rate_limited.headers = {"Retry-After": "2"}
    rate_limited.text = "Too Many Requests"
    success = MagicMock()
    success.status_code = 200
    success.raise_for_status = MagicMock()
    success.json = MagicMock(return_value={"data": [{"embedding": [0.1, 0.2]}]})
    client.post = AsyncMock(side_effect=[rate_limited, success])

    with patch("app.integrations.voyage_embeddings.settings") as mock_settings:
        mock_settings.embeddings_enabled = True
        mock_settings.voyage_api_key = "key"
        mock_settings.revy_embedding_model = "voyage-code-3"
        mock_settings.revy_embedding_dimensions = 1024
        with patch("app.integrations.voyage_embeddings.asyncio.sleep", AsyncMock()) as sleep_mock:
            vectors = await voyage_embeddings.embed_texts(client, ["hello"])

    assert vectors == [[0.1, 0.2]]
    sleep_mock.assert_awaited_once_with(2.0)
    assert client.post.await_count == 2


@pytest.mark.asyncio
async def test_embed_texts_logs_voyage_error_body():
    client = AsyncMock()
    response = MagicMock()
    response.status_code = 400
    response.text = "Invalid model"
    response.raise_for_status = MagicMock(side_effect=Exception("400"))
    client.post = AsyncMock(return_value=response)

    with patch("app.integrations.voyage_embeddings.settings") as mock_settings:
        mock_settings.embeddings_enabled = True
        mock_settings.voyage_api_key = "key"
        mock_settings.revy_embedding_model = "oyage-code-3"
        mock_settings.revy_embedding_dimensions = 1024
        with patch("app.integrations.voyage_embeddings.logger") as logger_mock:
            with pytest.raises(Exception, match="400"):
                await voyage_embeddings.embed_texts(client, ["hello"])

    logger_mock.error.assert_called_once()
    assert logger_mock.error.call_args.args[0] == "voyage_embeddings_request_failed"


def test_mean_pool_vectors_averages_rows():
    pooled = voyage_embeddings._mean_pool_vectors([[1.0, 3.0], [3.0, 5.0]])
    assert pooled == [2.0, 4.0]


def test_split_text_to_estimated_token_parts_splits_large_input():
    text = "a" * 100
    parts = voyage_embeddings._split_text_to_estimated_token_parts(text, token_budget=10)
    assert len(parts) > 1
    assert "".join(parts) == text


def test_split_text_to_estimated_token_parts_preserves_utf8():
    text = ("你" * 30) + ("🙂" * 30)
    parts = voyage_embeddings._split_text_to_estimated_token_parts(text, token_budget=8)
    assert len(parts) > 1
    assert "".join(parts) == text


def test_estimate_text_tokens_uses_utf8_byte_length():
    ascii_text = "a" * 8
    cjk_text = "你" * 4
    assert voyage_embeddings._estimate_text_tokens(ascii_text) == 2
    assert voyage_embeddings._estimate_text_tokens(cjk_text) > 2


def test_pack_embedding_batches_splits_by_token_budget():
    ten_tokens = "a" * 40
    batches = voyage_embeddings.pack_embedding_batches(
        [ten_tokens, ten_tokens, ten_tokens],
        max_items=128,
        token_budget=25,
    )
    assert len(batches) == 2
    assert len(batches[0]) == 2
    assert len(batches[1]) == 1


def test_pack_embedding_batches_respects_max_items():
    batches = voyage_embeddings.pack_embedding_batches(
        ["a", "b", "c", "d", "e"],
        max_items=2,
        token_budget=1_000_000,
    )
    assert batches == [["a", "b"], ["c", "d"], ["e"]]


def test_is_batch_token_limit_response_matches_voyage_error():
    response = MagicMock()
    response.status_code = 400
    response.text = (
        'Invalid request: Your batch has 784405 tokens, '
        "but the max allowed tokens per submitted batch is 320000. "
        "Error code: TOO_MANY_TOKENS_IN_BATCH"
    )
    assert voyage_embeddings._is_batch_token_limit_response(response) is True


@pytest.mark.asyncio
async def test_embed_texts_splits_oversized_batch_on_token_limit():
    client = AsyncMock()
    texts = ["alpha", "beta"]

    token_limit = MagicMock()
    token_limit.status_code = 400
    token_limit.text = "TOO_MANY_TOKENS_IN_BATCH"
    token_limit.request = httpx.Request("POST", voyage_embeddings.VOYAGE_API_URL)
    token_limit.raise_for_status = MagicMock(
        side_effect=httpx.HTTPStatusError(
            "bad request",
            request=token_limit.request,
            response=token_limit,
        )
    )

    success = MagicMock()
    success.status_code = 200
    success.raise_for_status = MagicMock()
    success.json = MagicMock(return_value={"data": [{"embedding": [0.1]}]})

    async def fake_post(*_args, **kwargs):
        payload = kwargs["json"]
        inputs = payload["input"]
        if len(inputs) > 1:
            return token_limit
        success.json = MagicMock(
            return_value={"data": [{"embedding": [float(len(inputs))]}]}
        )
        return success

    client.post = AsyncMock(side_effect=fake_post)

    with patch("app.integrations.voyage_embeddings.settings") as mock_settings:
        mock_settings.embeddings_enabled = True
        mock_settings.voyage_api_key = "key"
        mock_settings.revy_embedding_model = "voyage-code-3"
        mock_settings.revy_embedding_dimensions = 1024
        with patch(
            "app.integrations.voyage_embeddings.pack_embedding_batches",
            return_value=[texts],
        ):
            vectors = await voyage_embeddings.embed_texts(client, texts)

    assert vectors == [[1.0], [1.0]]
    assert client.post.await_count == 3
