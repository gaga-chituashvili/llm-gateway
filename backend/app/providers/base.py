from collections.abc import AsyncIterator
from typing import Protocol

# statuses worth trying on another deployment
RETRYABLE_STATUSES = {429, 502, 503, 504}
# statuses we must never retry: the same request would fail again (or it's the client's fault)
NON_RETRYABLE_STATUSES = {400, 401, 402, 403, 404}


class UpstreamError(Exception):
    """An upstream call that failed before any output was sent to the client."""

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        timeout: bool = False,
        code: str | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.message = message
        self.timeout = timeout
        self.code = code

    @property
    def retryable(self) -> bool:
        if self.timeout:
            return True
        if self.status_code in NON_RETRYABLE_STATUSES:
            return False
        return self.status_code in RETRYABLE_STATUSES


class UpstreamStream(Protocol):
    def events(self) -> AsyncIterator[str]:
        """Yields the `data:` payload of every SSE event, `[DONE]` included."""
        ...

    async def aclose(self) -> None: ...


class Provider(Protocol):
    name: str

    async def chat(self, payload: dict) -> dict: ...

    async def open_stream(self, payload: dict) -> UpstreamStream: ...
