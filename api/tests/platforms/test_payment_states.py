"""What the common test cannot say for every platform: each one's statuses and refusals."""

import hashlib
import hmac
import json
from typing import Any

import httpx
import pytest
from samples import load_sample, use_settings

from app.platforms.payments import (
    OneTimePayments,
    PaymentFailed,
    Refunds,
    WebhookBodyError,
    WebhookSignatureError,
    razorpay,
    stripe,
)

NOW = 1_800_000_000


def answering(body: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=body))
    )


def rzp(monkeypatch: pytest.MonkeyPatch, http: httpx.AsyncClient) -> razorpay.Razorpay:
    use_settings(monkeypatch, load_sample("payments", "razorpay"))
    return razorpay.Razorpay(http, razorpay.Settings.read())


def strp(monkeypatch: pytest.MonkeyPatch, http: httpx.AsyncClient) -> stripe.Stripe:
    use_settings(monkeypatch, load_sample("payments", "stripe"))
    return stripe.Stripe(http, stripe.Settings.read())


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("created", "open"),
        ("authenticated", "open"),
        ("active", "active"),
        ("pending", "open"),
        ("halted", "open"),
        ("paused", "open"),
        ("cancelled", "ended"),
        ("completed", "ended"),
        ("expired", "ended"),
    ],
)
async def test_razorpay_subscription_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"id": "sub_1", "status": theirs, "short_url": "https://rzp.test", "current_end": None}
    async with answering(body) as http:
        found = await rzp(monkeypatch, http).read_subscription("sub_1")
    assert (found.status, found.url) == (ours, "https://rzp.test" if ours == "open" else None)


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("created", "open"),
        ("partially_paid", "open"),
        ("paid", "paid"),
        ("cancelled", "ended"),
        ("expired", "ended"),
    ],
)
async def test_razorpay_payment_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with answering({"status": theirs}) as http:
        assert (await rzp(monkeypatch, http).read_payment("plink_1")).status == ours


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [("paid", "paid"), ("issued", "open"), ("cancelled", "void"), ("expired", "void")],
)
async def test_razorpay_invoice_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = {"id": "inv_1", "amount": 1, "currency": "INR", "status": theirs, "created_at": 0}
    async with answering({"items": [item]}) as http:
        [invoice] = await rzp(monkeypatch, http).list_invoices("sub_1")
    assert (invoice.status, invoice.url) == (ours, None)


