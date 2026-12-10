"""Rough token estimate, only used when the upstream doesn't report usage
(cancelled streams, mid-stream failures). ~4 characters per token is the usual
rule of thumb for English; such records are marked usage_estimated=True."""

import math
from typing import Any

CHARS_PER_TOKEN = 4
# every message has a few tokens of overhead (role, separators)
PER_MESSAGE_OVERHEAD = 4


def estimate_text_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN))


def _content_text(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return " ".join(parts)
    return str(content)


def estimate_prompt_tokens(messages: list[dict]) -> int:
    return sum(PER_MESSAGE_OVERHEAD + estimate_text_tokens(_content_text(m.get("content"))) for m in messages)
