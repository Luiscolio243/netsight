"""Application factory and the ``netsight-api`` entry point."""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import structlog
import uvicorn
from fastapi import APIRouter, FastAPI
from prometheus_client import make_asgi_app
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from netsight_backend.api.context import AppContext
from netsight_backend.api.live import LiveHub
from netsight_backend.api.observability import record_request
from netsight_backend.api.routes import auth, devices, events, health, live, users
from netsight_backend.auth.throttle import LoginThrottle
from netsight_backend.auth.tokens import TokenService
from netsight_backend.settings import ApiSettings
from netsight_common.bus import MessageBus, create_bus
from netsight_common.logs import configure_logging
from netsight_common.observability import BUILD_INFO

log = structlog.stdlib.get_logger(__name__)

API_PREFIX = "/api/v1"


def _token_secret(settings: ApiSettings) -> str:
    if settings.jwt_secret is not None:
        return settings.jwt_secret.get_secret_value()
    log.warning(
        "jwt_secret_generated",
        detail="NETSIGHT_JWT_SECRET is not set; sessions will not survive a restart",
    )
    return secrets.token_urlsafe(48)


def create_app(
    settings: ApiSettings,
    *,
    engine: AsyncEngine | None = None,
    bus: MessageBus | None = None,
) -> FastAPI:
    """Build the API. ``engine`` and ``bus`` are injected by tests; otherwise they are
    created from the settings when the app starts and closed when it stops."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        own_engine = engine is None
        own_bus = bus is None
        db = engine or create_async_engine(
            settings.sqlalchemy_url(), pool_size=settings.db_pool_size, pool_pre_ping=True
        )
        message_bus = bus or create_bus(settings.bus_url)
        hub = LiveHub(message_bus, queue_size=settings.live_queue_size)
        app.state.context = AppContext(
            settings=settings,
            engine=db,
            sessions=async_sessionmaker(db, expire_on_commit=False),
            bus=message_bus,
            tokens=TokenService(
                _token_secret(settings),
                access_ttl_s=settings.access_token_ttl_s,
                refresh_ttl_s=settings.refresh_token_ttl_s,
            ),
            throttle=LoginThrottle(
                max_failures=settings.login_max_failures, window_s=settings.login_window_s
            ),
            hub=hub,
        )
        hub_task = asyncio.create_task(hub.run(), name="live-hub")
        try:
            yield
        finally:
            hub_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await hub_task
            if own_bus:
                await message_bus.close()
            if own_engine:
                await db.dispose()

    app = FastAPI(
        title="NetSight API",
        version="0.1.0",
        description="Network devices, their metrics, anomalies and alerts.",
        lifespan=lifespan,
        openapi_url=f"{API_PREFIX}/openapi.json",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=None,
    )
    app.middleware("http")(record_request)
    api = APIRouter(prefix=API_PREFIX)
    for module in (auth, users, devices, events, live):
        api.include_router(module.router)
    app.include_router(api)
    app.include_router(health.router)
    app.mount("/metrics", make_asgi_app())
    return app


def main() -> None:
    settings = ApiSettings()
    configure_logging("api", settings.log_level, json=settings.log_json)
    BUILD_INFO.info({"component": "api", "version": "0.1.0"})
    uvicorn.run(
        create_app(settings),
        host=settings.host,
        port=settings.port,
        log_config=None,
        access_log=False,
        proxy_headers=True,
        forwarded_allow_ips=settings.forwarded_allow_ips,
        ws_ping_interval=20.0,
        ws_ping_timeout=20.0,
    )


if __name__ == "__main__":
    main()
