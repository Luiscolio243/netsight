"""User administration (admin role)."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from netsight_backend.api.deps import AdminUser, Session
from netsight_backend.api.schemas import UserCreate, UserOut, UserUpdate
from netsight_backend.auth.passwords import hash_password_async
from netsight_backend.db.models import User

router = APIRouter(prefix="/users", tags=["users"])


@router.get("")
async def list_users(_: AdminUser, session: Session) -> list[UserOut]:
    users = await session.scalars(select(User).order_by(User.username))
    return [UserOut.model_validate(u) for u in users]


@router.post(
    "", status_code=status.HTTP_201_CREATED, responses={409: {"description": "Name taken"}}
)
async def create_user(body: UserCreate, _: AdminUser, session: Session) -> UserOut:
    user = User(
        username=body.username,
        password_hash=await hash_password_async(body.password),
        role=body.role,
    )
    session.add(user)
    try:
        await session.commit()
    except IntegrityError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, "username already exists") from exc
    await session.refresh(user)
    return UserOut.model_validate(user)


@router.patch("/{user_id}", responses={404: {"description": "Unknown user"}})
async def update_user(
    user_id: int, body: UserUpdate, admin: AdminUser, session: Session
) -> UserOut:
    user = await session.get(User, user_id)
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown user")
    if user.id == admin.id and (body.role == "viewer" or body.is_active is False):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "you cannot demote or deactivate yourself")
    revoke = False
    if body.role is not None:
        user.role = body.role
    if body.is_active is not None:
        revoke = revoke or (user.is_active and not body.is_active)
        user.is_active = body.is_active
    if body.password is not None:
        user.password_hash = await hash_password_async(body.password)
        revoke = True
    if revoke:
        user.token_version += 1  # logs the user out everywhere
    await session.commit()
    await session.refresh(user)
    return UserOut.model_validate(user)
