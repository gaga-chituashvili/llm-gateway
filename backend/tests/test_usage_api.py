from datetime import UTC, datetime, timedelta
from decimal import Decimal

import httpx

from tests.conftest import chat_body, completion, upstream_error

PRIMARY, SECONDARY = "vendor-a/model-one", "vendor-b/model-two"


async def _traffic(client, auth, fake_upstream):
    # 1) plain success on primary
    await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    # 2) primary fails, secondary answers
    fake_upstream.plan(PRIMARY, upstream_error(503), httpx.Response(200, json=completion(PRIMARY)))
    await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    # 3) a request that fails for good
    fake_upstream.plan("vendor-a/model-solo", upstream_error(400))
    await client.post("/v1/chat/completions", json=chat_body(model="solo"), headers=auth)


async def test_usage_totals_and_daily_series(client, auth, admin, fake_upstream):
    await _traffic(client, auth, fake_upstream)

    report = (await client.get("/admin/usage", headers=admin)).json()

    totals = report["totals"]
    assert totals["requests"] == 3  # client requests, not attempts
    assert totals["attempts"] == 4
    assert totals["errors"] == 1
    assert totals["input_tokens"] == 20 and totals["output_tokens"] == 10
    # primary 10*1 + 5*2, secondary 10*3 + 5*6, per 1M
    assert Decimal(totals["cost"]) == Decimal("0.000080")

    assert len(report["series"]) == 7  # last 7 days, empty days filled in
    today = datetime.now(UTC).date().isoformat()
    assert report["series"][-1]["bucket"] == today
    assert report["series"][-1]["requests"] == 3


async def test_usage_grouped_by_model_and_filtered(client, auth, admin, fake_upstream):
    await _traffic(client, auth, fake_upstream)

    by_model = (await client.get("/admin/usage", params={"group_by": "model"}, headers=admin)).json()
    buckets = {s["bucket"]: s["requests"] for s in by_model["series"]}
    assert buckets == {"chat": 2, "solo": 1}

    only_solo = (await client.get("/admin/usage", params={"model": "solo"}, headers=admin)).json()
    assert only_solo["totals"]["requests"] == 1


async def test_usage_grouped_by_key(client, auth, admin, fake_upstream):
    await _traffic(client, auth, fake_upstream)
    report = (await client.get("/admin/usage", params={"group_by": "key"}, headers=admin)).json()
    [item] = report["series"]
    assert item["label"] == "test key" and item["requests"] == 3


async def test_usage_date_range(client, auth, admin, fake_upstream):
    await _traffic(client, auth, fake_upstream)
    past = (datetime.now(UTC) - timedelta(days=30)).date()
    params = {"start": past.isoformat(), "end": (past + timedelta(days=2)).isoformat()}
    report = (await client.get("/admin/usage", params=params, headers=admin)).json()
    assert report["totals"]["requests"] == 0
    assert len(report["series"]) == 3

    bad = await client.get("/admin/usage", params={"start": "2026-02-10", "end": "2026-02-01"}, headers=admin)
    assert bad.status_code == 400


async def test_provider_error_rate(client, auth, admin, fake_upstream):
    await _traffic(client, auth, fake_upstream)
    providers = {
        p["provider"]: p for p in (await client.get("/admin/usage", headers=admin)).json()["providers"]
    }
    # vendor-a: success, 503, 400 on solo -> 2 errors out of 3 attempts
    assert providers["vendor-a"]["attempts"] == 3 and providers["vendor-a"]["errors"] == 2
    assert providers["vendor-b"]["error_rate"] == 0


async def test_recent_requests_with_filters(client, auth, admin, fake_upstream):
    await _traffic(client, auth, fake_upstream)

    recent = (await client.get("/admin/requests", headers=admin)).json()["data"]
    assert len(recent) == 3
    assert recent[0]["api_key_name"] == "test key"

    errors = (await client.get("/admin/requests", params={"status": "error"}, headers=admin)).json()["data"]
    assert [r["model"] for r in errors] == ["solo"]

    with_attempts = (
        await client.get("/admin/requests", params={"include_attempts": True}, headers=admin)
    ).json()
    assert len(with_attempts["data"]) == 4


async def test_single_request_shows_all_attempts(client, auth, admin, fake_upstream):
    fake_upstream.plan(PRIMARY, upstream_error(503))
    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)
    request_id = response.headers["x-gateway-request-id"]

    detail = (await client.get(f"/admin/requests/{request_id}", headers=admin)).json()
    assert [a["deployment"] for a in detail["attempts"]] == ["primary", "secondary"]


async def test_failed_request_also_returns_request_id(client, auth, admin, fake_upstream):
    fake_upstream.plan("vendor-a/model-solo", upstream_error(503))
    response = await client.post("/v1/chat/completions", json=chat_body(model="solo"), headers=auth)
    assert response.status_code == 503
    assert response.headers["x-gateway-request-id"]


async def test_price_sync_updates_catalog(app, client, admin):
    catalog = {
        "total": 2,
        "items": [
            {"id": PRIMARY, "input_price_per_1m": 1.25, "output_price_per_1m": "2.5"},
            {"id": "other/model", "input_price_per_1m": 9, "output_price_per_1m": 9},
        ],
    }
    app.state.respx.get("https://api.kodikrouter.ru/v1/catalog/models").mock(
        return_value=httpx.Response(200, json=catalog)
    )
    app.state.settings.kodikrouter_base_url = "https://api.kodikrouter.ru/v1"

    result = (await client.post("/admin/catalog/sync-prices", headers=admin)).json()

    assert result["updated"] == [{"deployment": "primary", "old": ["1.00", "2.00"], "new": ["1.25", "2.5"]}]
    assert "secondary" in result["not_in_catalog"]
    primary = app.state.catalog.find_deployment("primary")
    assert primary.input_price_per_1m == Decimal("1.25")
