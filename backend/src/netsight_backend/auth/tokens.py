"""Signed, short-lived access tokens and longer-lived refresh tokens (ADR-0012).

Both are HS256 JWTs with distinct audiences, so one can never be used as the other.

- Access token: ``sub`` (user id), ``role``; sent as ``Authorization: Bearer``. Kept in
  memory by the browser, never in storage.
- Refresh token: ``sub`` and ``ver`` (the user's ``token_version``); lives in an
  ``HttpOnly`` cookie scoped to the auth endpoints. Bumping ``token_version`` revokes
  every refresh token of the user.
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import jwt

ISSUER = "netsight"
ACCESS_AUDIENCE = "netsight-api"
REFRESH_AUDIENCE = "netsight-refresh"
ALGORITHM = "HS256"
MIN_SECRET_LENGTH = 32
LEEWAY_S = 10


class TokenError(Exception):
    """The token is missing, malformed, expired, or was not issued by this service."""


@dataclass(frozen=True, slots=True)
class AccessClaims:
    user_id: int
    role: str
    expires_at: float
    """Epoch seconds."""


@dataclass(frozen=True, slots=True)
class RefreshClaims:
    user_id: int
    version: int
    expires_at: float


@dataclass(frozen=True, slots=True)
class IssuedToken:
    token: str
    expires_at: float


class TokenService:
    def __init__(
        self,
        secret: str,
        *,
        access_ttl_s: int,
        refresh_ttl_s: int,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if len(secret) < MIN_SECRET_LENGTH:
            msg = f"token secret must have at least {MIN_SECRET_LENGTH} characters"
            raise ValueError(msg)
        self._secret = secret
        self._access_ttl_s = access_ttl_s
        self._refresh_ttl_s = refresh_ttl_s
        self._clock = clock

    @property
    def refresh_ttl_s(self) -> int:
        return self._refresh_ttl_s

    def issue_access(self, user_id: int, role: str) -> IssuedToken:
        return self._issue(ACCESS_AUDIENCE, self._access_ttl_s, sub=str(user_id), role=role)

    def issue_refresh(self, user_id: int, version: int) -> IssuedToken:
        return self._issue(REFRESH_AUDIENCE, self._refresh_ttl_s, sub=str(user_id), ver=version)

    def decode_access(self, token: str) -> AccessClaims:
        claims = self._decode(token, ACCESS_AUDIENCE, extra=("role",))
        role = claims["role"]
        if not isinstance(role, str):
            raise TokenError("invalid role claim")
        return AccessClaims(user_id=_user_id(claims), role=role, expires_at=float(claims["exp"]))

    def decode_refresh(self, token: str) -> RefreshClaims:
        claims = self._decode(token, REFRESH_AUDIENCE, extra=("ver",))
        version = claims["ver"]
        if not isinstance(version, int):
            raise TokenError("invalid version claim")
        return RefreshClaims(
            user_id=_user_id(claims), version=version, expires_at=float(claims["exp"])
        )

    def _issue(self, audience: str, ttl_s: int, **claims: Any) -> IssuedToken:
        now = int(self._clock())
        payload = {
            "iss": ISSUER,
            "aud": audience,
            "iat": now,
            "exp": now + ttl_s,
            "jti": uuid.uuid4().hex,
            **claims,
        }
        return IssuedToken(jwt.encode(payload, self._secret, algorithm=ALGORITHM), now + ttl_s)

    def _decode(self, token: str, audience: str, *, extra: tuple[str, ...]) -> dict[str, Any]:
        try:
            return jwt.decode(
                token,
                self._secret,
                algorithms=[ALGORITHM],
                audience=audience,
                issuer=ISSUER,
                leeway=LEEWAY_S,
                options={"require": ["exp", "iat", "sub", "aud", "iss", *extra]},
            )
        except jwt.PyJWTError as exc:
            raise TokenError(str(exc)) from exc


def _user_id(claims: dict[str, Any]) -> int:
    try:
        return int(claims["sub"])
    except (TypeError, ValueError) as exc:
        raise TokenError("invalid subject") from exc