@pytest.mark.parametrize(
    ("answer", "code"),
    [
        ({"status": "created"}, "no_captured_payment"),
        (
            {"status": "failed", "payments": [{"payment_id": "pay_1", "status": "captured"}]},
            "refund_failed",
        ),
    ],
)
async def test_razorpay_refund_that_cannot_happen(
    answer: dict[str, Any], code: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with answering(answer) as http:
        with pytest.raises(PaymentFailed) as caught:
            await rzp(monkeypatch, http).refund("plink_1", 1, "refund-key-1")
    assert caught.value.code == code


def rzp_signed(body: str) -> httpx.Headers:
    signature = hmac.new(b"test-webhook-secret", body.encode(), hashlib.sha256).hexdigest()
    return httpx.Headers({"X-Razorpay-Signature": signature})


@pytest.mark.parametrize("body", ["not json", "{}", '{"event": "subscription.halted"}'])
async def test_razorpay_signed_webhook_that_cannot_be_read(
    body: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with httpx.AsyncClient() as http:
        with pytest.raises(WebhookBodyError):
            await rzp(monkeypatch, http).check_webhook(body.encode(), rzp_signed(body))


@pytest.mark.parametrize("body", [b"not json", b'{"event": "payment_link.paid", "payload": {}}'])
async def test_razorpay_payment_webhook_that_cannot_be_read(
    body: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with httpx.AsyncClient() as http:
        with pytest.raises(WebhookBodyError):
            rzp(monkeypatch, http).payment_in_webhook(body)


def session(**changes: object) -> dict[str, object]:
    return {"id": "cs_1", "status": "complete", "payment_status": "unpaid", **changes}


def subscription(status: str) -> dict[str, object]:
    return {"id": "sub_1", "status": status, "cancel_at_period_end": False, "items": {"data": []}}


@pytest.mark.parametrize(
    ("theirs", "ours"),
    [
        ("active", "active"),
        ("trialing", "active"),
        ("incomplete", "open"),
        ("past_due", "open"),
        ("unpaid", "open"),
        ("paused", "open"),
        ("canceled", "ended"),
        ("incomplete_expired", "ended"),
    ],
)
async def test_stripe_subscription_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with answering(session(subscription=subscription(theirs))) as http:
        found = await strp(monkeypatch, http).read_subscription("cs_1")
    assert (found.status, found.ends_at) == (ours, None)


@pytest.mark.parametrize(
    ("theirs", "ours"), [("open", "open"), ("expired", "ended"), ("complete", "open")]
)
async def test_stripe_checkout_that_has_no_subscription(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with answering(session(status=theirs)) as http:
        assert (await strp(monkeypatch, http).read_subscription("cs_1")).status == ours


@pytest.mark.parametrize(
    ("changes", "ours"),
    [
        ({"status": "open"}, "open"),
        ({"status": "expired"}, "ended"),
        ({"payment_status": "paid"}, "paid"),
    ],
)
async def test_stripe_payment_statuses(
    changes: dict[str, str], ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with answering(session(**changes)) as http:
        assert (await strp(monkeypatch, http).read_payment("cs_1")).status == ours


@pytest.mark.parametrize(("theirs", "ours"), [("void", "void"), ("uncollectible", "open")])
async def test_stripe_invoice_statuses(
    theirs: str, ours: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = {"id": "in_1", "total": 1, "currency": "usd", "status": theirs, "created": 0}
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"data": [item]}
                if request.url.path == "/v1/invoices"
                else session(subscription="sub_1"),
            )
        )
    ) as http:
        [invoice] = await strp(monkeypatch, http).list_invoices("cs_1")
    assert invoice.status == ours


async def test_stripe_checkout_without_a_payment_yet(monkeypatch: pytest.MonkeyPatch) -> None:
    async with answering(session(status="open")) as http:
        provider = strp(monkeypatch, http)
        assert await provider.list_invoices("cs_1") == []
        assert await provider.portal("cs_1", "https://app.example.com") is None
        with pytest.raises(PaymentFailed, match="no_subscription"):
            await provider.cancel_subscription("cs_1")
        with pytest.raises(PaymentFailed, match="no_payment_intent"):
            await provider.refund("cs_1", 1, "key")


async def test_stripe_webhook_for_a_subscription_made_elsewhere(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = json.dumps({"type": "customer.subscription.created", "data": {"object": {"id": "s"}}})
    monkeypatch.setattr("time.time", lambda: NOW)
    async with answering({"data": []}) as http:
        found = await strp(monkeypatch, http).check_webhook(body.encode(), signed(body, NOW))
    assert found is None


def signature(body: str, stamp: object) -> str:
    return hmac.new(b"whsec_test_secret", f"{stamp}.{body}".encode(), hashlib.sha256).hexdigest()


def signed(body: str, stamp: int) -> httpx.Headers:
    return httpx.Headers({"Stripe-Signature": f"t={stamp},v1={signature(body, stamp)}"})


BODY = json.dumps({"type": "invoice.paid", "data": {"object": {"id": "in_1"}}})


@pytest.mark.parametrize("age", [-300, 0, 300])
async def test_stripe_accepts_five_minutes(age: int, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    async with httpx.AsyncClient() as http:
        provider = strp(monkeypatch, http)
        assert await provider.check_webhook(BODY.encode(), signed(BODY, NOW - age)) is None


async def test_stripe_accepts_any_of_several_signatures(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    header = f"t={NOW},v1={'0' * 64},v1={signature(BODY, NOW)}"
    async with httpx.AsyncClient() as http:
        provider = strp(monkeypatch, http)
        headers = httpx.Headers({"Stripe-Signature": header})
        assert await provider.check_webhook(BODY.encode(), headers) is None


@pytest.mark.parametrize(
    "header",
    [
        f"t={NOW - 301},v1={signature(BODY, NOW - 301)}",
        f"t={NOW + 301},v1={signature(BODY, NOW + 301)}",
        f"v1={signature(BODY, '')}",
        f"t=soon,v1={signature(BODY, 'soon')}",
        f"t={NOW},v0={signature(BODY, NOW)}",
    ],
)
async def test_stripe_refuses_an_old_or_unusable_signature(
    header: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    async with httpx.AsyncClient() as http:
        with pytest.raises(WebhookSignatureError):
            await strp(monkeypatch, http).check_webhook(
                BODY.encode(), httpx.Headers({"Stripe-Signature": header})
            )


async def test_stripe_signed_webhook_that_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    async with httpx.AsyncClient() as http:
        with pytest.raises(WebhookBodyError):
            await strp(monkeypatch, http).check_webhook(b"{}", signed("{}", NOW))


@pytest.mark.parametrize(
    "kind", ["balance.available", "invoice.upcoming", "checkout.session.completed"]
)
async def test_stripe_event_about_an_object_without_an_id(
    kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    found = {"object": "balance"}
    if kind.startswith("checkout."):
        found = {"object": "checkout.session", "mode": "subscription"}
    body = json.dumps({"type": kind, "data": {"object": found}})
    monkeypatch.setattr("time.time", lambda: NOW)
    async with httpx.AsyncClient() as http:
        provider = strp(monkeypatch, http)
        if kind.startswith("checkout."):
            with pytest.raises(WebhookBodyError):
                await provider.check_webhook(body.encode(), signed(body, NOW))
        else:
            assert await provider.check_webhook(body.encode(), signed(body, NOW)) is None
            assert provider.payment_in_webhook(body.encode()) is None


def test_razorpay_declares_what_it_lacks() -> None:
    assert issubclass(razorpay.Razorpay, OneTimePayments)
    assert issubclass(razorpay.Razorpay, Refunds)
    assert not hasattr(razorpay.Razorpay, "portal")
    assert not hasattr(razorpay.Razorpay, "start_subscription_with_codes")
