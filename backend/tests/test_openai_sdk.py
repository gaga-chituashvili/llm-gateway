"""Acceptance test from the task: the official openai SDK works against the
gateway when only base_url and api_key change."""

import httpx
import openai
import pytest


@pytest.fixture
async def sdk(app, api_key):
    http_client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app))
    client = openai.AsyncOpenAI(
        base_url="http://gateway/v1", api_key=api_key, http_client=http_client, max_retries=0
    )
    yield client
    await http_client.aclose()


async def test_sdk_chat_completion(sdk):
    completion = await sdk.chat.completions.create(
        model="chat", messages=[{"role": "user", "content": "Say hello"}], temperature=0, max_tokens=20
    )
    assert completion.choices[0].message.content == "Hello!"
    assert completion.usage.prompt_tokens == 10
    assert completion.usage.completion_tokens == 5


async def test_sdk_streaming_with_usage(sdk):
    stream = await sdk.chat.completions.create(
        model="chat",
        messages=[{"role": "user", "content": "Say hello"}],
        stream=True,
        stream_options={"include_usage": True},
    )
    text, usage = "", None
    async for chunk in stream:
        if chunk.choices:
            text += chunk.choices[0].delta.content or ""
        if chunk.usage:
            usage = chunk.usage
    assert text == "Hello!"
    assert usage.prompt_tokens == 12 and usage.completion_tokens == 3


async def test_sdk_with_raw_response_exposes_gateway_headers(sdk):
    raw = await sdk.chat.completions.with_raw_response.create(
        model="chat", messages=[{"role": "user", "content": "hi"}]
    )
    assert raw.headers["x-gateway-deployment"] == "primary"


async def test_sdk_lists_models(sdk):
    models = await sdk.models.list()
    assert {m.id for m in models.data} == {"chat", "solo"}


async def test_sdk_raises_proper_errors(sdk, app):
    with pytest.raises(openai.NotFoundError) as exc:
        await sdk.chat.completions.create(model="missing", messages=[{"role": "user", "content": "hi"}])
    assert exc.value.code == "model_not_found"

    bad = openai.AsyncOpenAI(
        base_url="http://gateway/v1",
        api_key="gw-wrong",
        http_client=httpx.AsyncClient(transport=httpx.ASGITransport(app=app)),
        max_retries=0,
    )
    with pytest.raises(openai.AuthenticationError):
        await bad.chat.completions.create(model="chat", messages=[{"role": "user", "content": "hi"}])
