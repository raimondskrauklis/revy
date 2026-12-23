# backend/tests/unit/test_moonshot_review.py
"""Moonshot review client — R4."""
import json
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from app.constants.enums import GitHubReviewRunFailureClass, LlmCallOperationName, LlmCallStepType
from app.core.exceptions import ServiceUnavailableError
from app.integrations.moonshot_review import (
    ISSUE_COMMENT_FORMAT_SYSTEM_PROMPT,
    PUBLISH_FORMATTER_API_CONTEXT,
    REVIEW_SYSTEM_PROMPT,
    LlmResponseTruncatedError,
    _chat_completion_body,
    _extract_message_content,
    can_retry_with_larger_budget,
    complete_issue_comment_markdown,
    complete_review,
    parse_review_json,
)
from app.services.llm_call_recorder import LlmAttemptStartContext


@pytest.mark.asyncio
async def test_complete_review_disabled_raises():
    client = AsyncMock(spec=httpx.AsyncClient)
    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.moonshot_api_key = None
        with pytest.raises(ServiceUnavailableError) as exc:
            await complete_review(client, profile="standard", user_prompt="review this", provider="moonshot")
    assert exc.value.error_code == "llm_disabled"


@pytest.mark.asyncio
async def test_complete_review_returns_content():
    payload = {
        "choices": [{"message": {"content": json.dumps({"findings": []})}}],
    }
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post = AsyncMock(return_value=response)

    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.moonshot_api_key = "test-key"
        mock_settings.moonshot_chat_completions_url = "https://api.moonshot.ai/v1/chat/completions"
        mock_settings.revy_moonshot_model_for_profile.return_value = "kimi-k2.7-code"
        mock_settings.revy_moonshot_max_completion_tokens = 32768
        mock_settings.revy_revision_llm_http_timeout_seconds.return_value = 60.0
        content = await complete_review(client, profile="standard", user_prompt="review", provider="moonshot")

    assert json.loads(content)["findings"] == []
    assert client.post.call_args.args[0] == "https://api.moonshot.ai/v1/chat/completions"
    post_kwargs = client.post.call_args.kwargs
    body = post_kwargs["json"]
    assert body["model"] == "kimi-k2.7-code"
    assert body["response_format"] == {"type": "json_object"}
    assert "temperature" not in body
    assert "thinking" not in body
    assert body["max_completion_tokens"] == 32768


@pytest.mark.asyncio
async def test_complete_review_rtu_override_uses_api_url_and_key():
    payload = {
        "choices": [{"message": {"content": json.dumps({"findings": []})}}],
    }
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post = AsyncMock(return_value=response)

    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.moonshot_api_key = None
        mock_settings.revy_moonshot_max_completion_tokens = 32768
        mock_settings.revy_revision_llm_http_timeout_seconds.return_value = 60.0
        content = await complete_review(
            client,
            profile="standard",
            user_prompt="review",
            model_id="azure_ai/kimi-k2.7-code",
            api_url="https://llm.ai.rtu.lv/v1/chat/completions",
            api_key="rtu-key",
            provider="rtu",
        )

    assert json.loads(content)["findings"] == []
    assert client.post.call_args.args[0] == "https://llm.ai.rtu.lv/v1/chat/completions"
    assert client.post.call_args.kwargs["headers"]["Authorization"] == "Bearer rtu-key"
    assert client.post.call_args.kwargs["json"]["model"] == "azure_ai/kimi-k2.7-code"


@pytest.mark.asyncio
async def test_complete_review_custom_api_url_does_not_fall_back_to_moonshot_key():
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post = AsyncMock()
    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.moonshot_api_key = "moonshot-secret"
        with pytest.raises(ServiceUnavailableError) as exc:
            await complete_review(
                client,
                profile="standard",
                user_prompt="review",
                model_id="azure_ai/kimi-k2.7-code",
                api_url="https://llm.ai.rtu.lv/v1/chat/completions",
                provider="rtu",
            )
    assert exc.value.error_code == "llm_disabled"
    client.post.assert_not_called()


def test_parse_review_json_valid():
    raw = json.dumps(
        {
            "findings": [
                {
                    "severity": "warning",
                    "category": "bug",
                    "title": "Null check",
                    "message": "Possible null dereference",
                }
            ]
        }
    )
    findings = parse_review_json(raw)
    assert len(findings) == 1
    assert findings[0]["title"] == "Null check"


def test_parse_review_json_invalid_raises():
    with pytest.raises(ValueError):
        parse_review_json(json.dumps([]))


def test_parse_review_json_rejects_non_list_findings():
    with pytest.raises(ValueError, match="review_json_findings_not_list"):
        parse_review_json(json.dumps({"findings": {"title": "x"}}))


