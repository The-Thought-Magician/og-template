import asyncio
import base64
import hashlib
import hmac
import json
import os
import runpy
import time
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError, OperationalError

from app import refund
from app.config import Settings
from app.main import create_app
from app.models import Payment, Subscription, User
from app.platforms.payments import available
from app.platforms.payments import razorpay as razorpay_platform

SECRET = "whsec_test"
TEST_DATABASE_URL = os.environ["TEST_DATABASE_URL"]
KEY_ID = "rzp_test_key"
KEY_SECRET = "rzp_test_secret"
PLAN = "plan_pro"
SUB = "sub_1"
CURRENT_END = 1_900_000_000
ENDS_AT = "2030-03-17T17:46:40Z"
ENDED = ["cancelled", "completed", "expired"]
OPEN = ["created", "authenticated", "pending", "halted", "paused"]
AUTH = "Basic " + base64.b64encode(f"{KEY_ID}:{KEY_SECRET}".encode()).decode()


class FakeRazorpay:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str, Any]] = []
        self.subscriptions: dict[str, dict[str, Any]] = {}
        self.fault: str | None = None
        self.failure = 500
        self.no_end = False
        self.during: Callable[[], Awaitable[None]] | None = None

    def paths(self) -> list[str]:
        return [f"{method} {path}" for method, path, _ in self.sent]

    def add(self, status: str, subscription_id: str = SUB) -> None:
        self.subscriptions[subscription_id] = {
            "id": subscription_id,
            "status": status,
            "short_url": f"https://rzp.test/{subscription_id}",
            "current_end": None,
            "notes": {},
        }

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") != AUTH:
            return httpx.Response(401, json={"error": {"code": "UNAUTHORIZED_ACCESS"}})
        body = json.loads(request.content) if request.content else {}
        self.sent.append((request.method, request.url.path, body))
        if self.during:
            await self.during()
        if self.fault == "timeout":
            raise httpx.ReadTimeout("too slow", request=request)
        if self.fault == "garbled":
            return httpx.Response(200, content=b"<html>")
        if self.fault == "html":
            return httpx.Response(502, content=b"<html>")
        if self.fault == "http":
            error = {"code": "SERVER_ERROR", "description": f"{KEY_SECRET} for ada@example.com"}
            return httpx.Response(self.failure, json={"error": error})
        if request.url.path == "/v1/subscriptions":
            subscription_id = f"sub_{len(self.subscriptions) + 1}"
            self.add("created", subscription_id)
            self.subscriptions[subscription_id]["notes"] = body["notes"]
            return httpx.Response(200, json=self.subscriptions[subscription_id])
        parts = request.url.path.split("/")
        subscription = self.subscriptions[parts[3]]
        if parts[-1] == "cancel":
            subscription["current_end"] = None if self.no_end else CURRENT_END
        return httpx.Response(200, json=subscription)


HALTED = '{"event": "subscription.halted", "payload": {}}'
SIGNATURE_ERROR = "The webhook signature is not valid."
BODY_ERROR = "The webhook body is not valid."


def sign(body: str, secret: str = SECRET) -> str:
    return hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()


def webhook_body(event: str, subscription_id: str = SUB) -> str:
    entity = {"id": subscription_id, "status": "active"}
    return json.dumps({"event": event, "payload": {"subscription": {"entity": entity}}})


@pytest.fixture
def settings(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setenv("RAZORPAY_KEY_ID", KEY_ID)
    monkeypatch.setenv("RAZORPAY_KEY_SECRET", KEY_SECRET)
    monkeypatch.setenv("RAZORPAY_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("RAZORPAY_PLAN_ID", PLAN)
    return settings


@pytest.fixture
def razorpay(app: FastAPI) -> FakeRazorpay:
    fake = FakeRazorpay()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle), timeout=10)
    return fake


async def signup(client: AsyncClient) -> None:
    body = {"email": "ada@example.com", "password": "correct horse"}
    assert (await client.post("/api/auth/signup", json=body)).status_code == 201


