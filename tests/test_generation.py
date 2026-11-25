"""Tests for `GenerationCaller` (extracted from `mib-ai`'s chat-completions client).

Every test drives a fake transport rather than the network: they assert what
leaves the caller, how a response is read and how a failure is classified.
"""
from __future__ import annotations

import base64
import json

import anyio
import httpx
import pytest

from mib_shared import RetryPolicy
from mib_shared.generation import (
    Completion,
    GenerationCaller,
    PermanentGenerationError,
    TransientGenerationError,
    Usage,
)

BASE = "https://qwen.example/compatible-mode/v1"


def reply(content: str = "a summary", **extra) -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}], **extra})


def build(handler, **kwargs) -> GenerationCaller:
    kwargs.setdefault("retry", RetryPolicy(attempts=2, backoff_seconds=0.001))
    return GenerationCaller(
        base_url=BASE,
        api_key="test-key",
        model="test-model",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def complete(caller: GenerationCaller, **kwargs) -> Completion:
    async def run():
        async with caller:
            return await caller.complete(system="s", user="u", **kwargs)

    return anyio.run(run)


def test_a_call_presents_the_model_both_messages_and_the_key():
    seen: list[httpx.Request] = []

    def handler(request):
        seen.append(request)
        return reply()

    result = complete(build(handler))

    assert result.text == "a summary"
    body = json.loads(seen[0].content)
    assert body["model"] == "test-model"
    assert body["messages"] == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    assert seen[0].headers["authorization"] == "Bearer test-key"
    assert seen[0].url.path.endswith("/chat/completions")


def test_the_usage_comes_back_with_the_text():
    result = complete(
        build(lambda r: reply(usage={"prompt_tokens": 120, "completion_tokens": 30}))
    )
    assert result.usage == Usage(input_tokens=120, output_tokens=30)


def test_reasoning_tokens_are_counted_inside_the_output():
    usage = {
        "prompt_tokens": 100,
        "completion_tokens": 900,
        "completion_tokens_details": {"reasoning_tokens": 700},
    }
    assert complete(build(lambda r: reply(usage=usage))).usage == Usage(100, 900, 700)


def test_temperature_and_max_tokens_are_sent_only_when_set():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return reply()

    complete(build(handler))
    complete(build(handler, temperature=0.0, max_tokens=512))

    assert "temperature" not in seen[0] and "max_tokens" not in seen[0]
    assert (seen[1]["temperature"], seen[1]["max_tokens"]) == (0.0, 512)


def test_a_pool_size_is_accepted():
    assert complete(build(lambda r: reply(), connections=300)).text == "a summary"


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, PermanentGenerationError),
        (400, PermanentGenerationError),
        (503, TransientGenerationError),
    ],
)
def test_an_error_from_a_status_carries_it(status, error):
    with pytest.raises(error) as caught:
        complete(build(lambda r: httpx.Response(status)))
    assert caught.value.status_code == status


def test_an_error_without_a_response_has_no_status():
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(TransientGenerationError) as caught:
        complete(build(handler))
    assert caught.value.status_code is None


@pytest.mark.parametrize(
    "extra",
    [
        {},
        {"usage": None},
        {"usage": {"prompt_tokens": 5}},
        {"usage": {"prompt_tokens": "5", "completion_tokens": 1}},
    ],
)
def test_a_response_without_usable_counts_has_no_usage_rather_than_zero(extra):
    assert complete(build(lambda r: reply(**extra))).usage is None


def test_one_call_can_name_its_own_model_and_ask_for_json():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return reply("{}")

    caller = build(handler)

    async def run():
        async with caller:
            await caller.complete(system="s", user="u", model="other-model", json_output=True)
            await caller.complete(system="s", user="u")

    anyio.run(run)

    assert seen[0]["model"] == "other-model"
    assert seen[0]["response_format"] == {"type": "json_object"}
    assert seen[1]["model"] == "test-model"
    assert "response_format" not in seen[1]


def test_a_schema_is_sent_strict_and_wins_over_plain_json():
    seen: list[dict] = []
    schema = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}

    def handler(request):
        seen.append(json.loads(request.content))
        return reply("{}")

    caller = build(handler)

    async def run():
        async with caller:
            await caller.complete(system="s", user="u", json_output=True, json_schema=schema)

    anyio.run(run)

    assert seen[0]["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "reply", "strict": True, "schema": schema},
    }


def test_thinking_is_off_unless_the_caller_or_the_call_turns_it_on():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return reply("{}")

    plain = build(handler)
    thinking = build(handler, thinking=True)

    async def run():
        async with plain, thinking:
            await plain.complete(system="s", user="u")
            await plain.complete(system="s", user="u", thinking=True)
            await thinking.complete(system="s", user="u")
            await thinking.complete(system="s", user="u", thinking=False)

    anyio.run(run)

    assert seen[0]["enable_thinking"] is False
    assert "enable_thinking" not in seen[1]
    assert "enable_thinking" not in seen[2]
    assert seen[3]["enable_thinking"] is False


