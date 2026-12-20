"""Liveness and readiness probes (not under ``/api/v1``, not authenticated)."""

from __future__ import annotations

from fastapi import APIRouter, Response, status
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from netsight_backend.api.deps import Context
from netsight_backend.api.schemas import Health

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    """The process is up (used by the container health check)."""
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(context: Context, response: Response) -> Health:
    """Database and message bus are reachable."""
    try:
        async with context.engine.connect() as connection:
            await connection.execute(text("SELECT 1"))
        database = True
    except (SQLAlchemyError, OSError):
        database = False
    bus = await context.bus.ping()
    ok = database and bus
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return Health(status="ok" if ok else "degraded", database=database, bus=bus)