async def change_user(app: FastAPI, **values: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(update(User).values(**values))


async def stored_user(app: FastAPI) -> User:
    async with app.state.sessions() as session:
        return (await session.scalars(select(User))).one()


async def subscribe(
    app: FastAPI, external_id: str = SUB, status: str = "open", provider: str = "razorpay"
) -> None:
    async with app.state.sessions.begin() as session:
        user = (await session.scalars(select(User))).one()
        session.add(
            Subscription(user_id=user.id, provider=provider, external_id=external_id, status=status)
        )


async def stored_subscriptions(app: FastAPI) -> dict[str, str]:
    async with app.state.sessions() as session:
        rows = await session.scalars(select(Subscription))
        return {row.external_id: row.status for row in rows}


async def deliver(
    client: AsyncClient, event: str = "subscription.activated", subscription_id: str = SUB
) -> Response:
    body = webhook_body(event, subscription_id)
    return await post_webhook(client, body, sign(body))


async def post_webhook(client: AsyncClient, body: str, signature: str) -> Response:
    return await client.post(
        "/api/billing/webhook", content=body, headers={"X-Razorpay-Signature": signature}
    )


async def test_checkout_creates_one_subscription(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)

    first = await client.post("/api/billing/checkout")
    second = await client.post("/api/billing/checkout")

    assert first.status_code == 200
    assert first.json() == second.json() == {"url": "https://rzp.test/sub_1"}
    assert razorpay.paths() == ["POST /v1/subscriptions", "GET /v1/subscriptions/sub_1"]
    _, _, body = razorpay.sent[0]
    user = await stored_user(app)
    assert body == {
        "plan_id": PLAN,
        "total_count": 120,
        "customer_notify": True,
        "notes": {"user_id": str(user.id)},
    }
    assert await stored_subscriptions(app) == {SUB: "open"}
    assert user.plan == "free"


async def test_concurrent_checkouts_create_one_subscription(
    client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    razorpay.during = lambda: asyncio.sleep(0.1)

    await asyncio.gather(client.post("/api/billing/checkout"), client.post("/api/billing/checkout"))

    assert razorpay.paths().count("POST /v1/subscriptions") == 1


async def test_checkout_refuses_a_pro_account(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await change_user(app, plan="pro")

    response = await client.post("/api/billing/checkout")

    assert response.status_code == 409
    assert response.json() == {"detail": "You are already on the pro plan."}
    assert razorpay.sent == []


async def test_checkout_refuses_a_subscriber_whose_webhook_is_late(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await subscribe(app)
    razorpay.add("active")

    response = await client.post("/api/billing/checkout")

    assert response.status_code == 409
    assert response.json() == {"detail": "You are already on the pro plan."}
    assert (await stored_user(app)).plan == "pro"
    assert razorpay.paths() == ["GET /v1/subscriptions/sub_1"]


@pytest.mark.parametrize("status", OPEN)
async def test_checkout_gives_the_open_subscription_again(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay, status: str
) -> None:
    await signup(client)
    await subscribe(app)
    razorpay.add(status)

    response = await client.post("/api/billing/checkout")

    assert response.json() == {"url": "https://rzp.test/sub_1"}
    assert razorpay.paths() == ["GET /v1/subscriptions/sub_1"]
    assert await stored_subscriptions(app) == {SUB: "open"}


@pytest.mark.parametrize("status", ENDED)
async def test_checkout_starts_again_after_an_ended_subscription(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay, status: str
) -> None:
    await signup(client)
    await subscribe(app)
    razorpay.add(status)

    response = await client.post("/api/billing/checkout")

    assert response.json() == {"url": "https://rzp.test/sub_2"}
    assert razorpay.paths() == ["GET /v1/subscriptions/sub_1", "POST /v1/subscriptions"]
    assert await stored_subscriptions(app) == {SUB: "ended", "sub_2": "open"}


async def test_cancel_keeps_pro_until_the_period_ends(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await change_user(app, plan="pro")
    await subscribe(app, status="active")
    razorpay.add("active")

    response = await client.post("/api/billing/cancel")

    assert response.status_code == 200
    assert response.json() == {"ends_at": ENDS_AT}
    assert razorpay.sent[-1] == (
        "POST",
        "/v1/subscriptions/sub_1/cancel",
        {"cancel_at_cycle_end": True},
    )
    assert (await stored_user(app)).plan == "pro"


@pytest.mark.parametrize("state", ["no subscription", "free plan"])
async def test_cancel_needs_a_pro_subscription(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay, state: str
) -> None:
    await signup(client)
    if state == "free plan":
        await subscribe(app)

    response = await client.post("/api/billing/cancel")

    assert response.status_code == 409
    assert response.json() == {"detail": "There is no active subscription."}
    assert razorpay.sent == []


async def test_cancel_without_an_end_time_is_a_failure(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await change_user(app, plan="pro")
    await subscribe(app, status="active")
    razorpay.add("active")
    razorpay.no_end = True

    response = await client.post("/api/billing/cancel")

    assert response.status_code == 502
    assert response.json() == {"detail": "The payment service did not answer. Try again."}


@pytest.mark.parametrize("path", ["checkout", "cancel"])
async def test_billing_needs_an_account(client: AsyncClient, path: str) -> None:
    assert (await client.post(f"/api/billing/{path}")).status_code == 401


@pytest.mark.parametrize("path", ["checkout", "cancel", "webhook"])
async def test_payments_not_set_up(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    await signup(client)
    monkeypatch.delenv("RAZORPAY_PLAN_ID")

    response = await client.post(f"/api/billing/{path}")

    assert response.status_code == 503
    assert response.json() == {"detail": "Payments are not set up yet."}


@pytest.mark.parametrize("path", ["checkout", "cancel", "webhook"])
@pytest.mark.parametrize("mode", ["http", "timeout", "garbled", "html"])
async def test_razorpay_failure(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay, path: str, mode: str
) -> None:
    await signup(client)
    if path != "checkout":
        await change_user(app, plan="pro")
        await subscribe(app, status="active")
        razorpay.add("active")
    razorpay.fault = mode

    if path == "webhook":
        response = await deliver(client)
    else:
        response = await client.post(f"/api/billing/{path}")

    assert response.status_code == 502
    assert response.json() == {"detail": "The payment service did not answer. Try again."}


async def test_razorpay_failure_is_logged_without_private_data(
    client: AsyncClient, razorpay: FakeRazorpay, caplog: pytest.LogCaptureFixture
) -> None:
    await signup(client)
    razorpay.fault = "http"
    razorpay.failure = 400

    await client.post("/api/billing/checkout")

    logged = [r for r in caplog.records if r.name == "app.billing"]
    assert [(r.levelname, r.getMessage()) for r in logged] == [
        ("ERROR", "Razorpay failed: http_status=400 code=SERVER_ERROR")
    ]
    assert KEY_SECRET not in caplog.text
    assert "ada@example.com" not in caplog.text


async def test_failure_without_a_json_code_is_logged_without_one(
    client: AsyncClient, razorpay: FakeRazorpay, caplog: pytest.LogCaptureFixture
) -> None:
    await signup(client)
    razorpay.fault = "html"

    await client.post("/api/billing/checkout")

    assert "Razorpay failed: http_status=502 code=None" in caplog.text


async def test_checkout_failure_keeps_nothing_half_done(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    razorpay.fault = "http"

    assert (await client.post("/api/billing/checkout")).status_code == 502
    assert await stored_subscriptions(app) == {}


@pytest.mark.parametrize(
    "event",
    [
        "subscription.activated",
        "subscription.charged",
        "subscription.cancelled",
        "subscription.completed",
        "subscription.halted",
    ],
)
async def test_webhook_reads_the_status_from_razorpay(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay, event: str
) -> None:
    await signup(client)
    await subscribe(app)
    razorpay.add("active")

    response = await deliver(client, event)

    assert response.status_code == 204
    assert (await stored_user(app)).plan == "pro"
    assert razorpay.paths() == ["GET /v1/subscriptions/sub_1"]


@pytest.mark.parametrize(
    ("status", "plan"),
    [("active", "pro"), ("halted", "free"), ("cancelled", "free"), ("pending", "free")],
)
async def test_only_an_active_subscription_is_pro(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay, status: str, plan: str
) -> None:
    await signup(client)
    await change_user(app, plan="pro")
    await subscribe(app, status="active")
    razorpay.add(status)

    await deliver(client)

    assert (await stored_user(app)).plan == plan


async def test_repeated_and_late_events_are_harmless(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await subscribe(app)
    razorpay.add("active")

    for _ in range(2):
        assert (await deliver(client, "subscription.activated")).status_code == 204
        assert (await stored_user(app)).plan == "pro"

    razorpay.subscriptions[SUB]["status"] = "cancelled"
    await deliver(client, "subscription.activated")
    assert (await stored_user(app)).plan == "free"


async def test_event_for_an_old_subscription_leaves_the_plan_alone(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await change_user(app, plan="pro")
    await subscribe(app, SUB, "ended")
    await subscribe(app, "sub_2", "active")
    razorpay.add("cancelled", SUB)

    response = await deliver(client, "subscription.cancelled", SUB)

    assert response.status_code == 204
    assert (await stored_user(app)).plan == "pro"
    assert razorpay.sent == []


async def test_webhook_locks_the_user_while_asking_razorpay(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await subscribe(app)
    razorpay.add("active")
    blocked: list[bool] = []

    async def try_to_lock() -> None:
        async with app.state.sessions() as session:
            try:
                await session.execute(select(User).with_for_update(nowait=True))
                blocked.append(False)
            except OperationalError:
                blocked.append(True)

    razorpay.during = try_to_lock

    await deliver(client)

    assert blocked == [True]


async def test_webhook_ignores_other_events_and_unknown_subscriptions(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    body = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {}}}})

    other = await post_webhook(client, body, sign(body))
    unknown = await deliver(client, "subscription.activated", "sub_unknown")

    assert other.status_code == unknown.status_code == 204
    assert razorpay.sent == []
    assert (await stored_user(app)).plan == "free"


@pytest.mark.parametrize(
    ("body", "signature", "detail"),
    [
        (
            webhook_body("subscription.activated"),
            sign(webhook_body("subscription.activated"), "whsec_wrong").encode(),
            SIGNATURE_ERROR,
        ),
        (webhook_body("subscription.activated"), "sig\u00e9".encode(), SIGNATURE_ERROR),
        (webhook_body("subscription.activated"), None, SIGNATURE_ERROR),
        ("not json", sign("not json").encode(), BODY_ERROR),
        ("{}", sign("{}").encode(), BODY_ERROR),
        (HALTED, sign(HALTED).encode(), BODY_ERROR),
    ],
)
async def test_webhook_refuses_a_bad_request(
    client: AsyncClient,
    razorpay: FakeRazorpay,
    body: str,
    signature: bytes | None,
    detail: str,
) -> None:
    headers = [] if signature is None else [(b"X-Razorpay-Signature", signature)]

    response = await client.post("/api/billing/webhook", content=body, headers=headers)

    assert response.status_code == 400
    assert response.json() == {"detail": detail}
    assert razorpay.sent == []


STRIPE_SESSION = "cs_1"


class FakeStripe:
    def __init__(self) -> None:
        self.sent: list[tuple[str, str]] = []
        self.status = "open"
        self.subscription: str | None = None
        self.payment_status = "unpaid"
        self.customer: str | None = None
        self.unpaid: set[str] = set()
        self.invoice_url: str | None = None
        self.refund_status = "succeeded"
        self.keys: list[str] = []
        self.forms: list[dict[str, str]] = []
        self.during: Callable[[], Awaitable[None]] | None = None

    def pay(self, status: str = "active") -> None:
        self.status = "complete"
        self.payment_status = "paid"
        self.customer = "cus_1"
        self.subscription = status

    def session(self, expand: bool) -> dict[str, Any]:
        subscription: object = None
        if self.subscription:
            subscription = self.subscription_body() if expand else "sub_stripe"
        return {
            "id": STRIPE_SESSION,
            "status": self.status,
            "url": "https://stripe.test/pay" if self.status == "open" else None,
            "payment_status": self.payment_status,
            "customer": self.customer,
            "payment_intent": "pi_1" if self.payment_status == "paid" else None,
            "subscription": subscription,
        }

    def subscription_body(self) -> dict[str, Any]:
        return {
            "id": "sub_stripe",
            "status": self.subscription,
            "cancel_at_period_end": False,
            "items": {"data": [{"current_period_end": CURRENT_END}]},
            "latest_invoice": {"hosted_invoice_url": self.invoice_url},
        }

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.sent.append((request.method, request.url.path))
        if "Idempotency-Key" in request.headers:
            self.keys.append(request.headers["Idempotency-Key"])
        if request.content:
            self.forms.append(dict(parse_qsl(request.content.decode())))
        if self.during:
            await self.during()
        path = request.url.path.removeprefix("/v1")
        if path == "/checkout/sessions" and request.method == "POST":
            return httpx.Response(
                200, json={"id": STRIPE_SESSION, "url": "https://stripe.test/pay"}
            )
        if path == "/checkout/sessions":
            return httpx.Response(200, json={"data": [self.session(False)]})
        if path.startswith("/checkout/sessions/"):
            found = self.session("expand[]" in request.url.params)
            if path.rsplit("/", 1)[1] in self.unpaid:
                found["customer"] = None
            return httpx.Response(200, json=found)
        if path.startswith("/subscriptions/"):
            return httpx.Response(200, json=self.subscription_body())
        if path == "/refunds":
            return httpx.Response(200, json={"status": self.refund_status})
        if path == "/billing_portal/sessions":
            return httpx.Response(200, json={"url": "https://stripe.test/portal"})
        invoice = {"id": "in_1", "total": 500, "currency": "usd", "status": "open", "created": 0}
        return httpx.Response(200, json={"data": [invoice]})


@pytest.fixture
def stripe(app: FastAPI, settings: Settings, monkeypatch: pytest.MonkeyPatch) -> FakeStripe:
    """Stripe takes the new checkouts. Razorpay stays set up."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "test-secret-key")
    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("STRIPE_PRICE_ID", "price_1")
    settings.payments_provider = "stripe"
    fake = FakeStripe()
    app.state.http = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    return fake


async def stripe_event(client: AsyncClient, kind: str, found: dict[str, str]) -> Response:
    body = json.dumps({"type": kind, "data": {"object": found}})
    stamp = int(time.time())
    header = f"t={stamp},v1={sign(f'{stamp}.{body}')}"
    return await client.post(
        "/api/billing/webhook/stripe", content=body, headers={"Stripe-Signature": header}
    )


async def stripe_updated(client: AsyncClient) -> Response:
    return await stripe_event(client, "customer.subscription.updated", {"id": "sub_stripe"})


async def test_stripe_subscription_from_checkout_to_the_end(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)

    first = await client.post("/api/billing/checkout")
    second = await client.post("/api/billing/checkout")

    assert first.json() == second.json() == {"url": "https://stripe.test/pay"}
    assert stripe.forms[0]["allow_promotion_codes"] == "true"
    assert stripe.forms[0]["success_url"] == "http://localhost:3000/account"
    assert await stored_subscriptions(app) == {STRIPE_SESSION: "open"}

    stripe.pay()
    assert (await stripe_updated(client)).status_code == 204
    assert (await stored_user(app)).plan == "pro"

    cancelled = await client.post("/api/billing/cancel")
    assert cancelled.json() == {"ends_at": ENDS_AT}
    assert (await stored_user(app)).plan == "pro"

    stripe.pay("canceled")
    await stripe_updated(client)
    assert (await stored_user(app)).plan == "free"
    assert await stored_subscriptions(app) == {STRIPE_SESSION: "ended"}


async def test_an_expired_stripe_checkout_can_be_started_again(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    await subscribe(app, "cs_old", provider="stripe")
    stripe.status = "expired"

    response = await client.post("/api/billing/checkout")

    assert response.status_code == 200
    assert await stored_subscriptions(app) == {"cs_old": "ended", STRIPE_SESSION: "open"}


@pytest.mark.parametrize(
    ("invoice_url", "status", "answer"),
    [
        ("https://stripe.test/inv", 200, {"url": "https://stripe.test/inv"}),
        (None, 409, {"detail": "Your subscription is waiting for a payment."}),
    ],
)
async def test_a_subscription_that_is_past_due_is_not_bought_twice(
    app: FastAPI,
    client: AsyncClient,
    stripe: FakeStripe,
    invoice_url: str | None,
    status: int,
    answer: dict[str, str],
) -> None:
    await signup(client)
    await subscribe(app, STRIPE_SESSION, provider="stripe")
    stripe.pay("past_due")
    stripe.invoice_url = invoice_url

    response = await client.post("/api/billing/checkout")

    assert (response.status_code, response.json()) == (status, answer)
    assert ("POST", "/v1/checkout/sessions") not in stripe.sent


async def test_changing_the_setting_keeps_an_old_subscription_on_its_platform(
    app: FastAPI, client: AsyncClient, settings: Settings, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await subscribe(app)
    razorpay.add("created")
    settings.payments_provider = "stripe"

    again = await client.post("/api/billing/checkout")
    razorpay.add("active")
    webhook = await client.post(
        "/api/billing/webhook/razorpay",
        content=webhook_body("subscription.activated"),
        headers={"X-Razorpay-Signature": sign(webhook_body("subscription.activated"))},
    )

    assert again.json() == {"url": "https://rzp.test/sub_1"}
    assert webhook.status_code == 204
    assert (await stored_user(app)).plan == "pro"
    assert (await client.post("/api/billing/cancel")).json() == {"ends_at": ENDS_AT}


async def test_an_account_has_one_subscription_that_has_not_ended(
    app: FastAPI, client: AsyncClient
) -> None:
    await signup(client)
    await subscribe(app, "a", "ended")
    await subscribe(app, "b", "ended")
    await subscribe(app, "c", "active")

    with pytest.raises(IntegrityError):
        await subscribe(app, "d", "open")


@pytest.mark.parametrize("path", ["webhook/stripe", "cancel", "checkout"])
async def test_a_platform_whose_settings_were_removed(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay, path: str
) -> None:
    await signup(client)
    await change_user(app, plan="pro" if path == "cancel" else "free")
    await subscribe(app, STRIPE_SESSION, provider="stripe")

    response = await client.post(f"/api/billing/{path}")

    assert response.status_code == 503
    assert response.json() == {"detail": "Payments are not set up yet."}
    assert razorpay.sent == []


async def test_a_webhook_for_an_unknown_platform(client: AsyncClient) -> None:
    assert (await client.post("/api/billing/webhook/nope")).status_code == 404


@pytest.mark.parametrize(
    ("path", "status"),
    [
        ("webhook", 400),
        ("webhook/razorpay", 400),
        ("webhook/stripe", 503),
        ("webhook/nope", 403),
        ("checkout", 403),
    ],
)
async def test_only_the_webhooks_accept_another_origin(
    client: AsyncClient, razorpay: FakeRazorpay, path: str, status: int
) -> None:
    response = await client.post(
        f"/api/billing/{path}", headers={"Origin": "https://api.razorpay.example"}
    )
    assert response.status_code == status


async def test_an_unknown_chosen_platform_stops_the_start(settings: Settings) -> None:
    with pytest.raises(ValueError, match="no payments platform called 'nope'"):
        create_app(settings.model_copy(update={"payments_provider": "nope"}))


async def test_a_chosen_platform_without_settings_stops_the_start(settings: Settings) -> None:
    with pytest.raises(ValueError, match="Set these payments settings: STRIPE_"):
        create_app(settings.model_copy(update={"payments_provider": "stripe"}))


@pytest.fixture
def selling(settings: Settings) -> None:
    settings.pay_product = "Report pack"
    settings.pay_amount = 1000
    settings.pay_currency = "INR"


async def stored_payment(app: FastAPI) -> Payment:
    async with app.state.sessions() as session:
        return (await session.scalars(select(Payment))).one()


@pytest.mark.parametrize("missing", ["pay_product", "pay_amount", "pay_currency"])
async def test_paying_needs_a_product(
    client: AsyncClient, settings: Settings, selling: None, razorpay: FakeRazorpay, missing: str
) -> None:
    await signup(client)
    setattr(settings, missing, None)

    response = await client.post("/api/billing/pay")

    assert response.status_code == 503
    assert response.json() == {"detail": "One-time payments are not set up yet."}
    assert razorpay.sent == []


@pytest.mark.parametrize(
    ("kind", "found", "status"),
    [
        ("checkout.session.completed", "complete", "paid"),
        ("checkout.session.async_payment_succeeded", "complete", "paid"),
        ("checkout.session.expired", "expired", "ended"),
    ],
)
async def test_a_one_time_payment_is_read_from_the_platform(
    app: FastAPI,
    client: AsyncClient,
    selling: None,
    stripe: FakeStripe,
    kind: str,
    found: str,
    status: str,
) -> None:
    await signup(client)

    # An amount from the browser changes nothing.
    response = await client.post("/api/billing/pay", json={"amount": 1})

    assert response.json() == {"url": "https://stripe.test/pay"}
    assert stripe.forms[0]["line_items[0][price_data][unit_amount]"] == "1000"
    row = await stored_payment(app)
    assert (row.provider, row.external_id, row.amount, row.currency, row.status) == (
        "stripe",
        STRIPE_SESSION,
        1000,
        "INR",
        "open",
    )
    assert stripe.keys == [str(row.id)]

    stripe.status = found
    stripe.payment_status = "paid" if status == "paid" else "unpaid"
    webhook = await stripe_event(client, kind, {"id": STRIPE_SESSION, "mode": "payment"})

    assert webhook.status_code == 204
    assert (await stored_payment(app)).status == status
    assert (await stored_user(app)).plan == "free"


@pytest.mark.parametrize(
    ("kind", "found"),
    [
        ("checkout.session.completed", {"id": "cs_unknown", "mode": "payment"}),
        ("checkout.session.completed", {"id": "cs_unknown", "mode": "subscription"}),
        ("invoice.paid", {"id": "in_1"}),
    ],
)
async def test_a_stripe_event_about_nothing_we_have(
    client: AsyncClient, stripe: FakeStripe, kind: str, found: dict[str, str]
) -> None:
    assert (await stripe_event(client, kind, found)).status_code == 204
    assert stripe.sent == []


class Bare:
    """A platform with only the required part."""

    async def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> None:
        return None


@pytest.fixture
def bare(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(razorpay_platform, "connect", lambda _: Bare())


@pytest.mark.parametrize(
    ("method", "path", "detail"),
    [
        ("POST", "pay", "This payment service does not take one-time payments."),
        ("GET", "invoices", "This payment service has no invoices."),
        ("POST", "portal", "This payment service has no page to manage payment."),
    ],
)
async def test_a_part_the_platform_does_not_have(
    client: AsyncClient, selling: None, bare: None, method: str, path: str, detail: str
) -> None:
    await signup(client)

    response = await client.request(method, f"/api/billing/{path}")

    assert (response.status_code, response.json()) == (501, {"detail": detail})


@pytest.mark.parametrize(("method", "path"), [("GET", "invoices"), ("POST", "portal")])
async def test_parts_when_payments_are_off(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, method: str, path: str
) -> None:
    await signup(client)
    monkeypatch.delenv("RAZORPAY_PLAN_ID")

    assert (await client.request(method, f"/api/billing/{path}")).status_code == 503


@pytest.mark.parametrize(
    ("method", "path"), [("GET", "invoices"), ("POST", "portal"), ("POST", "pay")]
)
async def test_the_new_routes_need_an_account(client: AsyncClient, method: str, path: str) -> None:
    assert (await client.request(method, f"/api/billing/{path}")).status_code == 401


async def test_invoices_of_every_subscription_are_listed(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    assert (await client.get("/api/billing/invoices")).json() == []
    await subscribe(app, STRIPE_SESSION, provider="stripe")
    stripe.pay()

    response = await client.get("/api/billing/invoices")

    assert response.json() == [
        {
            "id": "in_1",
            "amount": 500,
            "currency": "USD",
            "status": "open",
            "created_at": "1970-01-01T00:00:00Z",
            "url": None,
        }
    ]


async def test_invoices_skip_a_platform_that_has_none(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe, bare: None
) -> None:
    await signup(client)
    await subscribe(app, "sub_old", "ended")
    await subscribe(app, STRIPE_SESSION, provider="stripe")
    stripe.pay()

    response = await client.get("/api/billing/invoices")

    assert [item["id"] for item in response.json()] == ["in_1"]


async def test_the_portal_of_the_subscription(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    none_yet = await client.post("/api/billing/portal")
    await subscribe(app, STRIPE_SESSION, provider="stripe")
    unpaid = await client.post("/api/billing/portal")
    stripe.pay()

    opened = await client.post("/api/billing/portal")

    assert none_yet.status_code == unpaid.status_code == 409
    assert unpaid.json() == {"detail": "There is no billing account yet."}
    assert opened.json() == {"url": "https://stripe.test/portal"}
    assert stripe.forms == [{"customer": "cus_1", "return_url": "http://localhost:3000/account"}]


async def test_the_portal_is_found_behind_a_platform_without_one(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    await subscribe(app, STRIPE_SESSION, "ended", provider="stripe")
    await subscribe(app, "sub_newer")
    stripe.pay()

    response = await client.post("/api/billing/portal")

    assert response.json() == {"url": "https://stripe.test/portal"}


async def test_the_portal_looks_past_a_checkout_that_was_never_paid(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    await subscribe(app, "cs_paid", "ended", provider="stripe")
    await subscribe(app, "cs_abandoned", provider="stripe")
    stripe.pay()
    stripe.unpaid = {"cs_abandoned"}

    response = await client.post("/api/billing/portal")

    assert response.json() == {"url": "https://stripe.test/portal"}


async def test_a_webhook_to_a_platform_without_one_time_payments(
    client: AsyncClient, bare: None
) -> None:
    assert (await client.post("/api/billing/webhook/razorpay")).status_code == 204


async def test_a_subscription_of_a_platform_that_was_removed(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await subscribe(app, provider="gone")

    assert (await client.post("/api/billing/checkout")).status_code == 503


async def test_config_names_the_parts_that_exist(client: AsyncClient) -> None:
    config = (await client.get("/api/config")).json()
    assert (config["payments"], config["invoices"], config["portal"]) == (True, True, False)


async def test_config_counts_every_set_up_platform(
    client: AsyncClient, stripe: FakeStripe, settings: Settings
) -> None:
    settings.payments_provider = None
    assert (await client.get("/api/config")).json()["portal"] is True


@pytest.fixture
async def bought(
    app: FastAPI,
    client: AsyncClient,
    selling: None,
    stripe: FakeStripe,
    monkeypatch: pytest.MonkeyPatch,
) -> str:
    """A paid one-time payment. Returns its id, as the owner would give it."""
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    await signup(client)
    await client.post("/api/billing/pay")
    stripe.status = "complete"
    stripe.payment_status = "paid"
    stripe.sent.clear()
    stripe.keys.clear()
    real = httpx.AsyncClient
    monkeypatch.setattr(
        refund.httpx,
        "AsyncClient",
        lambda **_: real(transport=httpx.MockTransport(stripe.handle)),
    )
    return str((await stored_payment(app)).id)


async def refunded(app: FastAPI) -> int:
    return (await stored_payment(app)).refunded_amount


async def test_refunds_never_give_back_more_than_was_paid(
    app: FastAPI, bought: str, stripe: FakeStripe, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await refund.run([bought, "300"]) == 0
    assert await refund.run([bought, "800"]) == 1
    assert await refund.run([bought, "0"]) == 1
    assert await refund.run([bought]) == 0
    assert await refund.run([bought]) == 1

    assert await refunded(app) == 1000
    assert [form["amount"] for form in stripe.forms[1:]] == ["300", "700"]
    assert stripe.keys == [f"refund-{bought}-0", f"refund-{bought}-300"]
    output = capsys.readouterr()
    assert "Refunded 700 INR" in output.out
    assert "Only 700 INR is left to refund" in output.err


async def test_two_refunds_at_once_refund_once(
    app: FastAPI, bought: str, stripe: FakeStripe
) -> None:
    stripe.during = lambda: asyncio.sleep(0.1)

    codes = await asyncio.gather(refund.run([bought, "300"]), refund.run([bought, "300"]))

    assert sorted(codes) == [0, 1]
    assert await refunded(app) == 300
    assert stripe.sent.count(("POST", "/v1/refunds")) == 1


async def test_a_refund_that_fails_is_not_recorded(
    app: FastAPI, bought: str, stripe: FakeStripe, capsys: pytest.CaptureFixture[str]
) -> None:
    stripe.refund_status = "failed"

    assert await refund.run([bought]) == 1

    assert await refunded(app) == 0
    assert "Stripe failed: http_status=None code=refund_failed" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("unpaid", "This payment is not paid."),
        ("unset", "Refunds through stripe are not set up."),
    ],
)
async def test_a_payment_that_cannot_be_refunded(
    bought: str,
    stripe: FakeStripe,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    change: str,
    message: str,
) -> None:
    if change == "unpaid":
        stripe.payment_status = "unpaid"
    else:
        monkeypatch.delenv("STRIPE_PRICE_ID")

    assert await refund.run([bought]) == 1
    assert message in capsys.readouterr().err
    assert ("POST", "/v1/refunds") not in stripe.sent


@pytest.mark.parametrize(
    ("args", "code", "message"),
    [
        ([], 2, "Usage:"),
        (["not-an-id"], 2, "Usage:"),
        (["00000000-0000-4000-8000-000000000000", "ten"], 2, "Usage:"),
        (["00000000-0000-4000-8000-000000000000"], 1, "There is no payment with that id."),
    ],
)
async def test_refund_command_refuses_bad_arguments(
    app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: list[str],
    code: int,
    message: str,
) -> None:
    monkeypatch.setenv("DATABASE_URL", TEST_DATABASE_URL)
    assert await refund.run(args) == code
    assert message in capsys.readouterr().err


@pytest.mark.filterwarnings("ignore::RuntimeWarning")
def test_refund_runs_as_a_command(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["refund"])
    with pytest.raises(SystemExit) as caught:
        runpy.run_module("app.refund", run_name="__main__")
    assert caught.value.code == 2


async def test_the_developers_env_file_does_not_reach_the_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ("KEY_ID", "KEY_SECRET", "WEBHOOK_SECRET", "PLAN_ID")
    (tmp_path / ".env").write_text("".join(f"RAZORPAY_{name}=real\n" for name in names))
    monkeypatch.chdir(tmp_path)
    for name in names:
        monkeypatch.delenv(f"RAZORPAY_{name}", raising=False)
    async with httpx.AsyncClient() as http:
        assert available("razorpay", http) is None
