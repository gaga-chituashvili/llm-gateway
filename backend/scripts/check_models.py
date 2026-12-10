"""Check that every upstream model id in catalog.yaml exists on KodikRouter.

    python -m scripts.check_models
"""

import asyncio
import sys

import httpx

from app.catalog import load_catalog
from app.config import get_settings


async def main() -> int:
    settings = get_settings()
    if not settings.kodikrouter_api_key:
        print("KODIKROUTER_API_KEY is not set")
        return 1

    async with httpx.AsyncClient(timeout=30) as client:
        response = await client.get(
            f"{settings.kodikrouter_base_url.rstrip('/')}/models",
            headers={"Authorization": f"Bearer {settings.kodikrouter_api_key}"},
        )
    if response.status_code != 200:
        print(f"KodikRouter answered HTTP {response.status_code}: {response.text[:300]}")
        return 1

    available = {m["id"] for m in response.json().get("data", [])}
    catalog = load_catalog(settings.catalog_path)
    missing = 0
    for dep in catalog.all_deployments():
        ok = dep.upstream_model in available
        missing += not ok
        print(f"{'ok     ' if ok else 'MISSING'}  {dep.alias:<12} {dep.name:<22} {dep.upstream_model}")
        if not ok:
            close = sorted(m for m in available if dep.upstream_model.split("/")[-1].split("-")[0] in m)[:5]
            if close:
                print(f"         similar: {', '.join(close)}")
    print(f"\n{len(available)} models available on KodikRouter, {missing} catalog entries missing")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
