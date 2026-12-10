import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal

from sqlalchemy import Integer, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models import ApiKey, RequestLog

log = logging.getLogger("gateway.usage")


@dataclass
class Attempt:
    request_id: str
    attempt: int
    api_key_id: str | None
    model_alias: str
    deployment: str | None
    provider: str | None
    upstream_model: str | None
    stream: bool
    status: str
    status_code: int
    latency_ms: int
    input_tokens: int = 0
    output_tokens: int = 0
    cost: Decimal = field(default_factory=lambda: Decimal("0"))
    usage_estimated: bool = False
    error: str | None = None
    is_final: bool = False

    def to_model(self) -> RequestLog:
        return RequestLog(**self.__dict__)


async def save_attempts(sessionmaker: async_sessionmaker[AsyncSession], attempts: list[Attempt]) -> None:
    if not attempts:
        return
    try:
        async with sessionmaker() as session:
            session.add_all([a.to_model() for a in attempts])
            await session.commit()
    except Exception:
        # losing a log row must not break the response the client already got
        log.exception("failed to save usage for request %s", attempts[0].request_id)


# ---------------- reporting ----------------


def _range(start: date | None, end: date | None) -> tuple[datetime, datetime]:
    today = datetime.now(UTC).date()
    end = end or today
    start = start or (end - timedelta(days=6))
    return (
        datetime.combine(start, time.min, tzinfo=UTC),
        datetime.combine(end + timedelta(days=1), time.min, tzinfo=UTC),
    )


def build_filters(start, end, key_id, model):
    since, until = _range(start, end)
    conditions = [RequestLog.created_at >= since, RequestLog.created_at < until]
    if key_id:
        conditions.append(RequestLog.api_key_id == key_id)
    if model:
        conditions.append(RequestLog.model_alias == model)
    return conditions


def _aggregates():
    """Requests and errors count final rows only (one per client request), while
    tokens and cost add up every attempt, failed attempts can be billed too."""
    final = cast(RequestLog.is_final, Integer)
    # a request the client cancelled is not an error
    failed_final = case(((RequestLog.is_final.is_(True)) & (RequestLog.status == "error"), 1), else_=0)
    return (
        func.coalesce(func.sum(final), 0).label("requests"),
        func.coalesce(func.sum(failed_final), 0).label("errors"),
        func.count(RequestLog.id).label("attempts"),
        func.coalesce(func.sum(RequestLog.input_tokens), 0).label("input_tokens"),
        func.coalesce(func.sum(RequestLog.output_tokens), 0).label("output_tokens"),
        func.coalesce(func.sum(RequestLog.cost), 0).label("cost"),
    )


def _row_to_dict(row) -> dict:
    return {
        "requests": int(row.requests or 0),
        "errors": int(row.errors or 0),
        "attempts": int(row.attempts or 0),
        "input_tokens": int(row.input_tokens or 0),
        "output_tokens": int(row.output_tokens or 0),
        "cost": format(Decimal(str(row.cost or 0)).quantize(Decimal("0.000001")), "f"),
    }


async def usage_report(
    session: AsyncSession,
    *,
    start: date | None,
    end: date | None,
    key_id: str | None,
    model: str | None,
    group_by: str,
) -> dict:
    conditions = build_filters(start, end, key_id, model)

    totals = (await session.execute(select(*_aggregates()).where(*conditions))).one()

    if group_by == "day":
        bucket = func.date(RequestLog.created_at)
    elif group_by == "model":
        bucket = RequestLog.model_alias
    else:
        bucket = RequestLog.api_key_id

    rows = (
        await session.execute(
            select(bucket.label("bucket"), *_aggregates())
            .where(*conditions)
            .group_by(bucket)
            .order_by(bucket)
        )
    ).all()

    series = [{"bucket": str(r.bucket) if r.bucket is not None else None, **_row_to_dict(r)} for r in rows]

    if group_by == "day":
        series = _fill_days(series, *_range(start, end))
    elif group_by == "key":
        names = dict((await session.execute(select(ApiKey.id, ApiKey.name))).all())
        for item in series:
            item["label"] = names.get(item["bucket"], "deleted key")

    since, until = _range(start, end)
    return {
        "range": {"start": since.date().isoformat(), "end": (until - timedelta(days=1)).date().isoformat()},
        "group_by": group_by,
        "totals": _row_to_dict(totals),
        "series": series,
    }


def _fill_days(series: list[dict], since: datetime, until: datetime) -> list[dict]:
    """Days without traffic still show up in the chart as zeros."""
    by_day = {item["bucket"]: item for item in series}
    out = []
    day = since.date()
    empty = {
        "requests": 0,
        "errors": 0,
        "attempts": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cost": "0.000000",
    }
    while day < until.date():
        key = day.isoformat()
        out.append(by_day.get(key, {"bucket": key, **empty}))
        day += timedelta(days=1)
    return out


async def provider_error_rates(
    session: AsyncSession, *, start: date | None, end: date | None, key_id: str | None, model: str | None
) -> list[dict]:
    """Error rate per upstream provider (the 'anthropic' in 'anthropic/claude-sonnet-4'),
    counted over attempts, so a deployment that failed and was fallen back from counts."""
    conditions = build_filters(start, end, key_id, model) + [RequestLog.upstream_model.is_not(None)]
    failed = case((RequestLog.status == "error", 1), else_=0)
    rows = (
        await session.execute(
            select(
                RequestLog.provider,
                RequestLog.upstream_model,
                func.count(RequestLog.id),
                func.sum(failed),
            )
            .where(*conditions)
            .group_by(RequestLog.provider, RequestLog.upstream_model)
        )
    ).all()

    grouped: dict[str, list[int]] = {}
    for provider, upstream_model, attempts, errors in rows:
        vendor = upstream_model.split("/", 1)[0] if "/" in upstream_model else provider
        acc = grouped.setdefault(vendor, [0, 0])
        acc[0] += attempts
        acc[1] += int(errors or 0)

    return sorted(
        (
            {
                "provider": vendor,
                "attempts": attempts,
                "errors": errors,
                "error_rate": round(errors / attempts, 4) if attempts else 0.0,
            }
            for vendor, (attempts, errors) in grouped.items()
        ),
        key=lambda item: item["provider"],
    )
