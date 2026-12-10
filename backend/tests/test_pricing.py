from decimal import Decimal

import httpx
import pytest

from app.catalog import CatalogError, parse_catalog
from app.pricing import calculate_cost, to_decimal
from tests.conftest import chat_body, completion, logs


def completion_response(model, prompt, completion_tokens):
    return httpx.Response(
        200, json=completion(model, prompt_tokens=prompt, completion_tokens=completion_tokens)
    )


def test_cost_for_input_and_output_tokens():
    # 1000 * 3 / 1M + 500 * 15 / 1M = 0.003 + 0.0075
    assert calculate_cost(1000, 500, Decimal("3"), Decimal("15")) == Decimal("0.0105")


def test_cost_is_exact_decimal_not_float():
    # with floats 0.1 + 0.2 style errors show up quickly; Decimal has to stay exact
    cost = calculate_cost(1, 2, Decimal("0.1"), Decimal("0.1"))
    assert cost == Decimal("0.0000003")
    assert isinstance(cost, Decimal)


def test_cost_for_large_numbers_keeps_precision():
    cost = calculate_cost(123_456_789, 987_654_321, Decimal("0.165"), Decimal("0.66"))
    assert cost == Decimal("672.2222220450")


def test_cost_rounds_half_up_to_10_places():
    # 1 token at 0.00005 per 1M = 5e-11 -> rounds up to 1e-10
    assert calculate_cost(1, 0, Decimal("0.00005"), Decimal("0")) == Decimal("0.0000000001")


def test_zero_tokens_cost_nothing():
    assert calculate_cost(0, 0, Decimal("3"), Decimal("15")) == Decimal("0")


def test_negative_tokens_are_rejected():
    with pytest.raises(ValueError):
        calculate_cost(-1, 0, Decimal("1"), Decimal("1"))


@pytest.mark.parametrize("raw", ["0.165", 0.165, Decimal("0.165")])
def test_prices_from_config_are_read_exactly(raw):
    assert to_decimal(raw) == Decimal("0.165")


def test_catalog_rejects_missing_price():
    with pytest.raises(CatalogError):
        parse_catalog(
            {"models": {"x": {"deployments": [{"provider": "p", "model": "m", "input_price_per_1m": "1"}]}}}
        )


def test_catalog_rejects_unknown_provider():
    data = {
        "models": {
            "x": {
                "deployments": [
                    {"provider": "nope", "model": "m", "input_price_per_1m": "1", "output_price_per_1m": "1"}
                ]
            }
        }
    }
    with pytest.raises(CatalogError):
        parse_catalog(data, known_providers={"kodikrouter"})


async def test_request_cost_is_stored_from_upstream_usage(client, auth, app, fake_upstream):
    fake_upstream.plan("vendor-a/model-one", completion_response("vendor-a/model-one", 2000, 1000))

    response = await client.post("/v1/chat/completions", json=chat_body(), headers=auth)

    assert response.status_code == 200
    # primary: 2000 * 1.00 / 1M + 1000 * 2.00 / 1M = 0.002 + 0.002
    assert response.headers["x-gateway-cost"] == "0.0040000000"
    [row] = await logs(app)
    assert row.input_tokens == 2000 and row.output_tokens == 1000
    assert row.cost == Decimal("0.004")
    assert row.usage_estimated is False
