from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# fields we pass to the upstream as they are, besides the ones validated below
PASSTHROUGH_FIELDS = (
    "top_p",
    "stop",
    "presence_penalty",
    "frequency_penalty",
    "seed",
    "user",
    "response_format",
    "tools",
    "tool_choice",
    "parallel_tool_calls",
    "max_completion_tokens",
)


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="allow")

    role: Literal["system", "user", "assistant", "tool", "developer"]
    # str, list of content parts, or null for assistant messages with tool_calls
    content: str | list[Any] | None = None


class StreamOptions(BaseModel):
    include_usage: bool = False


class ChatCompletionRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    model: str = Field(min_length=1)
    messages: list[ChatMessage] = Field(min_length=1)
    temperature: float | None = Field(default=None, ge=0, le=2)
    max_tokens: int | None = Field(default=None, ge=1)
    stream: bool = False
    stream_options: StreamOptions | None = None

    def upstream_payload(self, upstream_model: str) -> dict:
        payload: dict[str, Any] = {
            "model": upstream_model,
            "messages": [m.model_dump(exclude_none=False) for m in self.messages],
            "stream": self.stream,
        }
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_tokens is not None:
            payload["max_tokens"] = self.max_tokens
        if self.stream:
            # always ask for usage, we need it for billing even if the client didn't
            payload["stream_options"] = {"include_usage": True}

        extra = self.model_extra or {}
        for name in PASSTHROUGH_FIELDS:
            if name in extra:
                payload[name] = extra[name]
        return payload

    @property
    def client_wants_usage(self) -> bool:
        return bool(self.stream_options and self.stream_options.include_usage)


# ---- admin API ----


class CreateKeyRequest(BaseModel):
    name: str = Field(min_length=1, max_length=100)


class KeyOut(BaseModel):
    id: str
    name: str
    prefix: str
    created_at: datetime
    last_used_at: datetime | None
    revoked_at: datetime | None


class CreatedKeyOut(KeyOut):
    key: str


class FaultIn(BaseModel):
    status_code: int | None = Field(default=None, ge=400, le=599)
    timeout: bool = False
    remaining: int | None = Field(default=None, ge=1)
    delay_ms: int = Field(default=0, ge=0, le=120_000)
