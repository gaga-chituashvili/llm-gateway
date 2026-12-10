"""A tiny OpenAI-compatible server for trying the gateway without a real key.

    uvicorn scripts.fake_upstream:app --port 9000
    KODIKROUTER_BASE_URL=http://localhost:9000/v1 uvicorn app.asgi:app

It answers every model, streams slowly (so the Stop button can be tried), and
fails on demand: a model id containing "fail-503" returns 503, "slow" never answers.
"""

import asyncio
import json
import time

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

app = FastAPI(title="fake upstream")

WORDS = "This is a fake answer from the local test upstream, streamed one word at a time.".split()


def _usage(messages, completion_tokens):
    prompt = sum(len(str(m.get("content", ""))) // 4 + 4 for m in messages)
    return {
        "prompt_tokens": prompt,
        "completion_tokens": completion_tokens,
        "total_tokens": prompt + completion_tokens,
    }


@app.post("/v1/chat/completions")
async def chat(request: Request):
    body = await request.json()
    model = body["model"]

    if "fail-" in model:
        status = int(model.split("fail-")[1][:3])
        return JSONResponse({"error": {"message": f"fake {status}", "code": status}}, status_code=status)
    if "slow" in model:
        await asyncio.sleep(3600)

    if not body.get("stream"):
        text = " ".join(WORDS)
        return {
            "id": "chatcmpl-fake",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
            ],
            "usage": _usage(body["messages"], len(WORDS)),
        }

    async def events():
        base = {
            "id": "chatcmpl-fake",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": model,
        }

        def sse(**fields):
            return f"data: {json.dumps({**base, **fields})}\n\n"

        yield sse(choices=[{"index": 0, "delta": {"role": "assistant", "content": ""}}])
        for i, word in enumerate(WORDS):
            await asyncio.sleep(0.15)
            piece = word if i == 0 else " " + word
            yield sse(choices=[{"index": 0, "delta": {"content": piece}}])
        yield sse(choices=[{"index": 0, "delta": {}, "finish_reason": "stop"}])
        if (body.get("stream_options") or {}).get("include_usage"):
            yield sse(choices=[], usage=_usage(body["messages"], len(WORDS)))
        yield "data: [DONE]\n\n"

    return StreamingResponse(events(), media_type="text/event-stream")


@app.get("/v1/catalog/models")
async def catalog(limit: int = 100, offset: int = 0):
    return {"total": 0, "items": []}
