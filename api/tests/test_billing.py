import asyncio
import base64
import hashlib
import hmac
import json
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from app.config import Settings
from app.models import User

SECRET = "whsec_test"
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
def settings(settings: Settings) -> Settings:
    settings.razorpay_key_id = KEY_ID
    settings.razorpay_key_secret = KEY_SECRET
    settings.razorpay_webhook_secret = SECRET
    settings.razorpay_plan_id = PLAN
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
    assert user.razorpay_subscription_id == SUB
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
    await change_user(app, razorpay_subscription_id=SUB)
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
    await change_user(app, razorpay_subscription_id=SUB)
    razorpay.add(status)

    response = await client.post("/api/billing/checkout")

    assert response.json() == {"url": "https://rzp.test/sub_1"}
    assert razorpay.paths() == ["GET /v1/subscriptions/sub_1"]
    assert (await stored_user(app)).razorpay_subscription_id == SUB


@pytest.mark.parametrize("status", ENDED)
async def test_checkout_starts_again_after_an_ended_subscription(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay, status: str
) -> None:
    await signup(client)
    await change_user(app, razorpay_subscription_id=SUB)
    razorpay.add(status)

    response = await client.post("/api/billing/checkout")

    assert response.json() == {"url": "https://rzp.test/sub_2"}
    assert razorpay.paths() == ["GET /v1/subscriptions/sub_1", "POST /v1/subscriptions"]
    assert (await stored_user(app)).razorpay_subscription_id == "sub_2"


async def test_cancel_keeps_pro_until_the_period_ends(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await change_user(app, razorpay_subscription_id=SUB, plan="pro")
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
        await change_user(app, razorpay_subscription_id=SUB)

    response = await client.post("/api/billing/cancel")

    assert response.status_code == 409
    assert response.json() == {"detail": "There is no active subscription."}
    assert razorpay.sent == []


async def test_cancel_without_an_end_time_is_a_failure(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await change_user(app, razorpay_subscription_id=SUB, plan="pro")
    razorpay.add("active")
    razorpay.no_end = True

    response = await client.post("/api/billing/cancel")

    assert response.status_code == 502
    assert response.json() == {"detail": "The payment service did not answer. Try again."}


@pytest.mark.parametrize("path", ["checkout", "cancel"])
async def test_billing_needs_an_account(client: AsyncClient, path: str) -> None:
    assert (await client.post(f"/api/billing/{path}")).status_code == 401


@pytest.mark.parametrize("path", ["checkout", "cancel", "webhook"])
async def test_payments_not_set_up(client: AsyncClient, settings: Settings, path: str) -> None:
    await signup(client)
    settings.razorpay_plan_id = None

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
        await change_user(app, razorpay_subscription_id=SUB, plan="pro")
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
    assert (await stored_user(app)).razorpay_subscription_id is None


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
    await change_user(app, razorpay_subscription_id=SUB)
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
    await change_user(app, razorpay_subscription_id=SUB, plan="pro")
    razorpay.add(status)

    await deliver(client)

    assert (await stored_user(app)).plan == plan


async def test_repeated_and_late_events_are_harmless(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await change_user(app, razorpay_subscription_id=SUB)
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
    await change_user(app, razorpay_subscription_id="sub_2", plan="pro")
    razorpay.add("cancelled", SUB)

    response = await deliver(client, "subscription.cancelled", SUB)

    assert response.status_code == 204
    assert (await stored_user(app)).plan == "pro"
    assert razorpay.sent == []


async def test_webhook_locks_the_user_while_asking_razorpay(
    app: FastAPI, client: AsyncClient, razorpay: FakeRazorpay
) -> None:
    await signup(client)
    await change_user(app, razorpay_subscription_id=SUB)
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
