"""Telegram and email channels: requests, error mapping, secrets kept out of errors."""

from __future__ import annotations

import json
from email.message import EmailMessage
from typing import Any

import aiosmtplib
import httpx
import pytest
from pydantic import SecretStr

from netsight_backend.alerts.notify import DeliveryError, EmailNotifier, TelegramNotifier
from netsight_backend.alerts.text import Message
from netsight_backend.settings import AlerterSettings
from netsight_backend.workers.alerter import build_notifiers

TOKEN = "123456:SECRET-token"
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
MESSAGE = Message(
    subject="[NetSight] 🔴 CRÍTICA · Enlace Te0/0/2 caído — core-rtr-01",
    text="🔴 CRÍTICA · Enlace Te0/0/2 caído\n\ncore-rtr-01",
    html='<p><b>Enlace</b></p><p><img src="cid:chart"></p>',
    telegram="<b>🔴 CRÍTICA · Enlace Te0/0/2 caído</b>",
)


def _telegram(
    handler: Any, *, clock: Any = None, sleeps: list[float] | None = None
) -> TelegramNotifier:
    async def sleep(seconds: float) -> None:
        if sleeps is not None:
            sleeps.append(seconds)

    return TelegramNotifier(
        TOKEN,
        "-1001",
        api_base="https://tg.test/",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        clock=clock or (lambda: 0.0),
        sleep=sleep,
        min_interval_s=1.0,
    )


def _ok(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": {"message_id": 1}})


async def test_photo_goes_as_multipart_with_html_caption() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(request)

    await _telegram(handler).send(MESSAGE, PNG, key="notice-1")
    request = seen[0]
    assert request.url.path == f"/bot{TOKEN}/sendPhoto"
    body = request.read()
    assert b'name="chat_id"\r\n\r\n-1001' in body
    assert b'name="parse_mode"\r\n\r\nHTML' in body
    assert MESSAGE.telegram.encode() in body
    assert b'filename="alerta.png"' in body
    assert PNG in body


async def test_text_only_uses_send_message() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return _ok(request)

    await _telegram(handler).send(MESSAGE, None, key="notice-2")
    assert seen[0].url.path.endswith("/sendMessage")
    payload = json.loads(seen[0].read())
    assert payload["chat_id"] == "-1001"
    assert payload["text"] == MESSAGE.telegram
    assert payload["parse_mode"] == "HTML"


async def test_rate_limit_is_retryable_after_what_telegram_says() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            json={
                "ok": False,
                "description": "Too Many Requests",
                "parameters": {"retry_after": 3},
            },
        )

    with pytest.raises(DeliveryError) as raised:
        await _telegram(handler).send(MESSAGE, None, key="k")
    assert not raised.value.permanent
    assert raised.value.retry_after_s == 3.0


@pytest.mark.parametrize("code", [400, 401, 403, 404])
async def test_client_errors_are_permanent_and_never_show_the_token(code: int) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(code, json={"ok": False, "description": f"bad bot{TOKEN}"})

    with pytest.raises(DeliveryError) as raised:
        await _telegram(handler).send(MESSAGE, None, key="k")
    assert raised.value.permanent
    assert TOKEN not in str(raised.value)
    assert f"telegram {code}" in str(raised.value)


async def test_network_and_server_errors_are_retried() -> None:
    def down(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"cannot reach {request.url}")

    with pytest.raises(DeliveryError) as raised:
        await _telegram(down).send(MESSAGE, None, key="k")
    assert not raised.value.permanent
    assert TOKEN not in str(raised.value)

    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(502, text="<html>bad gateway</html>")

    with pytest.raises(DeliveryError) as raised:
        await _telegram(broken).send(MESSAGE, None, key="k")
    assert not raised.value.permanent


async def test_sends_to_one_chat_are_spaced() -> None:
    now = [100.0]
    sleeps: list[float] = []
    notifier = _telegram(_ok, clock=lambda: now[0], sleeps=sleeps)
    await notifier.send(MESSAGE, None, key="a")
    now[0] += 0.25
    await notifier.send(MESSAGE, None, key="b")
    assert sleeps == [pytest.approx(0.75)]


def _email() -> EmailNotifier:
    return EmailNotifier(
        host="mailpit", port=1025, sender="NetSight <alertas@netsight.local>",
        recipients=["noc@example.test", "guardia@example.test"],
    )  # fmt: skip


def test_email_is_text_plus_html_with_the_chart_inline() -> None:
    email = _email().build(MESSAGE, PNG, key="notice-7")
    assert email["Message-ID"] == "<notice-7@netsight>"
    assert email["Subject"] == MESSAGE.subject
    assert email["To"] == "noc@example.test, guardia@example.test"
    assert [p.get_content_type() for p in email.walk()] == [
        "multipart/alternative",
        "text/plain",
        "multipart/related",
        "text/html",
        "image/png",
    ]
    image = next(p for p in email.walk() if p.get_content_type() == "image/png")
    assert image["Content-ID"] == "<chart>"
    assert image.get_content_disposition() == "inline"
    assert image.get_payload(decode=True) == PNG


def test_email_without_chart_has_no_image() -> None:
    email = _email().build(MESSAGE, None, key="notice-8")
    assert [p.get_content_type() for p in email.walk()] == [
        "multipart/alternative",
        "text/plain",
        "text/html",
    ]


def test_email_needs_a_recipient() -> None:
    with pytest.raises(ValueError, match="recipient"):
        EmailNotifier(host="h", port=25, sender="a@b", recipients=[])


async def test_smtp_errors_map_to_retry_or_give_up(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[EmailMessage] = []

    async def ok(message: EmailMessage, **kwargs: Any) -> None:
        assert kwargs["hostname"] == "mailpit"
        assert kwargs["port"] == 1025
        sent.append(message)

    monkeypatch.setattr(aiosmtplib, "send", ok)
    await _email().send(MESSAGE, PNG, key="notice-9")
    assert sent[0]["Message-ID"] == "<notice-9@netsight>"

    async def refused(message: EmailMessage, **kwargs: Any) -> None:
        raise aiosmtplib.SMTPRecipientsRefused([])

    monkeypatch.setattr(aiosmtplib, "send", refused)
    with pytest.raises(DeliveryError) as raised:
        await _email().send(MESSAGE, None, key="k")
    assert raised.value.permanent

    async def down(message: EmailMessage, **kwargs: Any) -> None:
        raise aiosmtplib.SMTPConnectError("connection refused")

    monkeypatch.setattr(aiosmtplib, "send", down)
    with pytest.raises(DeliveryError) as raised:
        await _email().send(MESSAGE, None, key="k")
    assert not raised.value.permanent


async def test_build_notifiers_enables_only_configured_channels() -> None:
    assert build_notifiers(AlerterSettings(telegram_bot_token=None, smtp_host=None)) == {}
    # A token without a chat, or a server without recipients, is not a channel.
    assert (
        build_notifiers(AlerterSettings(telegram_bot_token=SecretStr("t"), telegram_chat_id=None))
        == {}
    )
    assert build_notifiers(AlerterSettings(smtp_host="mail", email_to=" , ")) == {}
    both = build_notifiers(
        AlerterSettings(
            telegram_bot_token=SecretStr("123:abc"),
            telegram_chat_id="-100",
            smtp_host="mail",
            smtp_password=SecretStr("secret"),
            email_to="noc@x.test, ops@x.test",
        )
    )
    try:
        assert isinstance(both["telegram"], TelegramNotifier)
        assert isinstance(both["email"], EmailNotifier)
    finally:
        for notifier in both.values():
            await notifier.aclose()