def test_parse_review_json_strips_markdown_fence():
    raw = """```json
{"findings": [{"title": "x", "severity": "info", "category": "other", "message": "m"}]}
```"""
    findings = parse_review_json(raw)
    assert len(findings) == 1
    assert findings[0]["title"] == "x"


def test_chat_completion_body_k2_7_code_omits_temperature():
    body = _chat_completion_body(
        model="kimi-k2.7-code",
        profile="standard",
        messages=[{"role": "user", "content": "x"}],
        provider="moonshot",
    )
    assert "temperature" not in body
    assert "thinking" not in body
    assert body["max_completion_tokens"] == 32768
    assert "reasoning_effort" not in body


def test_chat_completion_body_rtu_kimi_uses_k2_thinking_params():
    body = _chat_completion_body(
        model="azure_ai/kimi-k2.7-code",
        profile="standard",
        messages=[{"role": "user", "content": "x"}],
        provider="rtu",
    )
    assert "temperature" not in body
    assert body["max_completion_tokens"] == 32768


def test_chat_completion_body_rtu_fable_omits_temperature():
    body = _chat_completion_body(
        model="azure_ai/claude-fable-5-1",
        profile="deep",
        messages=[{"role": "user", "content": "x"}],
        provider="rtu",
    )
    assert "temperature" not in body
    assert body["response_format"] == {"type": "json_object"}
    assert "max_completion_tokens" not in body


def test_chat_completion_body_k3_deep_uses_high_reasoning():
    body = _chat_completion_body(
        model="kimi-k3",
        profile="deep",
        messages=[{"role": "user", "content": "x"}],
        provider="moonshot",
    )
    assert "temperature" not in body
    assert body["reasoning_effort"] == "high"
    assert "max_completion_tokens" not in body
    assert "thinking" not in body


def test_chat_completion_body_k3_critical_uses_max_reasoning():
    body = _chat_completion_body(
        model="kimi-k3",
        profile="critical",
        messages=[{"role": "user", "content": "x"}],
        provider="moonshot",
    )
    assert body["reasoning_effort"] == "max"
    assert "max_completion_tokens" not in body


def test_chat_completion_body_legacy_uses_temperature():
    body = _chat_completion_body(
        model="moonshot-v1-8k",
        profile="standard",
        messages=[{"role": "user", "content": "x"}],
        provider="moonshot",
    )
    assert body["temperature"] == 0.2
    assert "max_completion_tokens" not in body
    assert "thinking" not in body
    assert "reasoning_effort" not in body


@pytest.mark.parametrize(
    "model_id",
    [
        "kimi-k2.7-code",
        "azure_ai/kimi-k2.7-code",
        "acme/kimi-k2.7-code-20251101",
        "kimi-k2.6",
        "litellm/kimi-k2.5-preview",
    ],
)
def test_can_retry_with_larger_budget_accepts_k2_thinking_models(model_id):
    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.revy_moonshot_max_completion_tokens = 32768
        assert can_retry_with_larger_budget(model_id)


@pytest.mark.parametrize("model_id", ["kimi-k3", "claude-sonnet-5", "gpt-4"])
def test_can_retry_with_larger_budget_rejects_non_k2_thinking(model_id):
    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.revy_moonshot_max_completion_tokens = 32768
        assert not can_retry_with_larger_budget(model_id)


@pytest.mark.parametrize("content", ["", '{"findings":[]}'])
def test_extract_message_content_length_finish_reason(content):
    with pytest.raises(LlmResponseTruncatedError) as exc:
        _extract_message_content(
            {
                "finish_reason": "length",
                "message": {"content": content, "reasoning_content": "thoughts"},
            },
            model="kimi-k2.7-code",
        )
    assert exc.value.error_code == "llm_truncated"


