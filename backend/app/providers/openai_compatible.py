"""Any provider that speaks the OpenAI chat completions API (KodikRouter, OpenRouter, ...)."""

import json
from collections.abc import AsyncIterator

import httpx

from app.providers.base import UpstreamError


def _error_message(response: httpx.Response, body: bytes) -> tuple[str, str | None]:
    try:
        data = json.loads(body)
        err = data.get("error", data)
        if isinstance(err, dict):
            return str(err.get("message") or err), err.get("code")
        return str(err), None
    except (ValueError, AttributeError):
        text = body.decode("utf-8", "replace").strip()
        return text[:500] or f"Upstream returned HTTP {response.status_code}", None


class _SSEStream:
    def __init__(self, response: httpx.Response):
        self._response = response
        self._events: AsyncIterator[str] | None = None

    def events(self) -> AsyncIterator[str]:
        if self._events is None:
            self._events = self._read()
        return self._events

    async def _read(self) -> AsyncIterator[str]:
        lines = self._response.aiter_lines()
        try:
            async for line in lines:
                # blank lines separate events, lines starting with ':' are keep-alive comments
                if not line or line.startswith(":"):
                    continue
                if line.startswith("data:"):
                    yield line[5:].strip()
        finally:
            await lines.aclose()

    async def aclose(self) -> None:
        if self._events is not None:
            await self._events.aclose()
        await self._response.aclose()


class OpenAICompatibleProvider:
    def __init__(self, name: str, base_url: str, api_key: str, client: httpx.AsyncClient):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.client = client

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    @property
    def _url(self) -> str:
        return f"{self.base_url}/chat/completions"

    async def chat(self, payload: dict) -> dict:
        try:
            response = await self.client.post(self._url, json=payload, headers=self._headers())
        except httpx.TimeoutException as e:
            raise UpstreamError(504, f"Upstream timed out ({type(e).__name__})", timeout=True) from e
        except httpx.TransportError as e:
            raise UpstreamError(502, f"Could not reach upstream: {e}") from e

        if response.status_code >= 400:
            message, code = _error_message(response, response.content)
            raise UpstreamError(response.status_code, message, code=code)

        try:
            return response.json()
        except ValueError as e:
            raise UpstreamError(502, "Upstream returned invalid JSON") from e

    async def open_stream(self, payload: dict) -> _SSEStream:
        request = self.client.build_request("POST", self._url, json=payload, headers=self._headers())
        try:
            response = await self.client.send(request, stream=True)
        except httpx.TimeoutException as e:
            raise UpstreamError(504, f"Upstream timed out ({type(e).__name__})", timeout=True) from e
        except httpx.TransportError as e:
            raise UpstreamError(502, f"Could not reach upstream: {e}") from e

        if response.status_code >= 400:
            try:
                body = await response.aread()
            finally:
                await response.aclose()
            message, code = _error_message(response, body)
            raise UpstreamError(response.status_code, message, code=code)

        return _SSEStream(response)
