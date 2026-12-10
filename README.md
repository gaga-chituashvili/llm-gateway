# LLM Gateway

A small LLM gateway: a FastAPI service with an OpenAI-compatible chat endpoint that sends requests to real models through KodikRouter, falls back to another model when one fails, and tracks tokens and cost per API key. A React console manages keys, has a playground and shows usage.

```
 openai SDK / curl ─┐                     ┌──────────────── FastAPI gateway ────────────────┐
                    ├── /v1/chat/... ───▶ │ auth ─▶ router (catalog order, fallback,        │ ──▶ KodikRouter ──▶ OpenAI
 React console ─────┘    /admin/...       │          circuit breaker, fault injection)      │                 ──▶ Anthropic
   (nginx, same origin)                   │      ─▶ provider (OpenAI-compatible, httpx)     │                 ──▶ Google ...
                                          │      ─▶ usage log (every attempt) ─▶ Postgres   │
                                          └─────────────────────────────────────────────────┘
```

## Quick start

Requirements: Docker with Compose v2.24+.

```bash
cp .env.example .env          # put the KodikRouter key in KODIKROUTER_API_KEY
docker compose up --build     # or: make up
```

- Console: http://localhost:3000, sign in with `ADMIN_TOKEN` from `.env` (`gwadm-change-me` by default)
- Gateway: http://localhost:8000, API docs at http://localhost:8000/docs
- On start the backend runs the migrations and the seed script, which creates the admin token and a demo API key (`DEMO_API_KEY` from `.env`). If those two are left empty, random values are generated and printed in the backend log.

Tests (they never call the real API, the HTTP layer is mocked):

```bash
make test         # runs pytest inside the backend image
make test-local   # same, in a local virtualenv
```

Check that the model ids in `catalog.yaml` exist on KodikRouter:

```bash
make check-models
```

### Without docker

```bash
cd backend
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
cp ../.env.example .env        # SQLite by default, fill in the KodikRouter key
alembic upgrade head && python -m scripts.seed
uvicorn app.asgi:app --reload --port 8000

cd ../frontend && npm install && npm run dev    # http://localhost:5173, proxies to :8000
```

No KodikRouter key at hand? `uvicorn scripts.fake_upstream:app --port 9000` starts a local OpenAI-compatible fake that streams slowly (good for trying the Stop button). Point the gateway at it with `KODIKROUTER_BASE_URL=http://localhost:9000/v1`.

## Usage examples

curl:

```bash
curl http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer gw-demo-change-me" \
  -H "Content-Type: application/json" \
  -d '{"model": "fast-chat", "messages": [{"role": "user", "content": "Hi!"}]}' -i
```

Streaming:

```bash
curl -N http://localhost:8000/v1/chat/completions \
  -H "Authorization: Bearer gw-demo-change-me" \
  -H "Content-Type: application/json" \
  -d '{"model": "smart-chat", "stream": true, "stream_options": {"include_usage": true},
       "messages": [{"role": "user", "content": "Count to five"}]}'
```

openai Python SDK, only `base_url` and `api_key` change:

```python
from openai import OpenAI

client = OpenAI(base_url="http://localhost:8000/v1", api_key="gw-demo-change-me")

reply = client.chat.completions.create(
    model="smart-chat",
    messages=[{"role": "user", "content": "Write a haiku about gateways"}],
)
print(reply.choices[0].message.content, reply.usage)

for chunk in client.chat.completions.create(
    model="fast-chat",
    messages=[{"role": "user", "content": "Count to five"}],
    stream=True,
):
    if chunk.choices:
        print(chunk.choices[0].delta.content or "", end="", flush=True)
```

Every response carries `X-Gateway-Deployment` (the deployment that served it), plus `X-Gateway-Request-Id`, `X-Gateway-Provider`, `X-Gateway-Upstream-Model`, `X-Gateway-Attempts`, and `X-Gateway-Cost` for non-streamed requests.

### Showing fallback on real traffic

```bash
# make the first smart-chat deployment fail with 503 (or {"timeout": true}, optional "remaining": 3)
curl -X PUT http://localhost:8000/admin/faults/smart-claude-sonnet \
  -H "Authorization: Bearer gwadm-change-me" -H "Content-Type: application/json" \
  -d '{"status_code": 503}'

# this request is now served by smart-gpt-4o, see the X-Gateway-Deployment header
curl -i http://localhost:8000/v1/chat/completions -H "Authorization: Bearer gw-demo-change-me" \
  -H "Content-Type: application/json" -d '{"model": "smart-chat", "messages": [{"role": "user", "content": "hi"}]}'

curl -X DELETE http://localhost:8000/admin/faults/smart-claude-sonnet -H "Authorization: Bearer gwadm-change-me"
```

