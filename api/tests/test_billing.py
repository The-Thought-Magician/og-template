import asyncio
import hashlib
import hmac
import json
import time
from collections.abc import Awaitable, Callable, Mapping
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError
from stripe import HTTPClient

from app.config import Settings
from app.models import User

SECRET = "whsec_test"
PRICE = "price_pro"
CUSTOMER = "cus_1"


class FakeStripe(HTTPClient):
    name = "fake"

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[tuple[str, str, dict[str, list[str]], Mapping[str, str]]] = []
        self.subscriptions: list[dict[str, str]] = []
        self.down = False
        self.failure = 500
        self.during: Callable[[], Awaitable[None]] | None = None

    def paths(self) -> list[str]:
        return [path for _, path, _, _ in self.sent]

    def subscribe(self, status: str, price: str = PRICE) -> None:
        number = len(self.subscriptions)
        self.subscriptions.append(
            {"id": f"sub_{number}", "object": "subscription", "status": status, "price": price}
        )

    async def request_async(
        self, method: str, url: str, headers: Mapping[str, str], post_data: str | None = None
    ) -> tuple[bytes, int, Mapping[str, str]]:
        parts = urlsplit(url)
        params = parse_qs(parts.query if method == "get" else post_data or "")
        self.sent.append((method, parts.path, params, headers))
        if self.during:
            await self.during()
        if self.down:
            error = {
                "type": "invalid_request_error",
                "code": "resource_missing",
                "message": "ada@example.com is down",
            }
            return self.answer({"error": error}, self.failure, {"request-id": "req_1"})
        if parts.path == "/v1/customers":
            return self.answer({"id": CUSTOMER, "object": "customer"})
        if parts.path == "/v1/checkout/sessions":
            return self.answer({"object": "checkout.session", "url": "https://stripe.test/pay"})
        if parts.path == "/v1/billing_portal/sessions":
            return self.answer(
                {"object": "billing_portal.session", "url": "https://stripe.test/portal"}
            )
        assert parts.path == "/v1/subscriptions"
        found = [s for s in self.subscriptions if s["price"] == params["price"][0]]
        after = params.get("starting_after")
        start = 0 if after is None else [s["id"] for s in found].index(after[0]) + 1
        # One per page, so that every longer list has to be paged through.
        page = found[start : start + 1]
        return self.answer(
            {
                "object": "list",
                "url": "/v1/subscriptions",
                "data": page,
                "has_more": start + 1 < len(found),
            }
        )

    def answer(
        self, body: dict[str, Any], status: int = 200, headers: dict[str, str] | None = None
    ) -> tuple[bytes, int, dict[str, str]]:
        return json.dumps(body).encode(), status, headers or {}

    def sleep_async(self, secs: float) -> Awaitable[None]:
        return asyncio.sleep(0)


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.stripe_secret_key = "sk_test"
    settings.stripe_webhook_secret = SECRET
    settings.stripe_price_id = PRICE
    return settings


@pytest.fixture
def stripe(app: FastAPI) -> FakeStripe:
    app.state.stripe_http = FakeStripe()
    return app.state.stripe_http


async def signup(client: AsyncClient) -> None:
    body = {"email": "ada@example.com", "password": "correct horse"}
    assert (await client.post("/api/auth/signup", json=body)).status_code == 201


