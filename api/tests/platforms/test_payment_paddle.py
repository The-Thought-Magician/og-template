"""What the common test cannot say for Paddle: its statuses, refusals and webhook edge cases."""

import hashlib
import hmac
from typing import Any

import httpx
import pytest
from samples import load_sample, use_settings

from app.platforms import PlatformError
from app.platforms.payments import (
    Buyer,
    PaymentFailed,
    WebhookBodyError,
    WebhookSignatureError,
    paddle,
)

NOW = 1_800_000_000
BUYER_USER = "11111111-1111-4111-8111-111111111111"
TXN = "txn_00000000000000000000000001"
SUB = "sub_00000000000000000000000001"


def serving(routes: dict[str, Any]) -> httpx.AsyncClient:
    def answer(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=routes[request.url.path])

    return httpx.AsyncClient(transport=httpx.MockTransport(answer))


def provider(monkeypatch: pytest.MonkeyPatch, http: httpx.AsyncClient) -> paddle.Paddle:
    use_settings(monkeypatch, load_sample("payments", "paddle"))
    return paddle.Paddle(http, paddle.Settings.read())


def transaction(status: str, sub: str | None = None, url: str | None = None) -> dict[str, Any]:
    checkout = {"url": url} if url else None
    return {"data": {"id": TXN, "status": status, "subscription_id": sub, "checkout": checkout}}


def subscription(status: str, change: str | None = None) -> dict[str, Any]:
    scheduled = {"action": change, "effective_at": "2027-02-01T00:00:00Z"} if change else None
    period = {"starts_at": "2027-01-01T00:00:00Z", "ends_at": "2027-02-01T00:00:00Z"}
    return {
        "data": {
            "id": SUB,
            "status": status,
            "current_billing_period": period,
            "scheduled_change": scheduled,
        }
    }


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [("draft", "open"), ("ready", "open"), ("completed", "open"), ("canceled", "ended")],
)
async def test_unpaid_transaction_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = {f"/transactions/{TXN}": transaction(theirs, url="https://pay.test")}
    async with serving(routes) as http:
        found = await provider(monkeypatch, http).read_subscription(TXN)
    assert found.status == ours
    assert found.url == ("https://pay.test" if ours == "open" else None)


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("active", "active"),
        ("trialing", "active"),
        ("past_due", "open"),
        ("paused", "open"),
        ("canceled", "ended"),
    ],
)
async def test_subscription_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    routes = {
        f"/transactions/{TXN}": transaction("completed", sub=SUB),
        f"/subscriptions/{SUB}": subscription(theirs),
    }
    async with serving(routes) as http:
        found = await provider(monkeypatch, http).read_subscription(TXN)
    assert (found.status, found.url) == (ours, None)
    assert found.ends_at_period_end is False


async def test_a_checkout_without_a_link_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = {"/transactions": transaction("ready", url=None)}
    async with serving(routes) as http:
        with pytest.raises(PaymentFailed) as caught:
            await provider(monkeypatch, http).start_subscription(
                Buyer(BUYER_USER, "x@example.com", "https://app.test"), "attempt"
            )
    assert caught.value.code == "no_checkout"


async def test_cancel_without_a_subscription_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    routes = {f"/transactions/{TXN}": transaction("ready", url="https://pay.test")}
    async with serving(routes) as http:
        with pytest.raises(PaymentFailed) as caught:
            await provider(monkeypatch, http).cancel_subscription(TXN)
    assert caught.value.code == "no_subscription"


async def test_a_refused_call_keeps_its_code(monkeypatch: pytest.MonkeyPatch) -> None:
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda _: httpx.Response(404, json={"error": {"code": "not_found"}})
        )
    ) as http:
        with pytest.raises(PlatformError) as caught:
            await provider(monkeypatch, http).read_subscription(TXN)
    assert (caught.value.http_status, caught.value.code) == (404, "not_found")


def signed(body: bytes, stamp: int = NOW) -> dict[str, str]:
    digest = hmac.new(b"test-webhook-secret", f"{stamp}:".encode() + body, hashlib.sha256)
    return {"Paddle-Signature": f"ts={stamp};h1={digest.hexdigest()}"}


async def test_a_signed_body_that_is_not_json_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    body = b"not json"
    async with serving({}) as http:
        with pytest.raises(WebhookBodyError):
            await provider(monkeypatch, http).check_webhook(body, signed(body))


async def test_a_signature_older_than_five_seconds_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW + 6)
    body = b'{"event_type": "transaction.completed", "data": {"id": "txn_1"}}'
    async with serving({}) as http:
        with pytest.raises(WebhookSignatureError):
            await provider(monkeypatch, http).check_webhook(body, signed(body))


async def test_an_event_we_do_not_use_needs_no_call(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    body = b'{"event_type": "price.updated", "data": {"id": "pri_1"}}'
    async with serving({}) as http:
        found = await provider(monkeypatch, http).check_webhook(body, signed(body))
    assert found is None
