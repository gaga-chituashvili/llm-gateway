import json
import os
from pathlib import Path

import httpx
import pytest
import respx

from app.auth import display_prefix, generate_key, hash_key
from app.config import Settings
from app.db import Base
from app.main import create_app
from app.models import ApiKey

UPSTREAM = "https://upstream.test/v1"
CHAT_URL = f"{UPSTREAM}/chat/completions"

CATALOG = """
models:
  chat:
    deployments:
      - name: primary
        provider: kodikrouter
        model: vendor-a/model-one
        input_price_per_1m: "1.00"
        output_price_per_1m: "2.00"
      - name: secondary
        provider: kodikrouter
        model: vendor-b/model-two
        input_price_per_1m: "3.00"
        output_price_per_1m: "6.00"
      - name: tertiary
        provider: kodikrouter
        model: vendor-c/model-three
        input_price_per_1m: "0.50"
        output_price_per_1m: "1.50"
  solo:
    deployments:
      - name: solo-only
        provider: kodikrouter
        model: vendor-a/model-solo
        input_price_per_1m: "10"
        output_price_per_1m: "20"
"""


# ------------------------------------------------------------ fake upstream


def completion(
    model: str, content: str = "Hello!", prompt_tokens: int = 10, completion_tokens: int = 5
) -> dict:
    return {
        "id": "chatcmpl-test",
        "object": "chat.completion",
        "created": 1700000000,
        "model": model,
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


def sse_body(
    model: str, pieces=("Hel", "lo", "!"), prompt_tokens=12, completion_tokens=3, usage=True, extra_events=()
):
    def chunk(delta, finish=None):
        return {
            "id": "chatcmpl-test",
            "object": "chat.completion.chunk",
            "created": 1700000000,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }

    events = [chunk({"role": "assistant", "content": ""})]
    events += [chunk({"content": p}) for p in pieces]
    events.append(chunk({}, "stop"))
    events += list(extra_events)
    if usage:
        events.append(
            {
                "id": "chatcmpl-test",
                "object": "chat.completion.chunk",
                "created": 1700000000,
                "model": model,
                "choices": [],
                "usage": {
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "total_tokens": prompt_tokens + completion_tokens,
                },
            }
        )
    lines = [": keep-alive\n\n"] + [f"data: {json.dumps(e)}\n\n" for e in events] + ["data: [DONE]\n\n"]
    return "".join(lines)


def sse_response(body: str, status: int = 200) -> httpx.Response:
    return httpx.Response(status, text=body, headers={"content-type": "text/event-stream"})


def upstream_error(status: int, message: str = "upstream failed") -> httpx.Response:
    return httpx.Response(status, json={"error": {"message": message, "code": status}})


class FakeUpstream:
    """Answers per upstream model. Each model gets a list of responses (or exceptions)
    used in order; the last one repeats."""

    def __init__(self):
        self.plans: dict[str, list] = {}
        self.calls: list[dict] = []

    def plan(self, model: str, *responses):
        self.plans[model] = list(responses)

    def calls_for(self, model: str) -> list[dict]:
        return [c for c in self.calls if c["model"] == model]

    def __call__(self, request: httpx.Request):
        payload = json.loads(request.content)
        self.calls.append(payload)
        model = payload["model"]
        plan = self.plans.get(model)
        if not plan:
            if payload.get("stream"):
                return sse_response(sse_body(model))
            return httpx.Response(200, json=completion(model))
        item = plan.pop(0) if len(plan) > 1 else plan[0]
        if isinstance(item, Exception):
            raise item
        return item


# ---------------------------------------------------------------- fixtures


@pytest.fixture
def fake_upstream():
    return FakeUpstream()


@pytest.fixture
async def app(tmp_path: Path, fake_upstream):
    catalog_path = tmp_path / "catalog.yaml"
    catalog_path.write_text(CATALOG)
    settings = Settings(
        _env_file=None,
        # sqlite by default; TEST_DATABASE_URL runs the same tests on Postgres
        database_url=os.environ.get("TEST_DATABASE_URL") or f"sqlite+aiosqlite:///{tmp_path / 'test.db'}",
        kodikrouter_api_key="upstream-secret",
        kodikrouter_base_url=UPSTREAM,
        catalog_path=str(catalog_path),
        breaker_failure_threshold=3,
        breaker_cooldown_seconds=30,
        log_level="WARNING",
    )
    mock = respx.MockRouter(assert_all_called=False)
    mock.post(CHAT_URL).mock(side_effect=fake_upstream)
    http_client = httpx.AsyncClient(transport=httpx.MockTransport(mock.async_handler))

    application = create_app(settings, http_client=http_client)
    application.state.respx = mock
    async with application.router.lifespan_context(application):
        async with application.state.engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.run_sync(Base.metadata.create_all)
        yield application
    await http_client.aclose()


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as c:
        yield c


async def _make_key(app, name: str, admin: bool) -> str:
    plain = generate_key(admin=admin)
    async with app.state.sessionmaker() as session:
        session.add(
            ApiKey(name=name, key_hash=hash_key(plain), key_prefix=display_prefix(plain), is_admin=admin)
        )
        await session.commit()
    return plain


@pytest.fixture
async def api_key(app) -> str:
    return await _make_key(app, "test key", admin=False)


@pytest.fixture
async def admin_token(app) -> str:
    return await _make_key(app, "admin", admin=True)


@pytest.fixture
def auth(api_key):
    return {"Authorization": f"Bearer {api_key}"}


@pytest.fixture
def admin(admin_token):
    return {"Authorization": f"Bearer {admin_token}"}


async def logs(app):
    from sqlalchemy import select

    from app.models import RequestLog

    async with app.state.sessionmaker() as session:
        rows = (
            await session.execute(select(RequestLog).order_by(RequestLog.created_at, RequestLog.attempt))
        ).scalars()
        return list(rows)


def chat_body(model="chat", stream=False, **extra):
    body = {"model": model, "messages": [{"role": "user", "content": "Say hello"}], "stream": stream}
    body.update(extra)
    return body


def parse_sse(text: str) -> list:
    events = []
    for line in text.splitlines():
        if line.startswith("data: "):
            data = line[6:]
            events.append(data if data == "[DONE]" else json.loads(data))
    return events
