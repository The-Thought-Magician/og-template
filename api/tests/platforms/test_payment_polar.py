"""What the common test cannot say for Polar: statuses, refusals and Standard Webhooks checks."""

import base64
import hashlib
import hmac
import json
from typing import Any

import httpx
import pytest
from samples import load_sample, use_settings

from app.platforms.payments import (
    Buyer,
    PaymentFailed,
    WebhookBodyError,
    WebhookSignatureError,
    polar,
)

NOW = 1_800_000_000
CHK = "44444444-4444-4444-8444-444444444444"
SUB = "55555555-5555-4555-8555-555555555555"
KEY = b"test-webhook-secret"
ORDER = b'{"type": "order.created", "data": {"id": "x", "subscription_id": null}}'


def serving(routes: dict[str, Any]) -> httpx.AsyncClient:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=routes[request.url.path])

    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


def provider(monkeypatch: pytest.MonkeyPatch, http: httpx.AsyncClient) -> polar.Polar:
    use_settings(monkeypatch, load_sample("payments", "polar"))
    return polar.Polar(http, polar.Settings.read())


def checkout(status: str, sub: str | None = None) -> dict[str, Any]:
    return {"id": CHK, "status": status, "url": "https://buy.test", "subscription_id": sub}


def subscription(status: str, cancel: bool = False) -> dict[str, Any]:
    return {
        "id": SUB,
        "status": status,
        "cancel_at_period_end": cancel,
        "current_period_end": "2027-02-01T00:00:00Z",
        "checkout_id": CHK,
    }


@pytest.mark.parametrize(
    ("theirs", "url", "ours"),
    [
        ("open", "https://buy.test", "open"),
        ("confirmed", None, "open"),
        ("succeeded", None, "open"),
        ("expired", None, "ended"),
        ("failed", None, "ended"),
    ],
)
async def test_checkout_statuses_without_a_subscription(
    theirs: str, url: str | None, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with serving({f"/v1/checkouts/{CHK}": checkout(theirs)}) as http:
        found = await provider(monkeypatch, http).read_subscription(CHK)
    assert (found.status, found.url) == (ours, url)


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("active", "active"),
        ("trialing", "active"),
        ("incomplete", "open"),
        ("past_due", "open"),
        ("unpaid", "open"),
        ("canceled", "ended"),
        ("incomplete_expired", "ended"),
    ],
)
async def test_subscription_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = {
        f"/v1/checkouts/{CHK}": checkout("succeeded", SUB),
        f"/v1/subscriptions/{SUB}": subscription(theirs),
    }
    async with serving(routes) as http:
        found = await provider(monkeypatch, http).read_subscription(CHK)
    assert found.status == ours
    assert found.ends_at is not None


async def test_cancel_without_a_subscription_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async with serving({f"/v1/checkouts/{CHK}": checkout("open")}) as http:
        with pytest.raises(PaymentFailed) as caught:
            await provider(monkeypatch, http).cancel_subscription(CHK)
    assert caught.value.code == "no_subscription"


async def test_start_sends_the_buyer_email(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(201, json=checkout("open"))

    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        made = await provider(monkeypatch, http).start_subscription(
            Buyer(
                "11111111-1111-4111-8111-111111111111",
                "reader@example.com",
                "https://app.example.com/account",
            ),
            "22222222-2222-4222-8222-222222222222",
        )
    assert made.reference == CHK
    assert json.loads(seen[0].content)["customer_email"] == "reader@example.com"


def sign(body: bytes, stamp: int = NOW, version: str = "v1") -> dict[str, str]:
    signed = f"msg_1.{stamp}.".encode() + body
    value = base64.b64encode(hmac.new(KEY, signed, hashlib.sha256).digest()).decode()
    return {
        "webhook-id": "msg_1",
        "webhook-timestamp": str(stamp),
        "webhook-signature": f"{version},{value}",
    }


async def deliver(
    monkeypatch: pytest.MonkeyPatch,
    body: bytes,
    headers: dict[str, str],
    secret: str | None = None,
) -> str | None:
    use_settings(monkeypatch, load_sample("payments", "polar"))
    if secret is not None:
        monkeypatch.setenv("POLAR_WEBHOOK_SECRET", secret)
    async with serving({}) as http:
        settings = polar.Settings.read()
        return await polar.Polar(http, settings).check_webhook(body, httpx.Headers(headers))


async def test_one_valid_signature_among_several_is_enough(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    headers = sign(ORDER)
    headers["webhook-signature"] = "v1,bogus " + headers["webhook-signature"]
    assert await deliver(monkeypatch, ORDER, headers) is None


async def test_an_old_scheme_signature_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    with pytest.raises(WebhookSignatureError):
        await deliver(monkeypatch, ORDER, sign(ORDER, version="v2"))


async def test_a_timestamp_older_than_five_minutes_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW + 301)
    with pytest.raises(WebhookSignatureError):
        await deliver(monkeypatch, ORDER, sign(ORDER))


async def test_a_secret_that_is_not_base64_refuses_everything(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    with pytest.raises(WebhookSignatureError):
        await deliver(monkeypatch, ORDER, sign(ORDER), secret="whsec_not base64!")


async def test_a_signed_body_that_is_not_json_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    body = b"not json"
    with pytest.raises(WebhookBodyError):
        await deliver(monkeypatch, body, sign(body))
