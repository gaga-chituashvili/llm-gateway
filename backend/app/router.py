"""Routing with fallback.

For an alias the deployments are tried in catalog order. A retryable error
(timeout, 429, 502, 503, 504) moves on to the next deployment, as long as
nothing has been sent to the client yet. 400/401/402/403/404 are returned
right away. Every attempt is logged."""

import json
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from decimal import Decimal

import anyio
import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.catalog import Catalog, Deployment
from app.errors import GatewayError, error_body
from app.health import HealthRegistry
from app.models import new_id
from app.pricing import calculate_cost
from app.providers.base import Provider, UpstreamError
from app.schemas import ChatCompletionRequest
from app.tokens import estimate_prompt_tokens, estimate_text_tokens
from app.usage import Attempt, save_attempts

log = logging.getLogger("gateway.router")


def _ms_since(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


def _usage_tokens(usage: dict | None) -> tuple[int, int] | None:
    if not isinstance(usage, dict):
        return None
    prompt = usage.get("prompt_tokens")
    completion = usage.get("completion_tokens")
    if prompt is None and completion is None:
        return None
    return int(prompt or 0), int(completion or 0)


def _response_text(data: dict) -> str:
    parts = []
    for choice in data.get("choices") or []:
        content = (choice.get("message") or {}).get("content")
        if isinstance(content, str):
            parts.append(content)
    return "".join(parts)


@dataclass
class Result:
    request_id: str
    deployment: Deployment
    attempts: int

    def headers(self) -> dict[str, str]:
        return {
            "X-Gateway-Request-Id": self.request_id,
            "X-Gateway-Deployment": self.deployment.name,
            "X-Gateway-Provider": self.deployment.provider,
            "X-Gateway-Upstream-Model": self.deployment.upstream_model,
            "X-Gateway-Attempts": str(self.attempts),
        }


@dataclass
class CompletionResult(Result):
    body: dict
    cost: Decimal


@dataclass
class StreamResult(Result):
    body: AsyncIterator[str]


class GatewayRouter:
    def __init__(
        self,
        catalog: Catalog,
        providers: dict[str, Provider],
        health: HealthRegistry,
        sessionmaker: async_sessionmaker[AsyncSession],
    ):
        self.catalog = catalog
        self.providers = providers
        self.health = health
        self.sessionmaker = sessionmaker

    # ------------------------------------------------------------------ helpers

    def _candidates(self, alias: str) -> list[Deployment]:
        deployments = self.catalog.get(alias)
        if not deployments:
            raise GatewayError(
                404,
                f"The model '{alias}' does not exist. GET /v1/models lists the available models.",
                code="model_not_found",
                param="model",
            )
        available = [d for d in deployments if self.health.is_available(d.name)]
        if not available:
            raise GatewayError(
                503,
                f"All deployments of '{alias}' are temporarily disabled after repeated failures. "
                "Try again shortly.",
                code="no_healthy_deployment",
            )
        return available

    def _attempt(self, request_id, n, key_id, req, dep, **kwargs) -> Attempt:
        return Attempt(
            request_id=request_id,
            attempt=n,
            api_key_id=key_id,
            model_alias=req.model,
            deployment=dep.name,
            provider=dep.provider,
            upstream_model=dep.upstream_model,
            stream=req.stream,
            **kwargs,
        )

    def _failed_attempt(
        self, request_id, n, key_id, req, dep, err: UpstreamError, latency_ms: int
    ) -> Attempt:
        if err.retryable:
            self.health.record_failure(dep.name)
        return self._attempt(
            request_id,
            n,
            key_id,
            req,
            dep,
            status="error",
            status_code=err.status_code,
            latency_ms=latency_ms,
            error=err.message,
        )

    async def _give_up(self, req: ChatCompletionRequest, attempts: list[Attempt], err: UpstreamError):
        attempts[-1].is_final = True
        await save_attempts(self.sessionmaker, attempts)

        request_id = attempts[-1].request_id
        headers = {"X-Gateway-Request-Id": request_id, "X-Gateway-Attempts": str(len(attempts))}
        if err.retryable and len(attempts) > 1:
            raise GatewayError(
                err.status_code,
                f"All {len(attempts)} deployments of '{req.model}' failed. Last error: {err.message}",
                code="all_deployments_failed",
                headers=headers,
            )
        raise GatewayError(err.status_code, err.message, code=err.code or "upstream_error", headers=headers)

    def _provider(self, dep: Deployment) -> Provider:
        return self.providers[dep.provider]

    # --------------------------------------------------------------- non-stream

    async def complete(self, req: ChatCompletionRequest, key_id: str | None) -> CompletionResult:
        request_id = new_id()
        attempts: list[Attempt] = []
        last_error: UpstreamError | None = None

        for n, dep in enumerate(self._candidates(req.model), start=1):
            payload = req.upstream_payload(dep.upstream_model)
            start = time.perf_counter()
            try:
                await self.health.apply_fault(dep.name)
                data = await self._provider(dep).chat(payload)
            except UpstreamError as err:
                attempts.append(self._failed_attempt(request_id, n, key_id, req, dep, err, _ms_since(start)))
                last_error = err
                if err.retryable:
                    log.warning("deployment %s failed (%s), trying the next one", dep.name, err.message)
                    continue
                break

            latency = _ms_since(start)
            self.health.record_success(dep.name)

            tokens = _usage_tokens(data.get("usage"))
            estimated = tokens is None
            if estimated:
                tokens = (
                    estimate_prompt_tokens(payload["messages"]),
                    estimate_text_tokens(_response_text(data)),
                )
            cost = calculate_cost(*tokens, dep.input_price_per_1m, dep.output_price_per_1m)

            attempts.append(
                self._attempt(
                    request_id,
                    n,
                    key_id,
                    req,
                    dep,
                    status="success",
                    status_code=200,
                    latency_ms=latency,
                    input_tokens=tokens[0],
                    output_tokens=tokens[1],
                    cost=cost,
                    usage_estimated=estimated,
                    is_final=True,
                )
            )
            await save_attempts(self.sessionmaker, attempts)
            return CompletionResult(request_id=request_id, deployment=dep, attempts=n, body=data, cost=cost)

        assert last_error is not None
        await self._give_up(req, attempts, last_error)

    # ------------------------------------------------------------------- stream

    async def stream(self, req: ChatCompletionRequest, key_id: str | None) -> StreamResult:
        request_id = new_id()
        attempts: list[Attempt] = []
        last_error: UpstreamError | None = None

        for n, dep in enumerate(self._candidates(req.model), start=1):
            payload = req.upstream_payload(dep.upstream_model)
            start = time.perf_counter()
            upstream = None
            try:
                await self.health.apply_fault(dep.name)
                upstream = await self._provider(dep).open_stream(payload)
                events = upstream.events()
                # Read the first event before answering the client. Until then we
                # can still switch to another deployment without anyone noticing.
                first = await _first_event(events)
            except UpstreamError as err:
                if upstream is not None:
                    await upstream.aclose()
                attempts.append(self._failed_attempt(request_id, n, key_id, req, dep, err, _ms_since(start)))
                last_error = err
                if err.retryable:
                    log.warning(
                        "deployment %s failed before streaming (%s), trying the next one",
                        dep.name,
                        err.message,
                    )
                    continue
                break

            body = self._relay(
                req, dep, payload, upstream, events, first, start, request_id, n, key_id, attempts
            )
            return StreamResult(request_id=request_id, deployment=dep, attempts=n, body=body)

        assert last_error is not None
        await self._give_up(req, attempts, last_error)

    async def _relay(
        self,
        req: ChatCompletionRequest,
        dep: Deployment,
        payload: dict,
        upstream,
        events: AsyncIterator[str],
        first: str,
        start: float,
        request_id: str,
        n: int,
        key_id: str | None,
        previous: list[Attempt],
    ) -> AsyncIterator[str]:
        status, status_code, error = "success", 200, None
        usage_tokens: tuple[int, int] | None = None
        output_parts: list[str] = []

        async def all_events():
            yield first
            while True:
                try:
                    event = await _next_event(events)
                except StopAsyncIteration:
                    return
                yield event

        try:
            async for data in all_events():
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except ValueError:
                    log.warning("skipping a malformed chunk from %s", dep.name)
                    continue

                if "error" in chunk:
                    # The stream is already open, a transparent fallback is no longer
                    # possible. Tell the client and stop. See README "mid-stream failure".
                    err = _stream_error(chunk)
                    status, status_code, error = "error", err.status_code, err.message
                    yield _sse(error_body(err.message, err.status_code, err.code or "upstream_stream_error"))
                    break

                tokens = _usage_tokens(chunk.get("usage"))
                if tokens is not None:
                    usage_tokens = tokens
                for choice in chunk.get("choices") or []:
                    piece = (choice.get("delta") or {}).get("content")
                    if isinstance(piece, str):
                        output_parts.append(piece)

                if not req.client_wants_usage:
                    # we asked the upstream for usage, the client didn't
                    if not chunk.get("choices"):
                        continue
                    chunk.pop("usage", None)
                yield _sse(chunk)

            yield "data: [DONE]\n\n"

        except UpstreamError as err:
            status, status_code, error = "error", err.status_code, err.message
            yield _sse(error_body(err.message, err.status_code, "upstream_stream_error"))
            yield "data: [DONE]\n\n"
        except (anyio.get_cancelled_exc_class(), GeneratorExit):
            # the client went away (Stop button, closed tab, killed script)
            status, status_code, error = "cancelled", 499, "Client closed the connection"
            raise
        finally:
            # shielded: when the client disconnects this generator is being cancelled,
            # but we still want to close the upstream and write down what it cost
            with anyio.CancelScope(shield=True):
                await upstream.aclose()

                estimated = usage_tokens is None
                if estimated:
                    usage_tokens = (
                        estimate_prompt_tokens(payload["messages"]),
                        estimate_text_tokens("".join(output_parts)),
                    )
                cost = calculate_cost(*usage_tokens, dep.input_price_per_1m, dep.output_price_per_1m)

                if status == "success":
                    self.health.record_success(dep.name)
                elif status == "error":
                    self.health.record_failure(dep.name)

                final = self._attempt(
                    request_id,
                    n,
                    key_id,
                    req,
                    dep,
                    status=status,
                    status_code=status_code,
                    latency_ms=_ms_since(start),
                    input_tokens=usage_tokens[0],
                    output_tokens=usage_tokens[1],
                    cost=cost,
                    usage_estimated=estimated,
                    error=error,
                    is_final=True,
                )
                await save_attempts(self.sessionmaker, [*previous, final])


async def _first_event(events: AsyncIterator[str]) -> str:
    try:
        first = await _next_event(events)
    except StopAsyncIteration:
        raise UpstreamError(502, "Upstream closed the stream without sending anything") from None

    if first != "[DONE]":
        try:
            chunk = json.loads(first)
        except ValueError:
            chunk = None
        if isinstance(chunk, dict) and "error" in chunk:
            raise _stream_error(chunk)
    return first


async def _next_event(events: AsyncIterator[str]) -> str:
    try:
        return await events.__anext__()
    except httpx.TimeoutException as e:
        raise UpstreamError(504, "Upstream stopped responding (read timeout)", timeout=True) from e
    except httpx.TransportError as e:
        raise UpstreamError(502, f"Upstream connection failed: {e}") from e


def _stream_error(chunk: dict) -> UpstreamError:
    err = chunk.get("error")
    if not isinstance(err, dict):
        return UpstreamError(502, str(err))
    code = err.get("code")
    status = code if isinstance(code, int) and 400 <= code <= 599 else err.get("status")
    if not (isinstance(status, int) and 400 <= status <= 599):
        status = 502
    return UpstreamError(
        status, str(err.get("message") or "Upstream stream error"), code=str(code) if code else None
    )


def _sse(obj: dict) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"