def test_a_timeout_can_be_set_for_the_caller_and_overridden_for_one_call():
    seen: list[float | None] = []

    def handler(request):
        seen.append(request.extensions["timeout"]["read"])
        return reply()

    caller = build(handler, timeout=7.0)

    async def run():
        async with caller:
            await caller.complete(system="s", user="u")
            await caller.complete(system="s", user="u", timeout=90.0)

    anyio.run(run)

    assert seen == [7.0, 90.0]


def test_a_5xx_after_the_retry_budget_is_a_transient_error():
    with pytest.raises(TransientGenerationError):
        complete(build(lambda r: httpx.Response(503)))


def test_a_429_after_the_retry_budget_is_a_transient_error():
    with pytest.raises(TransientGenerationError):
        complete(build(lambda r: httpx.Response(429)))


def test_a_400_is_a_permanent_error():
    with pytest.raises(PermanentGenerationError):
        complete(build(lambda r: httpx.Response(400, text="bad request")))


def test_a_transport_failure_is_a_transient_error():
    def handler(request):
        raise httpx.ConnectError("down")

    with pytest.raises(TransientGenerationError):
        complete(build(handler))


def test_a_retried_call_succeeds_when_the_second_try_does():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(503) if len(calls) == 1 else reply()

    assert complete(build(handler)).text == "a summary"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, text="not json"),
        httpx.Response(200, json=[]),
        httpx.Response(200, json={"choices": []}),
        httpx.Response(200, json={"choices": ["x"]}),
        httpx.Response(200, json={"choices": [{"message": {"content": "   "}}]}),
        httpx.Response(200, json={"choices": [{"message": {"content": None}}]}),
    ],
)
def test_a_response_that_cannot_be_read_is_a_permanent_error(response):
    with pytest.raises(PermanentGenerationError):
        complete(build(lambda r: response))


def test_construction_requires_base_url_key_and_model():
    with pytest.raises(ValueError):
        GenerationCaller(base_url="", api_key="k", model="m")
    with pytest.raises(ValueError):
        GenerationCaller(base_url="https://x", api_key="", model="m")
    with pytest.raises(ValueError):
        GenerationCaller(base_url="https://x", api_key="k", model="")


PNG = b"\x89PNG\r\n\x1a\nnot really an image"


def read_image(caller: GenerationCaller, **kwargs) -> Completion:
    async def run():
        async with caller:
            return await caller.read_image(PNG, "Read all the text in the image.", **kwargs)

    return anyio.run(run)


def test_an_image_is_sent_as_one_user_message_with_a_data_url_then_the_prompt():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return reply("teks halaman")

    result = read_image(build(handler), min_pixels=3136, max_pixels=9408000)

    assert result.text == "teks halaman"
    encoded = base64.b64encode(PNG).decode("ascii")
    assert seen[0]["messages"] == [
        {
            "role": "user",
            "content": [
                {
                    "type": "image_url",
                    "image_url": {"url": f"data:image/png;base64,{encoded}"},
                    "min_pixels": 3136,
                    "max_pixels": 9408000,
                },
                {"type": "text", "text": "Read all the text in the image."},
            ],
        }
    ]
    assert "enable_thinking" not in seen[0]


def test_max_tokens_and_presence_penalty_apply_to_one_image_call_only():
    seen: list[dict] = []

    def handler(request):
        seen.append(json.loads(request.content))
        return reply()

    caller = build(handler)

    async def run():
        async with caller:
            await caller.read_image(PNG, "p", max_tokens=4096, presence_penalty=1.0)
            await caller.read_image(PNG, "p")

    anyio.run(run)

    assert (seen[0]["max_tokens"], seen[0]["presence_penalty"]) == (4096, 1.0)
    assert "max_tokens" not in seen[1] and "presence_penalty" not in seen[1]


@pytest.mark.parametrize(
    ("reason", "truncated"), [("length", True), ("stop", False), (None, False)]
)
def test_an_answer_cut_off_at_max_tokens_is_flagged_truncated(reason, truncated):
    body = {"choices": [{"message": {"content": "abc"}, "finish_reason": reason}]}
    response = lambda r: httpx.Response(200, json=body)  # noqa: E731
    assert complete(build(response)).truncated is truncated
    assert read_image(build(response)).truncated is truncated


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (503, TransientGenerationError),
        (429, TransientGenerationError),
        (400, PermanentGenerationError),
    ],
)
def test_an_image_call_failure_is_classified_as_for_complete(status, error):
    with pytest.raises(error) as caught:
        read_image(build(lambda r: httpx.Response(status)))
    assert caught.value.status_code == status


def test_an_image_call_timeout_is_transient_and_names_neither_image_nor_prompt(caplog):
    def handler(request):
        raise httpx.ReadTimeout("slow")

    encoded = base64.b64encode(PNG).decode("ascii")
    with caplog.at_level("DEBUG"), pytest.raises(TransientGenerationError) as caught:
        read_image(build(handler))
    assert encoded not in str(caught.value) and "Read all the text" not in str(caught.value)
    assert encoded not in caplog.text and "Read all the text" not in caplog.text
