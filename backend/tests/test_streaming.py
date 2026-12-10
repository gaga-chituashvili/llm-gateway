import json
from decimal import Decimal

import pytest

from app.schemas import ChatCompletionRequest
from tests.conftest import chat_body, logs, parse_sse, sse_body, sse_response

PRIMARY = "vendor-a/model-one"


async def test_streamed_request_records_usage(client, auth, app, fake_upstream):
    fake_upstream.plan(PRIMARY, sse_response(sse_body(PRIMARY, prompt_tokens=1200, completion_tokens=300)))

    response = await client.post("/v1/chat/completions", json=chat_body(stream=True), headers=auth)

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert parse_sse(response.text)[-1] == "[DONE]"

    [row] = await logs(app)
    assert row.stream is True and row.status == "success"
    assert (row.input_tokens, row.output_tokens) == (1200, 300)
    assert row.usage_estimated is False
    # 1200 * 1.00 / 1M + 300 * 2.00 / 1M
    assert row.cost == Decimal("0.0018")
    assert row.latency_ms >= 0


async def test_gateway_always_asks_upstream_for_stream_usage(client, auth, fake_upstream):
    await client.post("/v1/chat/completions", json=chat_body(stream=True), headers=auth)
    assert fake_upstream.calls[0]["stream_options"] == {"include_usage": True}


async def test_usage_chunk_is_hidden_when_client_did_not_ask(client, auth):
    response = await client.post("/v1/chat/completions", json=chat_body(stream=True), headers=auth)
    chunks = [e for e in parse_sse(response.text) if e != "[DONE]"]
    assert chunks and all(c["choices"] for c in chunks)
    assert all("usage" not in c for c in chunks)


async def test_usage_chunk_is_forwarded_when_client_asked(client, auth):
    body = chat_body(stream=True, stream_options={"include_usage": True})
    response = await client.post("/v1/chat/completions", json=body, headers=auth)
    chunks = [e for e in parse_sse(response.text) if e != "[DONE]"]
    assert chunks[-1]["choices"] == []
    assert chunks[-1]["usage"]["prompt_tokens"] == 12


async def test_missing_usage_is_estimated_and_marked(client, auth, app, fake_upstream):
    fake_upstream.plan(PRIMARY, sse_response(sse_body(PRIMARY, usage=False)))

    await client.post("/v1/chat/completions", json=chat_body(stream=True), headers=auth)

    [row] = await logs(app)
    assert row.usage_estimated is True
    assert row.input_tokens > 0 and row.output_tokens > 0


async def test_mid_stream_error_is_reported_to_the_client(client, auth, app, fake_upstream):
    error_event = {"error": {"message": "provider crashed", "code": 502}}
    body = sse_body(PRIMARY, pieces=("Partial",), usage=False, extra_events=[error_event])
    fake_upstream.plan(PRIMARY, sse_response(body))

    response = await client.post("/v1/chat/completions", json=chat_body(stream=True), headers=auth)

    # the stream already started on the primary, no fallback anymore
    assert response.status_code == 200
    assert response.headers["x-gateway-deployment"] == "primary"
    events = parse_sse(response.text)
    assert events[-1] == "[DONE]"
    assert events[-2]["error"]["message"] == "provider crashed"
    assert any(e.get("choices") and e["choices"][0]["delta"].get("content") == "Partial" for e in events[:-2])

    [row] = await logs(app)
    assert row.status == "error" and row.status_code == 502
    # what was generated before the failure is billed, estimated because no usage came
    assert row.usage_estimated is True and row.output_tokens > 0
    assert app.state.health.breakers["primary"].consecutive_failures == 1


async def test_client_disconnect_closes_upstream_and_records_partial_usage(app):
    """Calls the router directly: the test transport can't drop a connection half way."""
    request = ChatCompletionRequest(**chat_body(stream=True))
    result = await app.state.router.stream(request, key_id=None)

    received = []
    async for event in result.body:
        received.append(event)
        if len(received) == 2:
            break  # the client hangs up
    await result.body.aclose()

    [row] = await logs(app)
    assert row.status == "cancelled" and row.status_code == 499
    assert row.usage_estimated is True
    assert row.output_tokens >= 1


async def test_tools_are_passed_through(client, auth, fake_upstream):
    tools = [{"type": "function", "function": {"name": "get_weather", "parameters": {"type": "object"}}}]
    await client.post("/v1/chat/completions", json=chat_body(tools=tools, tool_choice="auto"), headers=auth)
    sent = fake_upstream.calls[0]
    assert sent["tools"] == tools and sent["tool_choice"] == "auto"


@pytest.mark.parametrize("value", [-1, 3])
async def test_temperature_is_validated(client, auth, value):
    response = await client.post("/v1/chat/completions", json=chat_body(temperature=value), headers=auth)
    assert response.status_code == 400
    assert json.loads(response.text)["error"]["param"] == "temperature"