The same can be done from the console's **Deployments** page. A fault can also be set in `catalog.yaml` (`fault: {status_code: 503}`) so it is active from startup.

## API

| Endpoint | Auth | |
|---|---|---|
| `POST /v1/chat/completions` | API key | OpenAI subset: `model`, `messages`, `temperature`, `max_tokens`, `stream`, `stream_options`. `tools`, `tool_choice`, `top_p`, `stop` and a few more are passed through |
| `GET /v1/models` | API key | aliases from the catalog |
| `POST /admin/keys`, `GET /admin/keys`, `DELETE /admin/keys/{id}` | admin | create (plain key returned once), list, revoke |
| `GET /admin/usage` | admin | totals + time series; `start`, `end`, `key_id`, `model`, `group_by=day\|model\|key`; also error rate per provider |
| `GET /admin/requests`, `GET /admin/requests/{request_id}` | admin | request log with filters; one request with all its attempts |
| `GET /admin/deployments` | admin | catalog with circuit breaker state and active faults |
| `PUT/DELETE /admin/faults/{deployment}` | admin | fault injection |
| `POST /admin/deployments/{name}/reset` | admin | close a deployment's circuit breaker |
| `POST /admin/catalog/sync-prices` | admin | load prices from KodikRouter's public catalog |

Errors always use the OpenAI format `{"error": {"message", "type", "param", "code"}}` with the matching HTTP status. Invalid bodies are 400, like OpenAI, not FastAPI's default 422.

## How it works

**Catalog.** `backend/catalog.yaml` maps each public alias (`smart-chat`, `fast-chat`) to an ordered list of deployments: name, provider, upstream model id and price per 1M input/output tokens. Prices are quoted strings in the file and become `Decimal` right away.

**Providers.** `app/providers` has a small `Provider` interface (`chat`, `open_stream`) and one implementation, `OpenAICompatibleProvider`, on a shared `httpx.AsyncClient`. KodikRouter is one instance of it. Another OpenAI-compatible provider is one more entry in `build_providers()` in `app/main.py` plus its name in the catalog; the router doesn't change.

**Routing and fallback** (`app/router.py`). Deployments of the alias are tried in catalog order. Timeouts, 429, 502, 503 and 504 move on to the next deployment; 400, 401, 402, 403 and 404 are returned right away. Fallback is done in the gateway only; KodikRouter's `models`/`route` parameters are not used. Other statuses (for example 500) are not retried either, because the task names exactly which ones to retry.

For streaming the gateway reads the **first SSE event** from the upstream before it sends anything to the client. Up to that point it can still switch deployments without the client noticing: an error status, a timeout, an empty stream or an `{"error": ...}` event as the first event all lead to the next deployment. The response headers, including `X-Gateway-Deployment`, are sent only once a deployment has been chosen.

**Usage.** Every attempt is one row in `request_logs`: key, alias, deployment, provider, upstream model, input/output tokens from the upstream `usage` object, cost, latency, status, status code, error. Attempts of one client request share a `request_id`; only the last has `is_final = true`. Requests and error counts in reports use final rows, while tokens and cost add up all rows. For streams the gateway always sends `stream_options.include_usage = true` upstream. The final usage chunk is forwarded to the client only if the client asked for it, as in OpenAI's API.

**Cost** is `(input_tokens × input_price + output_tokens × output_price) / 1M`, computed with `Decimal`, rounded half-up to 10 decimal places and stored as `NUMERIC(20, 10)`. No floats on the way.

**Keys** look like `gw-<32 random bytes>`. Only their SHA-256 is stored, plus a short prefix to recognise them in the list. A slow hash (bcrypt/argon2) is meant for low-entropy passwords; for 256-bit random tokens SHA-256 is enough, and it allows an indexed lookup on every request. Admin tokens are the same kind of record with `is_admin = true` (prefix `gwadm-`), created by the seed script.

## Optional extras I did

- **Cancellation.** The playground has a Stop button. When a client disconnects mid-stream, the gateway closes the upstream request and logs the attempt as `cancelled` (status 499) with the partial usage. The cleanup runs in a shielded cancel scope, so it still happens while the request task is being cancelled.
- **Mid-stream failure.** Once streaming has started, a transparent fallback is no longer possible. If KodikRouter then sends `data: {"error": ...}`, the client receives an OpenAI-style error event followed by `data: [DONE]`, so SDKs stop cleanly. The attempt is logged as `error` and counts as a failure for the circuit breaker. The tokens generated so far are billed: the upstream's usage numbers if it sent them, otherwise an estimate marked `usage_estimated`. The provider did the work, so that is the honest cost.
- **Circuit breaker.** After `BREAKER_FAILURE_THRESHOLD` retryable failures in a row (default 3), a deployment is skipped for `BREAKER_COOLDOWN_SECONDS` (default 30). Then one request is let through as a probe (half-open); success closes the breaker, failure opens it again. Health is shown on the Deployments page.
- **Token estimation.** When the upstream reports no usage (cancelled streams, mid-stream errors), tokens are estimated at about 4 characters per token, and the record is flagged and marked with `*` in the console.
- **Price sync.** `POST /admin/catalog/sync-prices` reads `GET /v1/catalog/models` (all pages) and updates deployment prices from `input_price_per_1m` / `output_price_per_1m`.
- **Tool calling pass-through.** `tools`, `tool_choice` and `tool_calls` in messages are forwarded.
- **Deployments page** in the console, with fault injection buttons, breaker state and reset.
- **Request ids in logs.** One access-log line per request with its request id and deployment.

