"""What the common test cannot say for Dodo Payments: its statuses, refusals and webhook checks."""

import base64
import hashlib
import hmac
from typing import Any

import httpx
import pytest
from samples import load_sample, use_settings

from app.platforms.payments import (
    PaymentFailed,
    WebhookBodyError,
    WebhookSignatureError,
    dodo,
)

NOW = 1_800_000_000
CKS = "cks_123"
PAY = "pay_123"
SUB = "sub_123"
KEY = b"test-webhook-secret"
PAID = b'{"type": "payment.succeeded", "data": {"checkout_session_id": "cks_123"}}'


def serving(routes: dict[str, Any]) -> httpx.AsyncClient:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=routes[request.url.path])

    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


def provider(monkeypatch: pytest.MonkeyPatch, http: httpx.AsyncClient) -> dodo.Dodo:
    use_settings(monkeypatch, load_sample("payments", "dodo"))
    return dodo.Dodo(http, dodo.Settings.read())


def routes(payment: str | None, sub: str | None, status: str) -> dict[str, Any]:
    found = {f"/checkouts/{CKS}": {"id": CKS, "payment_id": payment}}
    if payment is not None:
        found[f"/payments/{PAY}"] = {"payment_id": PAY, "subscription_id": sub}
    if sub is not None:
        found[f"/subscriptions/{SUB}"] = {
            "subscription_id": SUB,
            "status": status,
            "next_billing_date": None,
        }
    return found


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("active", "active"),
        ("on_hold", "open"),
        ("pending", "open"),
        ("cancelled", "ended"),
        ("expired", "ended"),
        ("failed", "ended"),
    ],
)
async def test_subscription_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with serving(routes(PAY, SUB, theirs)) as http:
        found = await provider(monkeypatch, http).read_subscription(CKS)
    assert found.status == ours
    assert found.url is None


async def test_an_open_session_with_no_payment_is_open_without_a_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with serving(routes(None, None, "")) as http:
        found = await provider(monkeypatch, http).read_subscription(CKS)
    assert (found.status, found.url) == ("open", None)


async def test_a_payment_without_a_subscription_is_open(monkeypatch: pytest.MonkeyPatch) -> None:
    async with serving(routes(PAY, None, "")) as http:
        found = await provider(monkeypatch, http).read_subscription(CKS)
    assert found.status == "open"


async def test_cancel_without_a_subscription_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async with serving(routes(None, None, "")) as http:
        with pytest.raises(PaymentFailed) as caught:
            await provider(monkeypatch, http).cancel_subscription(CKS)
    assert caught.value.code == "no_subscription"


def signed(body: bytes, stamp: int = NOW) -> dict[str, str]:
    # The secret is whsec_ and the base64 of KEY, so the HMAC key is KEY itself.
    signed_text = f"msg_1.{stamp}.".encode() + body
    value = base64.b64encode(hmac.new(KEY, signed_text, hashlib.sha256).digest()).decode()
    return {
        "webhook-id": "msg_1",
        "webhook-timestamp": str(stamp),
        "webhook-signature": f"v1,{value}",
    }


async def deliver(
    monkeypatch: pytest.MonkeyPatch, body: bytes, headers: dict[str, str]
) -> str | None:
    use_settings(monkeypatch, load_sample("payments", "dodo"))
    async with serving({}) as http:
        settings = dodo.Settings.read()
        return await dodo.Dodo(http, settings).check_webhook(body, httpx.Headers(headers))


async def test_a_signed_body_that_is_not_json_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    with pytest.raises(WebhookBodyError):
        await deliver(monkeypatch, b"not json", signed(b"not json"))


async def test_a_signature_older_than_the_tolerance_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW + 301)
    with pytest.raises(WebhookSignatureError):
        await deliver(monkeypatch, PAID, signed(PAID))


async def test_a_payment_event_names_its_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    assert await deliver(monkeypatch, PAID, signed(PAID)) == CKS
