"""Razorpay: Subscriptions, Payment Links for one-time payments, refunds and invoices."""

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.platforms import Platform, PlatformSettings, basic
from app.platforms.payments import (
    Buyer,
    Checkout,
    Invoice,
    Money,
    Payment,
    PaymentFailed,
    Payments,
    Subscription,
    WebhookBodyError,
    WebhookSignatureError,
    ask,
)

PLATFORM = Platform(
    name="Razorpay",
    kind="backend",
    docs="https://razorpay.com/docs/api/payments/subscriptions/create-subscription/",
    tested="fake",
)
BASE_URL = "https://api.razorpay.com/v1"
ENDED = {"cancelled", "completed", "expired"}
# Razorpay needs an end. This is ten years of a monthly plan.
BILLING_CYCLES = 120


class Settings(PlatformSettings):
    razorpay_key_id: SecretStr
    razorpay_key_secret: SecretStr
    razorpay_webhook_secret: SecretStr
    razorpay_plan_id: str


class SubscriptionAnswer(BaseModel):
    id: str
    status: str
    short_url: str
    current_end: int | None


class LinkAnswer(BaseModel):
    id: str
    short_url: str


class LinkPayment(BaseModel):
    payment_id: str
    status: str


class LinkState(BaseModel):
    status: str
    payments: list[LinkPayment] | None = None


class RefundAnswer(BaseModel):
    status: str


class InvoiceAnswer(BaseModel):
    id: str
    amount: int
    currency: str
    status: str
    created_at: int
    short_url: str | None = None


class InvoiceList(BaseModel):
    items: list[InvoiceAnswer]


class Entity(BaseModel):
    id: str


class Wrapped(BaseModel):
    entity: Entity


class Payload(BaseModel):
    subscription: Wrapped | None = None
    payment_link: Wrapped | None = None


class Event(BaseModel):
    event: str
    payload: Payload


def read_event(body: bytes) -> Event:
    try:
        return Event.model_validate_json(body)
    except ValidationError:
        raise WebhookBodyError from None


def as_subscription(answer: SubscriptionAnswer, cancelled: bool | None) -> Subscription:
    status: Literal["open", "active", "ended"] = "open"
    if answer.status == "active":
        status = "active"
    elif answer.status in ENDED:
        status = "ended"
    end = None if answer.current_end is None else datetime.fromtimestamp(answer.current_end, UTC)
    return Subscription(status, end, cancelled, answer.short_url if status == "open" else None)


def invoice_status(status: str) -> Literal["open", "paid", "void"]:
    if status == "paid":
        return "paid"
    return "void" if status in {"cancelled", "expired", "deleted"} else "open"


@dataclass(frozen=True)
class Razorpay:
    http: httpx.AsyncClient
    settings: Settings

    async def _ask[M: BaseModel](
        self,
        method: str,
        path: str,
        answer: type[M],
        body: Mapping[str, object] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> M:
        key = self.settings.razorpay_key_id.get_secret_value()
        secret = self.settings.razorpay_key_secret.get_secret_value()
        request = self.http.build_request(
            method,
            f"{BASE_URL}{path}",
            json=body,
            headers={"Authorization": basic(key, secret), **(headers or {})},
        )
        return await ask(PLATFORM.name, self.http, request, answer)

    async def start_subscription(self, buyer: Buyer, attempt: str) -> Checkout:
        made = await self._ask(
            "POST",
            "/subscriptions",
            SubscriptionAnswer,
            {
                "plan_id": self.settings.razorpay_plan_id,
                "total_count": BILLING_CYCLES,
                "customer_notify": True,
                "notes": {"user_id": buyer.user_id},
            },
        )
        return Checkout(made.id, made.short_url)

    async def read_subscription(self, reference: str) -> Subscription:
        answer = await self._ask("GET", f"/subscriptions/{reference}", SubscriptionAnswer)
        # Razorpay has no field that says a cancellation is waiting for the period to end.
        return as_subscription(answer, None)

    async def cancel_subscription(self, reference: str) -> Subscription:
        answer = await self._ask(
            "POST",
            f"/subscriptions/{reference}/cancel",
            SubscriptionAnswer,
            {"cancel_at_cycle_end": True},
        )
        return as_subscription(answer, True)

    async def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> str | None:
        secret = self.settings.razorpay_webhook_secret.get_secret_value()
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        given = headers.get("X-Razorpay-Signature", "")
        if not hmac.compare_digest(expected.encode(), given.encode()):
            raise WebhookSignatureError
        event = read_event(body)
        if not event.event.startswith("subscription."):
            return None
        if event.payload.subscription is None:
            raise WebhookBodyError
        return event.payload.subscription.entity.id

    async def start_payment(
        self, buyer: Buyer, product: str, price: Money, attempt: str
    ) -> Checkout:
        made = await self._ask(
            "POST",
            "/payment_links/",
            LinkAnswer,
            {
                "amount": price.amount,
                "currency": price.currency,
                "description": product,
                "reference_id": attempt,
                "callback_url": buyer.return_url,
                "callback_method": "get",
            },
        )
        return Checkout(made.id, made.short_url)

    async def _link(self, reference: str) -> LinkState:
        return await self._ask("GET", f"/payment_links/{reference}", LinkState)

    async def read_payment(self, reference: str) -> Payment:
        status = (await self._link(reference)).status
        if status == "paid":
            return Payment("paid")
        return Payment("ended" if status in {"cancelled", "expired"} else "open")

    def payment_in_webhook(self, body: bytes) -> str | None:
        event = read_event(body)
        if not event.event.startswith("payment_link."):
            return None
        if event.payload.payment_link is None:
            raise WebhookBodyError
        return event.payload.payment_link.entity.id

    async def refund(self, reference: str, amount: int, key: str) -> None:
        link = await self._link(reference)
        paid = [p.payment_id for p in link.payments or [] if p.status == "captured"]
        if not paid:
            raise PaymentFailed(PLATFORM.name, code="no_captured_payment")
        answer = await self._ask(
            "POST",
            f"/payments/{paid[0]}/refund",
            RefundAnswer,
            {"amount": amount},
            {"X-Refund-Idempotency": key},
        )
        if answer.status == "failed":
            raise PaymentFailed(PLATFORM.name, code="refund_failed")

    async def list_invoices(self, reference: str) -> list[Invoice]:
        found = await self._ask("GET", f"/invoices?subscription_id={reference}", InvoiceList)
        return [
            Invoice(
                item.id,
                Money(item.amount, item.currency),
                invoice_status(item.status),
                datetime.fromtimestamp(item.created_at, UTC),
                item.short_url,
            )
            for item in found.items
        ]


def connect(http: httpx.AsyncClient) -> Payments:
    return Razorpay(http, Settings.read())