async def change_user(app: FastAPI, **values: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(update(User).values(**values))


async def stored_user(app: FastAPI) -> User:
    async with app.state.sessions() as session:
        return (await session.scalars(select(User))).one()


async def deliver(
    client: AsyncClient,
    kind: str = "customer.subscription.updated",
    customer: str | None = CUSTOMER,
    status: str = "active",
    secret: str = SECRET,
    payload: str | None = None,
) -> Response:
    if payload is None:
        payload = json.dumps(
            {
                "id": "evt_1",
                "object": "event",
                "type": kind,
                "data": {"object": {"customer": customer, "status": status}},
            }
        )
    stamp = int(time.time())
    signature = hmac.new(secret.encode(), f"{stamp}.{payload}".encode(), hashlib.sha256)
    return await client.post(
        "/api/billing/webhook",
        content=payload,
        headers={
            "Stripe-Signature": f"t={stamp},v1={signature.hexdigest()}",
            "Origin": "https://stripe.com",
        },
    )


async def test_checkout_creates_the_customer_once(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)

    first = await client.post("/api/billing/checkout")
    second = await client.post("/api/billing/checkout")

    assert first.status_code == 200
    assert first.json() == second.json() == {"url": "https://stripe.test/pay"}
    assert stripe.paths() == [
        "/v1/customers",
        "/v1/checkout/sessions",
        "/v1/subscriptions",
        "/v1/checkout/sessions",
    ]
    user = await stored_user(app)
    assert user.stripe_customer_id == CUSTOMER
    _, _, customer, headers = stripe.sent[0]
    assert customer == {"email": ["ada@example.com"]}
    assert headers["Idempotency-Key"] == f"customer-{user.id}"
    assert stripe.sent[-1][2] == {
        "mode": ["subscription"],
        "customer": [CUSTOMER],
        "line_items[0][price]": [PRICE],
        "line_items[0][quantity]": ["1"],
        "success_url": ["http://localhost:3000/account?checkout=success"],
        "cancel_url": ["http://localhost:3000/account"],
    }
    assert user.plan == "free"


async def test_concurrent_checkouts_create_one_customer(
    client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    stripe.during = lambda: asyncio.sleep(0.1)

    await asyncio.gather(client.post("/api/billing/checkout"), client.post("/api/billing/checkout"))

    assert stripe.paths().count("/v1/customers") == 1


async def test_checkout_refuses_a_pro_account(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    await change_user(app, plan="pro")

    response = await client.post("/api/billing/checkout")

    assert response.status_code == 409
    assert response.json() == {"detail": "You are already on the pro plan."}
    assert stripe.sent == []


async def test_checkout_refuses_a_subscriber_whose_webhook_is_late(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    await change_user(app, stripe_customer_id=CUSTOMER)
    stripe.subscribe("active")

    response = await client.post("/api/billing/checkout")

    assert response.status_code == 409
    assert response.json() == {"detail": "You are already on the pro plan."}
    assert (await stored_user(app)).plan == "pro"
    assert stripe.paths() == ["/v1/subscriptions"]


async def test_portal_opens_for_a_customer(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    refused = await client.post("/api/billing/portal")
    assert refused.status_code == 409
    assert refused.json() == {"detail": "There is no billing account yet."}
    await change_user(app, stripe_customer_id=CUSTOMER)

    response = await client.post("/api/billing/portal")

    assert response.json() == {"url": "https://stripe.test/portal"}
    assert stripe.sent[0][2] == {
        "customer": [CUSTOMER],
        "return_url": ["http://localhost:3000/account"],
    }


@pytest.mark.parametrize("path", ["checkout", "portal"])
async def test_billing_needs_an_account(client: AsyncClient, path: str) -> None:
    assert (await client.post(f"/api/billing/{path}")).status_code == 401


@pytest.mark.parametrize("path", ["checkout", "portal", "webhook"])
async def test_payments_not_set_up(client: AsyncClient, settings: Settings, path: str) -> None:
    await signup(client)
    settings.stripe_price_id = None

    response = await client.post(f"/api/billing/{path}")

    assert response.status_code == 503
    assert response.json() == {"detail": "Payments are not set up yet."}


@pytest.mark.parametrize("path", ["checkout", "portal", "webhook"])
async def test_stripe_failure(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe, path: str
) -> None:
    await signup(client)
    if path != "checkout":
        await change_user(app, stripe_customer_id=CUSTOMER)
    stripe.down = True

    if path == "webhook":
        response = await deliver(client)
    else:
        response = await client.post(f"/api/billing/{path}")

    assert response.status_code == 502
    assert response.json() == {"detail": "The payment service did not answer. Try again."}


async def test_stripe_failure_is_logged_without_private_data(
    client: AsyncClient, stripe: FakeStripe, caplog: pytest.LogCaptureFixture
) -> None:
    await signup(client)
    stripe.down = True
    stripe.failure = 400

    await client.post("/api/billing/checkout")

    logged = [r for r in caplog.records if r.name == "app.billing"]
    assert [(r.levelname, r.getMessage()) for r in logged] == [
        (
            "ERROR",
            "Stripe failed: InvalidRequestError http_status=400 "
            "code=resource_missing request_id=req_1",
        )
    ]
    assert "sk_test" not in caplog.text
    assert "ada@example.com" not in logged[0].getMessage()


async def test_checkout_failure_keeps_the_customer(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)

    async def fail_after_customer() -> None:
        stripe.down = stripe.paths()[-1] == "/v1/checkout/sessions"

    stripe.during = fail_after_customer

    assert (await client.post("/api/billing/checkout")).status_code == 502
    assert (await stored_user(app)).stripe_customer_id == CUSTOMER


@pytest.mark.parametrize(
    "kind",
    [
        "checkout.session.completed",
        "customer.subscription.created",
        "customer.subscription.updated",
        "customer.subscription.deleted",
    ],
)
async def test_webhook_reads_the_plan_from_stripe(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe, kind: str
) -> None:
    await signup(client)
    await change_user(app, stripe_customer_id=CUSTOMER)
    stripe.subscribe("canceled")
    stripe.subscribe("trialing")

    response = await deliver(client, kind)

    assert response.status_code == 204
    assert (await stored_user(app)).plan == "pro"
    assert stripe.sent[0][2]["customer"] == [CUSTOMER]


@pytest.mark.parametrize(
    ("status", "price", "plan"),
    [
        ("active", PRICE, "pro"),
        ("past_due", PRICE, "free"),
        ("canceled", PRICE, "free"),
        ("active", "price_other", "free"),
    ],
)
async def test_only_a_live_subscription_on_the_price_is_pro(
    app: FastAPI,
    client: AsyncClient,
    stripe: FakeStripe,
    status: str,
    price: str,
    plan: str,
) -> None:
    await signup(client)
    await change_user(app, stripe_customer_id=CUSTOMER, plan="pro")
    stripe.subscribe(status, price)

    await deliver(client)

    assert (await stored_user(app)).plan == plan


async def test_repeated_and_late_events_are_harmless(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    await change_user(app, stripe_customer_id=CUSTOMER)
    stripe.subscribe("active")

    for _ in range(2):
        assert (await deliver(client)).status_code == 204
        assert (await stored_user(app)).plan == "pro"
    await deliver(client, "customer.subscription.deleted", status="canceled")
    assert (await stored_user(app)).plan == "pro"

    stripe.subscriptions[0]["status"] = "canceled"
    await deliver(client, "customer.subscription.deleted", status="canceled")
    await deliver(client, "customer.subscription.created", status="active")
    assert (await stored_user(app)).plan == "free"


async def test_webhook_locks_the_user_while_asking_stripe(
    app: FastAPI, client: AsyncClient, stripe: FakeStripe
) -> None:
    await signup(client)
    await change_user(app, stripe_customer_id=CUSTOMER)
    blocked: list[bool] = []

    async def try_to_lock() -> None:
        async with app.state.sessions() as session:
            try:
                await session.execute(select(User).with_for_update(nowait=True))
                blocked.append(False)
            except OperationalError:
                blocked.append(True)

    stripe.during = try_to_lock

    await deliver(client)

    assert blocked == [True]


@pytest.mark.parametrize(
    ("kind", "customer"),
    [
        ("invoice.paid", CUSTOMER),
        ("customer.subscription.updated", "cus_unknown"),
        ("checkout.session.completed", None),
    ],
)
async def test_webhook_ignores(
    app: FastAPI,
    client: AsyncClient,
    stripe: FakeStripe,
    kind: str,
    customer: str | None,
) -> None:
    await signup(client)

    response = await deliver(client, kind, customer)

    assert response.status_code == 204
    assert stripe.sent == []
    assert (await stored_user(app)).plan == "free"


async def test_webhook_refuses_a_bad_request(client: AsyncClient, stripe: FakeStripe) -> None:
    bad = [
        await deliver(client, secret="whsec_wrong"),
        await client.post("/api/billing/webhook", content="{}"),
        await deliver(client, payload="not json"),
    ]

    for response in bad:
        assert response.status_code == 400
        assert response.json() == {"detail": "The webhook signature is not valid."}
    assert stripe.sent == []
