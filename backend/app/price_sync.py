"""Load deployment prices from KodikRouter's public catalog instead of typing them by hand."""

import logging
from decimal import Decimal, InvalidOperation

import httpx

from app.catalog import Catalog
from app.pricing import to_decimal

log = logging.getLogger("gateway.prices")
PAGE_SIZE = 200


async def fetch_catalog_prices(
    client: httpx.AsyncClient, base_url: str
) -> dict[str, tuple[Decimal, Decimal]]:
    prices: dict[str, tuple[Decimal, Decimal]] = {}
    offset = 0
    while True:
        response = await client.get(
            f"{base_url.rstrip('/')}/catalog/models", params={"limit": PAGE_SIZE, "offset": offset}
        )
        response.raise_for_status()
        data = response.json()
        items = data.get("items") or []
        for item in items:
            try:
                inp, out = item.get("input_price_per_1m"), item.get("output_price_per_1m")
                if inp is None or out is None:
                    continue
                prices[item["id"]] = (to_decimal(inp), to_decimal(out))
            except (KeyError, InvalidOperation, TypeError):
                continue
        offset += len(items)
        if not items or offset >= int(data.get("total") or 0):
            break
    return prices


def apply_prices(catalog: Catalog, prices: dict[str, tuple[Decimal, Decimal]]) -> dict:
    updated, missing = [], []
    for dep in catalog.all_deployments():
        found = prices.get(dep.upstream_model)
        if found is None:
            missing.append(dep.name)
            continue
        if (dep.input_price_per_1m, dep.output_price_per_1m) != found:
            updated.append(
                {
                    "deployment": dep.name,
                    "old": [format(dep.input_price_per_1m, "f"), format(dep.output_price_per_1m, "f")],
                    "new": [format(found[0], "f"), format(found[1], "f")],
                }
            )
            dep.input_price_per_1m, dep.output_price_per_1m = found
    return {"updated": updated, "not_in_catalog": missing}