@pytest.mark.asyncio
async def test_review_records_truncation_usage_and_sends_recovery_budget(monkeypatch):
    monkeypatch.setattr("app.integrations.moonshot_review.settings.revy_moonshot_max_completion_tokens", 32768)
    response = httpx.Response(
        200,
        request=httpx.Request("POST", "https://example.com/chat/completions"),
        json={
            "model": "azure_ai/kimi-k2.7-code",
            "choices": [{"finish_reason": "length", "message": {"content": ""}}],
            "usage": {"prompt_tokens": 1024, "completion_tokens": 65536},
        },
    )
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post.return_value = response
    attempt_id = uuid4()
    recorder = LlmAttemptStartContext(
        pipeline_run_id=uuid4(),
        review_run_id=uuid4(),
        index_job_id=None,
        step_type=LlmCallStepType.review,
        operation_name=LlmCallOperationName.chat,
        attempt_no=1,
        provider="rtu",
        request_model="azure_ai/kimi-k2.7-code",
    )

    with (
        patch("app.integrations.moonshot_review.try_start_attempt", AsyncMock(return_value=attempt_id)) as start,
        patch("app.integrations.moonshot_review.try_fail_attempt", AsyncMock()) as fail,
        patch("app.integrations.moonshot_review.try_complete_attempt", AsyncMock()) as complete,
        pytest.raises(LlmResponseTruncatedError),
    ):
        await complete_review(
            client,
            profile="standard",
            user_prompt="review",
            model_id=recorder.request_model,
            api_url=str(response.request.url),
            api_key="test-key",
            timeout_seconds=60,
            recorder=recorder,
            recover_truncation=True,
            provider="rtu",
        )

    assert client.post.call_args.kwargs["json"]["max_completion_tokens"] == 65536
    start.assert_awaited_once_with(recorder)
    fail.assert_awaited_once()
    complete.assert_not_awaited()
    assert fail.await_args.args == (attempt_id,)
    context = fail.await_args.kwargs["context"]
    assert context.failure_class == GitHubReviewRunFailureClass.truncated
    assert context.finish_reason == "length"
    assert context.http_status == 200
    assert (context.input_tokens, context.output_tokens) == (1024, 65536)
    assert context.response_text is None


def test_review_system_prompt_appends_publish_formatter_api_block():
    assert REVIEW_SYSTEM_PROMPT.endswith(PUBLISH_FORMATTER_API_CONTEXT)
    assert (
        "format_summary_comment(*, generation_groups, pr_active_groups)"
        in PUBLISH_FORMATTER_API_CONTEXT
    )
    assert "valid parameter names, not typos" in PUBLISH_FORMATTER_API_CONTEXT


def test_issue_comment_format_system_prompt_lists_required_sections():
    prompt = ISSUE_COMMENT_FORMAT_SYSTEM_PROMPT.lower()
    assert "short narrative" not in prompt
    assert "rationale" in prompt
    assert "merge recommendation" in prompt
    assert "this generation" in prompt
    assert "still open on pr" in prompt
    assert "pr summary" in prompt
    assert "heading stub only" in prompt
    assert "deterministic post-process" in prompt
    assert "security review" in prompt
    assert "important files changed" in prompt


@pytest.mark.asyncio
async def test_complete_issue_comment_markdown_uses_issue_comment_system_prompt():
    payload = {
        "choices": [{"message": {"content": "## Revy code review\n\n**Confidence score:** 4/5"}}],
    }
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post = AsyncMock(return_value=response)

    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.moonshot_api_key = "test-key"
        mock_settings.revy_moonshot_model_for_profile.return_value = "kimi-k2.7-code"
        mock_settings.revy_moonshot_max_completion_tokens = 32768
        mock_settings.revy_revision_llm_http_timeout_seconds.return_value = 60.0
        await complete_issue_comment_markdown(
            client,
            profile="standard",
            user_prompt="format this",
            provider="moonshot",
        )

    body = client.post.call_args.kwargs["json"]
    messages = body["messages"]
    assert messages[0]["role"] == "system"
    assert messages[0]["content"] == ISSUE_COMMENT_FORMAT_SYSTEM_PROMPT


@pytest.mark.asyncio
async def test_complete_issue_comment_markdown_returns_markdown_without_json_format():
    payload = {
        "choices": [{"message": {"content": "## Revy code review\n\n**Confidence score:** 4/5"}}],
    }
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post = AsyncMock(return_value=response)

    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.moonshot_api_key = "test-key"
        mock_settings.revy_moonshot_model_for_profile.return_value = "kimi-k2.7-code"
        mock_settings.revy_moonshot_max_completion_tokens = 32768
        mock_settings.revy_revision_llm_http_timeout_seconds.return_value = 60.0
        content = await complete_issue_comment_markdown(
            client,
            profile="standard",
            user_prompt="format this",
            provider="moonshot",
        )

    assert content.startswith("## Revy code review")
    body = client.post.call_args.kwargs["json"]
    assert "response_format" not in body


def test_chat_completion_body_json_response_false_omits_response_format():
    body = _chat_completion_body(
        model="moonshot-v1-8k",
        profile="standard",
        messages=[{"role": "user", "content": "x"}],
        json_response=False,
        provider="moonshot",
    )
    assert "response_format" not in body
    assert body["temperature"] == 0.2


def test_chat_completion_body_deepseek_uses_max_tokens_and_rdi_budget():
    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.revy_rdi_max_tokens = 65536
        body = _chat_completion_body(
            model="deepseek-v41-flash",
            profile="standard",
            messages=[{"role": "user", "content": "x"}],
            provider="rdi",
        )
    assert body["max_tokens"] == 65536
    assert body["temperature"] == 1.0
    assert body["top_p"] == 0.95
    assert "max_completion_tokens" not in body
    assert body["response_format"] == {"type": "json_object"}


