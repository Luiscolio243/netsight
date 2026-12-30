"""A stand-in for the Telegram Bot API, so the alerter has somewhere to send in development.

It accepts ``sendMessage`` and ``sendPhoto`` for any token and chat, keeps the latest
messages in memory and shows them at ``GET /telegram/messages``. Point the alerter's
``NETSIGHT_TELEGRAM_API_BASE`` at ``http://simulator:8090/telegram`` to use it; set the
real ``https://api.telegram.org`` (with a real token and chat id) to reach a phone.
"""

from __future__ import annotations

import itertools
from collections import deque
from datetime import UTC, datetime
from typing import Annotated, Any

from fastapi import APIRouter, Body, File, Form, HTTPException, Response, UploadFile, status
from pydantic import BaseModel

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
MAX_PHOTO_BYTES = 10 * 1024 * 1024


class TelegramMessage(BaseModel):
    message_id: int
    chat_id: str
    text: str
    parse_mode: str | None
    photo_bytes: int | None
    received_at: datetime


class FakeTelegram:
    def __init__(self, keep: int = 200) -> None:
        self.messages: deque[TelegramMessage] = deque(maxlen=keep)
        self.photos: dict[int, bytes] = {}
        self._ids = itertools.count(1)

    def add(self, chat_id: str, text: str, parse_mode: str | None, photo: bytes | None) -> int:
        message_id = next(self._ids)
        if len(self.messages) == self.messages.maxlen:
            self.photos.pop(self.messages[0].message_id, None)
        self.messages.append(
            TelegramMessage(
                message_id=message_id,
                chat_id=chat_id,
                text=text,
                parse_mode=parse_mode,
                photo_bytes=None if photo is None else len(photo),
                received_at=datetime.now(tz=UTC),
            )
        )
        if photo is not None:
            self.photos[message_id] = photo
        return message_id


def _ok(message_id: int, chat_id: str) -> dict[str, Any]:
    return {"ok": True, "result": {"message_id": message_id, "chat": {"id": chat_id}}}


def create_router(fake: FakeTelegram) -> APIRouter:
    router = APIRouter(prefix="/telegram", tags=["fake telegram"])

    @router.post("/bot{token}/sendMessage")
    async def send_message(
        token: str, payload: Annotated[dict[str, Any], Body()]
    ) -> dict[str, Any]:
        chat_id, text = str(payload.get("chat_id", "")), payload.get("text")
        if not token or not chat_id or not isinstance(text, str) or not text:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Bad Request: message text is empty")
        message_id = fake.add(chat_id, text, payload.get("parse_mode"), None)
        return _ok(message_id, chat_id)

    @router.post("/bot{token}/sendPhoto")
    async def send_photo(
        token: str,
        chat_id: Annotated[str, Form()],
        photo: Annotated[UploadFile, File()],
        caption: Annotated[str, Form()] = "",
        parse_mode: Annotated[str | None, Form()] = None,
    ) -> dict[str, Any]:
        data = await photo.read(MAX_PHOTO_BYTES + 1)
        if not token or not chat_id or len(data) > MAX_PHOTO_BYTES:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Bad Request: invalid photo")
        if not data.startswith(PNG_MAGIC):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Bad Request: photo is not a PNG")
        message_id = fake.add(chat_id, caption, parse_mode, data)
        return _ok(message_id, chat_id)

    @router.get("/messages")
    async def messages() -> list[TelegramMessage]:
        return list(reversed(fake.messages))

    @router.get("/messages/{message_id}/photo")
    async def photo(message_id: int) -> Response:
        data = fake.photos.get(message_id)
        if data is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, "no photo")
        return Response(content=data, media_type="image/png")

    @router.delete("/messages", status_code=status.HTTP_204_NO_CONTENT)
    async def clear() -> None:
        fake.messages.clear()
        fake.photos.clear()

    return router
