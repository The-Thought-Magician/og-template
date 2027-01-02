"""What the common test cannot say for Creem: its statuses, refusals and webhook checks."""

import hashlib
import hmac
from typing import Any

import httpx
import pytest
from samples import load_sample, use_settings

from app.platforms.payments import PaymentFailed, WebhookBodyError, WebhookSignatureError, creem

CH = "ch_4l0N34kxo16AhRKUHFUuXr"
SUB = "sub_21lfZb67szyvMiXnm6SVi0"
KEY = b"test-webhook-secret"
PAID = b'{"eventType": "checkout.completed", "object": {"id": "ch_4l0N34kxo16AhRKUHFUuXr"}}'


def serving(routes: dict[str, Any]) -> httpx.AsyncClient:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=routes[request.url.path])

    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


def provider(monkeypatch: pytest.MonkeyPatch, http: httpx.AsyncClient) -> creem.Creem:
    use_settings(monkeypatch, load_sample("payments", "creem"))
    return creem.Creem(http, creem.Settings.read())


def checkout(status: str, sub: str | None = None) -> dict[str, Any]:
    return {"id": CH, "status": status, "checkout_url": "https://pay.test", "subscription": sub}


@pytest.mark.parametrize(
    ("theirs", "url", "ours"),
    [
        ("pending", "https://pay.test", "open"),
        ("completed", None, "open"),
        ("expired", None, "ended"),
    ],
)
async def test_checkout_statuses_without_a_subscription(
    theirs: str, url: str | None, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with serving({"/v1/checkouts": checkout(theirs)}) as http:
        found = await provider(monkeypatch, http).read_subscription(CH)
    assert (found.status, found.url) == (ours, url)


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("active", "active"),
        ("paid", "active"),
        ("trialing", "active"),
        ("unpaid", "open"),
        ("paused", "open"),
        ("canceled", "ended"),
        ("expired", "ended"),
    ],
)
async def test_subscription_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = {
        "/v1/checkouts": checkout("completed", SUB),
        "/v1/subscriptions": {"id": SUB, "status": theirs},
    }
    async with serving(routes) as http:
        found = await provider(monkeypatch, http).read_subscription(CH)
    assert found.status == ours


async def test_cancel_without_a_subscription_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async with serving({"/v1/checkouts": checkout("pending")}) as http:
        with pytest.raises(PaymentFailed) as caught:
            await provider(monkeypatch, http).cancel_subscription(CH)
    assert caught.value.code == "no_subscription"


def sign(body: bytes) -> dict[str, str]:
    return {"creem-signature": hmac.new(KEY, body, hashlib.sha256).hexdigest()}


async def deliver(
    monkeypatch: pytest.MonkeyPatch, body: bytes, headers: dict[str, str]
) -> str | None:
    use_settings(monkeypatch, load_sample("payments", "creem"))
    async with serving({}) as http:
        return await creem.Creem(http, creem.Settings.read()).check_webhook(
            body, httpx.Headers(headers)
        )


async def test_a_paid_checkout_names_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    assert await deliver(monkeypatch, PAID, sign(PAID)) == CH


async def test_a_missing_signature_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(WebhookSignatureError):
        await deliver(monkeypatch, PAID, {})


async def test_a_signed_body_that_is_not_json_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(WebhookBodyError):
        await deliver(monkeypatch, b"not json", sign(b"not json"))
