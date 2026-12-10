import logging
import time
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import admin, openai
from app.catalog import load_catalog
from app.config import Settings, get_settings
from app.db import make_engine, make_sessionmaker
from app.errors import install_error_handlers
from app.health import Fault, HealthRegistry
from app.providers import OpenAICompatibleProvider
from app.router import GatewayRouter

log = logging.getLogger("gateway")


class AccessLogMiddleware:
    """Plain ASGI middleware (not BaseHTTPMiddleware) so it doesn't get in the way
    of streaming responses and client disconnects."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        start = time.perf_counter()
        info = {"status": 0, "request_id": "-", "deployment": "-"}

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                info["status"] = message["status"]
                for name, value in message.get("headers", []):
                    if name == b"x-gateway-request-id":
                        info["request_id"] = value.decode()
                    elif name == b"x-gateway-deployment":
                        info["deployment"] = value.decode()
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            log.info(
                "%s %s -> %s in %dms request_id=%s deployment=%s",
                scope["method"],
                scope["path"],
                info["status"],
                (time.perf_counter() - start) * 1000,
                info["request_id"],
                info["deployment"],
            )


def build_providers(settings: Settings, client: httpx.AsyncClient) -> dict:
    # adding another OpenAI-compatible provider = one more entry here + its name in catalog.yaml
    return {
        "kodikrouter": OpenAICompatibleProvider(
            name="kodikrouter",
            base_url=settings.kodikrouter_base_url,
            api_key=settings.kodikrouter_api_key,
            client=client,
        ),
    }


def create_app(settings: Settings | None = None, http_client: httpx.AsyncClient | None = None) -> FastAPI:
    settings = settings or get_settings()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s %(message)s")

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        client = http_client or httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=settings.upstream_connect_timeout,
                read=settings.upstream_read_timeout,
                write=10.0,
                pool=10.0,
            )
        )
        engine = make_engine(settings.database_url)
        providers = build_providers(settings, client)
        catalog = load_catalog(settings.catalog_path, known_providers=set(providers))
        health = HealthRegistry(
            failure_threshold=settings.breaker_failure_threshold,
            cooldown_seconds=settings.breaker_cooldown_seconds,
        )
        for name, spec in catalog.initial_faults.items():
            health.set_fault(name, Fault(**spec))

        app.state.settings = settings
        app.state.http_client = client
        app.state.engine = engine
        app.state.sessionmaker = make_sessionmaker(engine)
        app.state.catalog = catalog
        app.state.health = health
        app.state.router = GatewayRouter(catalog, providers, health, app.state.sessionmaker)
        app.state.started_at = int(time.time())

        if not settings.kodikrouter_api_key:
            log.warning("KODIKROUTER_API_KEY is not set, upstream calls will fail with 401")
        log.info("catalog loaded: %s", ", ".join(catalog.aliases))
        try:
            yield
        finally:
            if http_client is None:
                await client.aclose()
            await engine.dispose()

    app = FastAPI(title="LLM Gateway", version="1.0.0", lifespan=lifespan)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[
            "X-Gateway-Request-Id",
            "X-Gateway-Deployment",
            "X-Gateway-Provider",
            "X-Gateway-Upstream-Model",
            "X-Gateway-Attempts",
            "X-Gateway-Cost",
        ],
    )

    app.add_middleware(AccessLogMiddleware)

    install_error_handlers(app)
    app.include_router(openai.router)
    app.include_router(admin.router)

    @app.get("/health", tags=["meta"])
    async def health_check():
        return {"status": "ok"}

    return app
