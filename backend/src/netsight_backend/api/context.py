"""Process-wide state of the API, created in the app lifespan."""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from netsight_backend.api.live import LiveHub
from netsight_backend.auth.throttle import LoginThrottle
from netsight_backend.auth.tokens import TokenService
from netsight_backend.settings import ApiSettings
from netsight_common.bus import MessageBus


@dataclass(slots=True)
class AppContext:
    settings: ApiSettings
    engine: AsyncEngine
    sessions: async_sessionmaker[AsyncSession]
    bus: MessageBus
    tokens: TokenService
    throttle: LoginThrottle
    hub: LiveHub