def test_chat_completion_body_deepseek_moonshot_provider_keeps_legacy_temperature():
    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.revy_rdi_max_tokens = 65536
        body = _chat_completion_body(
            model="deepseek-v41-flash",
            profile="standard",
            messages=[{"role": "user", "content": "x"}],
            provider="moonshot",
        )
    assert body["temperature"] == 0.2
    assert "top_p" not in body


def test_chat_completion_body_deepseek_recovery_uses_larger_budget():
    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.revy_rdi_max_tokens = 65536
        body = _chat_completion_body(
            model="deepseek-v41-flash",
            profile="standard",
            messages=[{"role": "user", "content": "x"}],
            recover_truncation=True,
            provider="rdi",
        )
    assert body["max_tokens"] == 131072


def test_can_retry_with_larger_budget_accepts_deepseek_below_cap():
    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.revy_rdi_max_tokens = 65536
        assert can_retry_with_larger_budget("deepseek-v41-flash")
        mock_settings.revy_rdi_max_tokens = 131072
        assert not can_retry_with_larger_budget("deepseek-v41-flash")


@pytest.mark.asyncio
async def test_judge_finding_rdi_uses_chat_completions_and_records_usage():
    payload = {
        "model": "deepseek-v41-flash",
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"content": json.dumps({"outcome": "upheld", "notes": "ok"})},
            }
        ],
        "usage": {"prompt_tokens": 120, "completion_tokens": 40},
    }
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post = AsyncMock(return_value=response)

    from app.integrations import moonshot_review
    from app.integrations.judge_transport import (
        get_judge_transport_log_fields,
        judge_raw_response_with_usage,
        judge_token_usage_from_transport,
    )

    with patch("app.integrations.moonshot_review.settings") as mock_settings:
        mock_settings.effective_rdi_api_key = "rdi-key"
        mock_settings.rdi_chat_completions_url = "https://llm.rdi.services/v1/chat/completions"
        mock_settings.revy_rdi_model_judge = "deepseek-v41-flash"
        mock_settings.revy_rdi_max_tokens = 65536
        mock_settings.revy_revision_llm_http_timeout_seconds.return_value = 60.0
        result = await moonshot_review.judge_finding(
            client,
            user_prompt="judge this",
            model_id="deepseek-v41-flash",
            api_url="https://llm.rdi.services/v1/chat/completions",
            api_key="rdi-key",
            timeout_seconds=30.0,
        )

    assert result["outcome"] == "upheld"
    assert client.post.call_args.args[0] == "https://llm.rdi.services/v1/chat/completions"
    assert client.post.call_args.kwargs["headers"]["Authorization"] == "Bearer rdi-key"
    body = client.post.call_args.kwargs["json"]
    assert body["model"] == "deepseek-v41-flash"
    assert body["max_tokens"] == 65536
    assert body["response_format"] == {"type": "json_object"}
    transport = get_judge_transport_log_fields()
    assert transport["profile"] == "rdi"
    assert transport["input_tokens"] == 120
    assert transport["output_tokens"] == 40
    assert judge_token_usage_from_transport() == (120, 40)
    assert judge_raw_response_with_usage(result)["usage"] == {
        "input_tokens": 120,
        "output_tokens": 40,
    }


@pytest.mark.asyncio
async def test_judge_finding_rdi_empty_content_raises_parse_error():
    payload = {
        "choices": [
            {
                "finish_reason": "stop",
                "message": {"content": "", "reasoning_content": "thoughts"},
            }
        ],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
    }
    response = MagicMock()
    response.status_code = 200
    response.raise_for_status = MagicMock()
    response.json.return_value = payload
    client = AsyncMock(spec=httpx.AsyncClient)
    client.post = AsyncMock(return_value=response)

    from app.integrations import moonshot_review
    from app.integrations.judge_llm_errors import JudgeParseError
    from app.integrations.judge_transport import get_judge_transport_log_fields

    with (
        patch("app.integrations.moonshot_review.settings") as mock_settings,
        pytest.raises(JudgeParseError) as exc_info,
    ):
        mock_settings.revy_rdi_max_tokens = 65536
        await moonshot_review.judge_finding(
            client,
            user_prompt="judge this",
            model_id="deepseek-v41-flash",
            api_url="https://llm.rdi.services/v1/chat/completions",
            api_key="rdi-key",
            timeout_seconds=30.0,
        )

    assert exc_info.value.code == "judge_empty_text"
    transport = get_judge_transport_log_fields()
    assert transport["parse_error"] == "judge_empty_text"
    assert transport["input_tokens"] == 10
