"""Notification channels: a Telegram bot and email over SMTP (Mailpit locally, SES in AWS).

A channel raises :class:`DeliveryError` when a send fails; ``permanent`` means a retry
cannot help (bad token, unknown chat, rejected recipient). Secrets never reach logs or
error texts: the bot token is part of every Telegram URL, so errors are scrubbed.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable, Sequence
from email.message import EmailMessage
from email.utils import formatdate
from typing import Any, Protocol

import aiosmtplib
import httpx

from netsight_backend.alerts.rules import Channel
from netsight_backend.alerts.text import Message


class DeliveryError(Exception):
    def __init__(
        self, reason: str, *, permanent: bool = False, retry_after_s: float | None = None
    ) -> None:
        super().__init__(reason)
        self.permanent = permanent
        self.retry_after_s = retry_after_s


class Notifier(Protocol):
    channel: Channel

    async def send(self, message: Message, chart: bytes | None, *, key: str) -> None:
        """Deliver one notice; ``key`` is stable across retries of the same notice."""

    async def aclose(self) -> None: ...


class TelegramNotifier:
    """Bot API ``sendPhoto`` (chart + caption) or ``sendMessage`` (text only).

    Telegram allows about one message per second per chat; sends are spaced by
    ``min_interval_s`` and a 429 answer's ``retry_after`` is honoured.
    """

    channel: Channel = "telegram"

    def __init__(
        self,
        token: str,
        chat_id: str,
        *,
        api_base: str = "https://api.telegram.org",
        min_interval_s: float = 1.1,
        timeout_s: float = 10.0,
        client: httpx.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._token = token
        self._chat_id = chat_id
        self._base = f"{api_base.rstrip('/')}/bot{token}"
        self._interval = min_interval_s
        self._client = client or httpx.AsyncClient(timeout=timeout_s)
        self._clock = clock
        self._sleep = sleep
        self._lock = asyncio.Lock()
        self._last = -float("inf")

    def _scrub(self, text: str) -> str:
        return text.replace(self._token, "<token>") if self._token else text

    async def send(self, message: Message, chart: bytes | None, *, key: str) -> None:  # noqa: ARG002
        async with self._lock:
            wait = self._last + self._interval - self._clock()
            if wait > 0:
                await self._sleep(wait)
            try:
                if chart is not None:
                    response = await self._client.post(
                        f"{self._base}/sendPhoto",
                        data={
                            "chat_id": self._chat_id,
                            "caption": message.telegram,
                            "parse_mode": "HTML",
                        },
                        files={"photo": ("alerta.png", chart, "image/png")},
                    )
                else:
                    response = await self._client.post(
                        f"{self._base}/sendMessage",
                        json={
                            "chat_id": self._chat_id,
                            "text": message.telegram,
                            "parse_mode": "HTML",
                            "link_preview_options": {"is_disabled": True},
                        },
                    )
            except httpx.HTTPError as exc:
                raise DeliveryError(self._scrub(f"{type(exc).__name__}: {exc}")) from None
            finally:
                self._last = self._clock()
        self._check(response)

    def _check(self, response: httpx.Response) -> None:
        try:
            body: dict[str, Any] = response.json()
        except ValueError:
            body = {}
        if response.status_code == 200 and body.get("ok") is True:
            return
        description = self._scrub(str(body.get("description") or response.reason_phrase))[:300]
        reason = f"telegram {response.status_code}: {description}"
        if response.status_code == 429:
            retry_after = (body.get("parameters") or {}).get("retry_after")
            raise DeliveryError(reason, retry_after_s=float(retry_after) if retry_after else None)
        # 400 (bad chat id or markup), 401 (bad token), 403 (bot blocked), 404 (bad URL):
        # sending the same thing again gives the same answer.
        raise DeliveryError(reason, permanent=400 <= response.status_code < 500)

    async def aclose(self) -> None:
        await self._client.aclose()


class EmailNotifier:
    """Multipart email (text + HTML with the chart inline) over SMTP.

    ``key`` becomes the Message-ID, so a notice resent after an ambiguous failure is
    recognisably the same message.
    """

    channel: Channel = "email"

    def __init__(
        self,
        *,
        host: str,
        port: int,
        sender: str,
        recipients: Sequence[str],
        username: str | None = None,
        password: str | None = None,
        start_tls: bool = False,
        use_tls: bool = False,
        timeout_s: float = 10.0,
    ) -> None:
        if not recipients:
            msg = "email needs at least one recipient"
            raise ValueError(msg)
        self._host = host
        self._port = port
        self._sender = sender
        self._recipients = list(recipients)
        self._username = username
        self._password = password
        self._start_tls = start_tls
        self._use_tls = use_tls
        self._timeout = timeout_s

    def build(self, message: Message, chart: bytes | None, *, key: str) -> EmailMessage:
        email = EmailMessage()
        email["Subject"] = message.subject
        email["From"] = self._sender
        email["To"] = ", ".join(self._recipients)
        email["Date"] = formatdate(localtime=False, usegmt=True)
        email["Message-ID"] = f"<{key}@netsight>"
        email.set_content(message.text)
        email.add_alternative(message.html, subtype="html")
        if chart is not None:
            html_part = email.get_body(preferencelist=("html",))
            if not isinstance(html_part, EmailMessage):  # pragma: no cover - set just above
                msg = "email has no HTML part"
                raise TypeError(msg)
            html_part.add_related(
                chart,
                maintype="image",
                subtype="png",
                cid="<chart>",
                filename="alerta.png",
                disposition="inline",  # a filename alone makes it an attachment
            )
        return email

    async def send(self, message: Message, chart: bytes | None, *, key: str) -> None:
        email = self.build(message, chart, key=key)
        try:
            await aiosmtplib.send(
                email,
                hostname=self._host,
                port=self._port,
                username=self._username,
                password=self._password,
                start_tls=self._start_tls,
                use_tls=self._use_tls,
                timeout=self._timeout,
            )
        except (aiosmtplib.SMTPRecipientsRefused, aiosmtplib.SMTPAuthenticationError) as exc:
            raise DeliveryError(f"smtp: {type(exc).__name__}", permanent=True) from None
        except (aiosmtplib.SMTPException, OSError) as exc:
            raise DeliveryError(f"smtp: {type(exc).__name__}: {exc}"[:300]) from None

    async def aclose(self) -> None:
        return None
