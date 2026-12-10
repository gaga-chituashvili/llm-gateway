import httpx
import pytest

from tests.conftest import chat_body, completion, logs, parse_sse, sse_body, sse_response, upstream_error

PRIMARY, SECONDARY, TERTIARY = "vendor-a/model-one", "vendor-b/model-two", "vendor-c/model-three"


@pytest.mark.parametrize(
    "failure",
    [
        upstream_error(429, "rate limited"),
        upstream_error(502, "bad gateway"),
        upstream_error(503, "overloaded"),
        upstream_error(504, "gateway timeout"),
        httpx.ReadTimeout("read timed out"),
        httpx.ConnectTimeout("connect timed out"),
    ],
    ids=["429", "502", "503", "504", "read-timeout", "connect-timeout"],
)
async def test_retryable_error_falls_back_to_next_deployment(client, auth, app, fake_upstream, failure):
    fake_upstream.plan(PRIMARY, failure)

    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)

    assert response.status_code == 200
    assert response.headers["x-gateway-deployment"] == "secondary"
    assert response.headers["x-gateway-attempts"] == "2"
    assert response.json()["model"] == SECONDARY

    first, second = await logs(app)
    assert first.request_id == second.request_id
    assert (first.deployment, first.status, first.is_final) == ("primary", "error", False)
    assert (second.deployment, second.status, second.is_final) == ("secondary", "success", True)
    # the client pays the price of the deployment that actually answered
    assert second.input_tokens == 10 and second.cost > 0


@pytest.mark.parametrize("status", [400, 401, 402, 403, 404])
async def test_non_retryable_error_is_returned_without_fallback(client, auth, app, fake_upstream, status):
    fake_upstream.plan(PRIMARY, upstream_error(status, "nope"))

    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)

    assert response.status_code == status
    assert response.json()["error"]["message"] == "nope"
    assert len(fake_upstream.calls) == 1
    [row] = await logs(app)
    assert row.status == "error" and row.status_code == status and row.is_final


async def test_500_is_not_retried(client, auth, fake_upstream):
    # not in the retryable list, the task only names timeout/429/502/503/504
    fake_upstream.plan(PRIMARY, upstream_error(500))
    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    assert response.status_code == 500
    assert len(fake_upstream.calls) == 1


async def test_all_deployments_failing(client, auth, app, fake_upstream):
    for model in (PRIMARY, SECONDARY, TERTIARY):
        fake_upstream.plan(model, upstream_error(503))

    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "all_deployments_failed"
    assert "3 deployments" in error["message"]
    rows = await logs(app)
    assert [r.deployment for r in rows] == ["primary", "secondary", "tertiary"]
    assert [r.is_final for r in rows] == [False, False, True]


async def test_stops_at_first_non_retryable_error(client, auth, fake_upstream):
    fake_upstream.plan(PRIMARY, upstream_error(503))
    fake_upstream.plan(SECONDARY, upstream_error(400, "bad request"))

    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)

    assert response.status_code == 400
    assert fake_upstream.calls_for(TERTIARY) == []


async def test_unknown_model_is_404(client, auth, fake_upstream):
    response = await client.post("/v1/chat/completions", json=chat_body(model="gpt-99"), headers=auth)
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "model_not_found"
    assert fake_upstream.calls == []


async def test_gateway_does_not_use_router_side_fallback(client, auth, fake_upstream):
    await client.post("/v1/chat/completions", json=chat_body(temperature=0.2, max_tokens=50), headers=auth)
    sent = fake_upstream.calls[0]
    assert sent["model"] == PRIMARY
    assert not {"models", "route"} & set(sent)
    assert sent["temperature"] == 0.2 and sent["max_tokens"] == 50


async def test_upstream_key_is_sent_not_the_clients(app, client, auth, api_key):
    await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    request = app.state.respx.calls.last.request
    assert request.headers["authorization"] == "Bearer upstream-secret"


# ------------------------------------------------------------- fault injection


async def test_injected_fault_triggers_fallback(client, auth, admin, app, fake_upstream):
    set_fault = await client.put("/admin/faults/primary", json={"status_code": 503}, headers=admin)
    assert set_fault.status_code == 200

    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)

    assert response.headers["x-gateway-deployment"] == "secondary"
    # the fault fires inside the gateway, the real upstream is never called
    assert fake_upstream.calls_for(PRIMARY) == []
    first, _ = await logs(app)
    assert first.status_code == 503 and "Injected fault" in first.error


async def test_injected_timeout_and_limited_count(client, auth, admin, fake_upstream):
    await client.put("/admin/faults/primary", json={"timeout": True, "remaining": 1}, headers=admin)

    first = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    second = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)

    assert first.headers["x-gateway-deployment"] == "secondary"
    assert second.headers["x-gateway-deployment"] == "primary"


