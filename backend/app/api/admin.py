from datetime import date
from typing import Literal

import httpx
from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import display_prefix, generate_key, hash_key, require_admin
from app.db import get_session
from app.errors import GatewayError
from app.health import Fault
from app.models import ApiKey, RequestLog, utcnow
from app.price_sync import apply_prices, fetch_catalog_prices
from app.schemas import CreatedKeyOut, CreateKeyRequest, FaultIn, KeyOut
from app.usage import build_filters, provider_error_rates, usage_report

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def _key_out(key: ApiKey) -> dict:
    return KeyOut(
        id=key.id,
        name=key.name,
        prefix=key.key_prefix,
        created_at=key.created_at,
        last_used_at=key.last_used_at,
        revoked_at=key.revoked_at,
    ).model_dump(mode="json")


# ---------------------------------------------------------------- API keys


@router.post("/keys", status_code=201)
async def create_key(body: CreateKeyRequest, session: AsyncSession = Depends(get_session)):
    plain = generate_key()
    key = ApiKey(name=body.name.strip(), key_hash=hash_key(plain), key_prefix=display_prefix(plain))
    session.add(key)
    await session.commit()
    # the only time the plain key leaves the server
    return CreatedKeyOut(**_key_out(key), key=plain).model_dump(mode="json")


@router.get("/keys")
async def list_keys(include_revoked: bool = True, session: AsyncSession = Depends(get_session)):
    query = select(ApiKey).where(ApiKey.is_admin.is_(False)).order_by(ApiKey.created_at.desc())
    if not include_revoked:
        query = query.where(ApiKey.revoked_at.is_(None))
    keys = (await session.execute(query)).scalars().all()
    return {"data": [_key_out(k) for k in keys]}


@router.delete("/keys/{key_id}")
async def revoke_key(key_id: str, session: AsyncSession = Depends(get_session)):
    key = await session.get(ApiKey, key_id)
    if key is None or key.is_admin:
        raise GatewayError(404, "API key not found.", code="key_not_found")
    if key.revoked_at is None:
        key.revoked_at = utcnow()
        await session.commit()
    return _key_out(key)


# ------------------------------------------------------------------- usage


@router.get("/usage")
async def get_usage(
    start: date | None = None,
    end: date | None = None,
    key_id: str | None = None,
    model: str | None = None,
    group_by: Literal["day", "model", "key"] = "day",
    session: AsyncSession = Depends(get_session),
):
    if start and end and start > end:
        raise GatewayError(400, "start must be before end.", code="invalid_range", param="start")
    report = await usage_report(session, start=start, end=end, key_id=key_id, model=model, group_by=group_by)
    report["providers"] = await provider_error_rates(
        session, start=start, end=end, key_id=key_id, model=model
    )
    return report


def _log_out(row: RequestLog) -> dict:
    return {
        "id": row.id,
        "request_id": row.request_id,
        "attempt": row.attempt,
        "is_final": row.is_final,
        "api_key_id": row.api_key_id,
        "model": row.model_alias,
        "deployment": row.deployment,
        "provider": row.provider,
        "upstream_model": row.upstream_model,
        "stream": row.stream,
        "input_tokens": row.input_tokens,
        "output_tokens": row.output_tokens,
        "usage_estimated": row.usage_estimated,
        "cost": format(row.cost, "f"),
        "latency_ms": row.latency_ms,
        "status": row.status,
        "status_code": row.status_code,
        "error": row.error,
        "created_at": row.created_at.isoformat(),
    }


@router.get("/requests")
async def list_requests(
    start: date | None = None,
    end: date | None = None,
    key_id: str | None = None,
    model: str | None = None,
    status: Literal["success", "error", "cancelled"] | None = None,
    include_attempts: bool = Query(
        False, description="also return the failed attempts that were fallen back from"
    ),
    limit: int = Query(50, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
):
    query = select(RequestLog).where(*build_filters(start, end, key_id, model))
    if not include_attempts:
        query = query.where(RequestLog.is_final.is_(True))
    if status:
        query = query.where(RequestLog.status == status)
    rows = (await session.execute(query.order_by(RequestLog.created_at.desc()).limit(limit))).scalars().all()

    names = dict((await session.execute(select(ApiKey.id, ApiKey.name))).all())
    data = []
    for row in rows:
        item = _log_out(row)
        item["api_key_name"] = names.get(row.api_key_id)
        data.append(item)
    return {"data": data}


@router.get("/requests/{request_id}")
async def get_request(request_id: str, session: AsyncSession = Depends(get_session)):
    rows = (
        (
            await session.execute(
                select(RequestLog).where(RequestLog.request_id == request_id).order_by(RequestLog.attempt)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        raise GatewayError(404, "Request not found.", code="request_not_found")
    return {"request_id": request_id, "attempts": [_log_out(r) for r in rows]}


# ----------------------------------------------------- deployments & faults


@router.get("/deployments")
async def list_deployments(request: Request):
    catalog, health = request.app.state.catalog, request.app.state.health
    return {
        "data": [
            {**dep.to_dict(), "position": i + 1, **health.snapshot(dep.name)}
            for deps in catalog.aliases.values()
            for i, dep in enumerate(deps)
        ]
    }


def _deployment_or_404(request: Request, name: str):
    dep = request.app.state.catalog.find_deployment(name)
    if dep is None:
        raise GatewayError(404, f"Deployment '{name}' not found.", code="deployment_not_found")
    return dep


@router.put("/faults/{deployment}")
async def set_fault(deployment: str, body: FaultIn, request: Request):
    _deployment_or_404(request, deployment)
    if not body.timeout and body.status_code is None:
        raise GatewayError(400, "Set either status_code or timeout=true.", code="invalid_fault")
    fault = Fault(
        status_code=body.status_code, timeout=body.timeout, remaining=body.remaining, delay_ms=body.delay_ms
    )
    request.app.state.health.set_fault(deployment, fault)
    return {"deployment": deployment, "fault": fault.to_dict()}


@router.delete("/faults/{deployment}", status_code=204)
async def clear_fault(deployment: str, request: Request):
    _deployment_or_404(request, deployment)
    request.app.state.health.clear_fault(deployment)
    return Response(status_code=204)


@router.post("/deployments/{deployment}/reset", status_code=204)
async def reset_breaker(deployment: str, request: Request):
    _deployment_or_404(request, deployment)
    request.app.state.health.reset(deployment)
    return Response(status_code=204)


@router.post("/catalog/sync-prices")
async def sync_prices(request: Request):
    settings = request.app.state.settings
    try:
        prices = await fetch_catalog_prices(request.app.state.http_client, settings.kodikrouter_base_url)
    except (httpx.HTTPError, ValueError) as e:
        raise GatewayError(
            502, f"Could not load the KodikRouter catalog: {e}", code="price_sync_failed"
        ) from e
    return apply_prices(request.app.state.catalog, prices)
