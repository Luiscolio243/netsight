"""Login, token refresh, logout and the current user (ADR-0012)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Cookie, HTTPException, Request, Response, status
from sqlalchemy import select

from netsight_backend.api.deps import Context, CurrentUser, Session, unauthorized
from netsight_backend.api.schemas import LoginRequest, PasswordChange, TokenResponse, UserOut
from netsight_backend.auth.passwords import (
    hash_password_async,
    needs_rehash,
    verify_password_async,
)
from netsight_backend.auth.tokens import TokenError
from netsight_backend.db.models import User
from netsight_common.timeutil import utcnow

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE = "netsight_refresh"
REFRESH_COOKIE_PATH = "/api/v1/auth"


def _set_refresh_cookie(response: Response, context: Context, user: User) -> None:
    refresh = context.tokens.issue_refresh(user.id, user.token_version)
    response.set_cookie(
        REFRESH_COOKIE,
        refresh.token,
        max_age=context.tokens.refresh_ttl_s,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=context.settings.cookie_secure,
        samesite="strict",
    )


def _clear_refresh_cookie(response: Response, context: Context) -> None:
    response.delete_cookie(
        REFRESH_COOKIE,
        path=REFRESH_COOKIE_PATH,
        httponly=True,
        secure=context.settings.cookie_secure,
        samesite="strict",
    )


def _access(context: Context, user: User) -> TokenResponse:
    access = context.tokens.issue_access(user.id, user.role)
    return TokenResponse(access_token=access.token, expires_in=context.settings.access_token_ttl_s)


@router.post(
    "/login",
    responses={401: {"description": "Invalid credentials"}, 429: {"description": "Throttled"}},
)
async def login(
    body: LoginRequest, request: Request, response: Response, context: Context, session: Session
) -> TokenResponse:
    """Exchange username and password for an access token and a refresh cookie."""
    username = body.username.lower()
    client = request.client.host if request.client else "unknown"
    key = f"{username}|{client}"
    retry_after = context.throttle.retry_after(key)
    if retry_after > 0:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "too many failed logins, try again later",
            headers={"Retry-After": str(int(retry_after) + 1)},
        )
    user = await session.scalar(select(User).where(User.username == username))
    valid = await verify_password_async(user.password_hash if user else None, body.password)
    if user is None or not valid or not user.is_active:
        context.throttle.failure(key)
        raise unauthorized("invalid username or password")
    context.throttle.success(key)
    user.last_login_at = utcnow()
    if needs_rehash(user.password_hash):
        user.password_hash = await hash_password_async(body.password)
    await session.commit()
    _set_refresh_cookie(response, context, user)
    return _access(context, user)


@router.post("/refresh", responses={401: {"description": "Missing, invalid or revoked"}})
async def refresh(
    response: Response,
    context: Context,
    session: Session,
    token: Annotated[str | None, Cookie(alias=REFRESH_COOKIE)] = None,
) -> TokenResponse:
    """Issue a new access token from the refresh cookie (and rotate the cookie)."""
    if not token:
        raise unauthorized("no session")
    try:
        claims = context.tokens.decode_refresh(token)
    except TokenError as exc:
        raise _expired_session(context) from exc
    user = await session.get(User, claims.user_id)
    if user is None or not user.is_active or user.token_version != claims.version:
        raise _expired_session(context)
    _set_refresh_cookie(response, context, user)
    return _access(context, user)


def _expired_session(context: Context) -> HTTPException:
    response = Response()
    _clear_refresh_cookie(response, context)
    exc = unauthorized("session expired")
    exc.headers = {**(exc.headers or {}), "set-cookie": response.headers["set-cookie"]}
    return exc


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(response: Response, context: Context) -> None:
    """Forget the refresh cookie of this browser."""
    _clear_refresh_cookie(response, context)


@router.get("/me")
async def me(user: CurrentUser) -> UserOut:
    return UserOut.model_validate(user)


@router.post("/password", responses={400: {"description": "Wrong current password"}})
async def change_password(
    body: PasswordChange,
    response: Response,
    user: CurrentUser,
    context: Context,
    session: Session,
) -> TokenResponse:
    """Change your own password. Every other session of the user is logged out."""
    if not await verify_password_async(user.password_hash, body.current_password):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "current password is wrong")
    user.password_hash = await hash_password_async(body.new_password)
    user.token_version += 1
    await session.commit()
    _set_refresh_cookie(response, context, user)
    return _access(context, user)