async def test_clearing_a_fault(client, auth, admin):
    await client.put("/admin/faults/primary", json={"status_code": 502}, headers=admin)
    assert (await client.delete("/admin/faults/primary", headers=admin)).status_code == 204
    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    assert response.headers["x-gateway-deployment"] == "primary"


async def test_fault_needs_status_or_timeout(client, admin):
    response = await client.put("/admin/faults/primary", json={}, headers=admin)
    assert response.status_code == 400
    response = await client.put("/admin/faults/missing", json={"status_code": 503}, headers=admin)
    assert response.status_code == 404


# ------------------------------------------------------------- circuit breaker


async def test_circuit_breaker_skips_a_failing_deployment(client, auth, admin, app, fake_upstream):
    fake_upstream.plan(PRIMARY, upstream_error(503))

    for _ in range(3):  # threshold in the test settings
        await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    assert len(fake_upstream.calls_for(PRIMARY)) == 3

    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    assert response.headers["x-gateway-deployment"] == "secondary"
    assert response.headers["x-gateway-attempts"] == "1"
    assert len(fake_upstream.calls_for(PRIMARY)) == 3  # skipped this time

    deployments = (await client.get("/admin/deployments", headers=admin)).json()["data"]
    primary = next(d for d in deployments if d["name"] == "primary")
    assert primary["breaker"] == "open" and primary["consecutive_failures"] == 3


async def test_circuit_breaker_half_opens_after_cooldown(client, auth, app, fake_upstream):
    now = [1000.0]
    app.state.health.clock = lambda: now[0]
    fake_upstream.plan(
        PRIMARY,
        upstream_error(503),
        upstream_error(503),
        upstream_error(503),
        httpx.Response(200, json=completion(PRIMARY)),
    )

    for _ in range(3):
        await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    assert app.state.health.breaker_status("primary") == "open"

    now[0] += 31
    assert app.state.health.breaker_status("primary") == "half_open"
    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    assert response.headers["x-gateway-deployment"] == "primary"
    assert app.state.health.breaker_status("primary") == "closed"


async def test_non_retryable_errors_do_not_open_the_breaker(client, auth, app, fake_upstream):
    fake_upstream.plan(PRIMARY, upstream_error(400))
    for _ in range(5):
        await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    assert app.state.health.breaker_status("primary") == "closed"


async def test_all_breakers_open_returns_503(client, auth, app):
    app.state.health.record_failure("solo-only")
    app.state.health.record_failure("solo-only")
    app.state.health.record_failure("solo-only")
    response = await client.post("/v1/chat/completions", json=chat_body(model="solo"), headers=auth)
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "no_healthy_deployment"


# ------------------------------------------------------------------ streaming


async def test_stream_falls_back_before_any_output(client, auth, app, fake_upstream):
    fake_upstream.plan(PRIMARY, upstream_error(429))

    response = await client.post("/v1/chat/completions", json=chat_body(stream=True), headers=auth)

    assert response.status_code == 200
    assert response.headers["x-gateway-deployment"] == "secondary"
    events = parse_sse(response.text)
    assert events[-1] == "[DONE]"
    text = "".join(e["choices"][0]["delta"].get("content", "") for e in events[:-1] if e["choices"])
    assert text == "Hello!"

    first, second = await logs(app)
    assert (first.status, second.status) == ("error", "success")
    assert second.stream is True


async def test_stream_error_event_before_content_falls_back(client, auth, fake_upstream):
    error_first = "data: " + '{"error": {"message": "provider overloaded", "code": 503}}' + "\n\n"
    fake_upstream.plan(PRIMARY, sse_response(error_first))

    response = await client.post("/v1/chat/completions", json=chat_body(stream=True), headers=auth)

    assert response.headers["x-gateway-deployment"] == "secondary"


async def test_stream_all_failing_returns_json_error(client, auth, fake_upstream):
    for model in (PRIMARY, SECONDARY, TERTIARY):
        fake_upstream.plan(model, httpx.ReadTimeout("slow"))
    response = await client.post("/v1/chat/completions", json=chat_body(stream=True), headers=auth)
    assert response.status_code == 504
    assert response.headers["content-type"].startswith("application/json")
    assert response.json()["error"]["code"] == "all_deployments_failed"


async def test_empty_stream_counts_as_failure(client, auth, fake_upstream):
    fake_upstream.plan(PRIMARY, sse_response(""))
    fake_upstream.plan(SECONDARY, sse_response(sse_body(SECONDARY)))
    response = await client.post("/v1/chat/completions", json=chat_body(stream=True), headers=auth)
    assert response.headers["x-gateway-deployment"] == "secondary"