## Trade-offs and decisions

- **Postgres in docker, SQLite for local runs and tests.** The same Alembic migration works on both (`render_as_batch`). `TEST_DATABASE_URL=postgresql+psycopg://...` runs the whole test suite on Postgres; I ran it on both.
- **One row per attempt** instead of one per request with a JSON list of attempts. Aggregating by provider and showing fallbacks is then a plain `GROUP BY`.
- **Fault injection and breaker state live in memory.** Simple and fast, but per process; see limitations.
- **The admin token is a DB record created by the seed script**, not an environment variable compared on every request. It can be rotated like any key, and the value from `.env` is just the seed.
- **Plain ASGI middleware for access logs**, not `BaseHTTPMiddleware`, which gets in the way of streaming responses and client disconnects.
- **Console behind nginx on the same origin** as the API (`/v1`, `/admin` are proxied with buffering off), so no CORS setup is needed in docker.
- **No UI library**, a small CSS file, `recharts` for the chart (lazy-loaded with the pages that need it), `react-router` for pages.

## Libraries

Backend: FastAPI, httpx (async upstream calls), SQLAlchemy 2 async with psycopg 3 / aiosqlite, Alembic, pydantic-settings, PyYAML. Tests: pytest, pytest-asyncio, respx (mocking the upstream HTTP layer) and the official `openai` SDK for the acceptance test.
Frontend: React 18 + TypeScript, Vite, react-router, recharts.

## Tests

78 tests in `backend/tests`:

- `test_pricing.py`: cost math (exactness, rounding, large numbers), catalog validation, cost stored for a real request
- `test_auth.py`: missing/invalid/revoked keys, admin vs client keys, key lifecycle, hashed storage, OpenAI error format
- `test_fallback.py`: each retryable status and timeouts fall back; non-retryable ones don't; all deployments failing; fault injection; circuit breaker open/half-open; fallback for streams before output
- `test_streaming.py`: usage recorded for streamed requests, usage chunk forwarded only when asked, estimated usage, mid-stream errors, client disconnect, tool pass-through
- `test_openai_sdk.py`: the official SDK (plain responses, streaming with usage, errors, models) against the app
- `test_usage_api.py`: totals, series by day/model/key, date ranges, provider error rates, request log filters, price sync
- `test_migrations.py`: upgrade, downgrade and upgrade again

## Known limitations

- Faults and breaker state are in process memory: they reset on restart and aren't shared between replicas. With more than one instance this would move to Redis.
- In half-open state, concurrent requests can all pass as probes; there is no single-probe lock.
- Fallback for streams decides on the first SSE event. If an upstream sends a role-only first chunk and fails right after, that failure is treated as mid-stream (reported to the client, no fallback).
- The token estimate is a rough characters/4 rule, not a real tokenizer.
- Usage reports group by UTC day.
- The model ids in `catalog.yaml` are my best guess at KodikRouter's naming. `make check-models` shows which ones exist; adjust the file if one is missing.
- No rate limits or spending caps per key yet.

## Next steps

- Per-key rate limits and budgets (Redis, atomic counters), enforced under concurrency
- Shared state (faults, breaker) in Redis for multiple replicas
- Routing strategies per alias: cheapest, lowest observed latency, weighted
- Response caching for identical non-streamed requests at `temperature: 0`
- Prometheus metrics and a CI workflow
- Real tokenizer (tiktoken) for estimates

## How I used AI tools

I built this together with an AI assistant (Claude). Most of the code and the tests were written with it, step by step: first the design (where fallback has to stop for streams, what to bill for cancelled or broken streams, one log row per attempt), then module by module with tests after each part. I reviewed the code and tested it against a local fake upstream, Postgres and the real KodikRouter API. Testing caught several things that I then fixed: cleanup on client disconnect needed a shielded cancel scope, an SSE line iterator wasn't being closed, and Postgres returned zero costs as `0E-10`. The trade-offs above are decisions I agree with and can explain.
