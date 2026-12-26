"""Stripe: Checkout Sessions, subscriptions, refunds, invoices and the customer portal.

A subscription's reference is its Checkout Session, because Stripe makes the subscription itself
only when the buyer pays.
"""

import hashlib
import hmac
import time
import uuid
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
    name="Stripe",
    kind="backend",
    docs="https://docs.stripe.com/api/checkout/sessions/create",
    tested="fake",
)
BASE_URL = "https://api.stripe.com/v1"
VERSION = "2026-12-16.endive"
TOLERANCE_SECONDS = 300
EXPAND = {"expand[]": ["subscription", "subscription.latest_invoice"]}


class Settings(PlatformSettings):
    stripe_secret_key: SecretStr
    stripe_webhook_secret: SecretStr
    stripe_price_id: str


class LatestInvoice(BaseModel):
    hosted_invoice_url: str | None = None


class Item(BaseModel):
    current_period_end: int


class Items(BaseModel):
    data: list[Item]


class SubscriptionAnswer(BaseModel):
    id: str
    status: str
    cancel_at_period_end: bool
    items: Items
    # An id unless the request asked to expand it.
    latest_invoice: LatestInvoice | str | None = None


class SessionAnswer(BaseModel):
    id: str
    status: str
    url: str | None = None
    payment_status: str
    customer: str | None = None
    payment_intent: str | None = None
    subscription: SubscriptionAnswer | str | None = None


class SessionList(BaseModel):
    data: list[SessionAnswer]


class CreatedSession(BaseModel):
    id: str
    url: str


class PortalAnswer(BaseModel):
    url: str


class RefundAnswer(BaseModel):
    status: str


class InvoiceAnswer(BaseModel):
    id: str
    total: int
    currency: str
    status: str
    created: int
    hosted_invoice_url: str | None = None


class InvoiceList(BaseModel):
    data: list[InvoiceAnswer]


class EventObject(BaseModel):
    # Some objects, such as a balance, have none.
    id: str | None = None
    mode: str | None = None


class EventData(BaseModel):
    object: EventObject


class Event(BaseModel):
    type: str
    data: EventData


def read_event(body: bytes) -> Event:
    try:
        return Event.model_validate_json(body)
    except ValidationError:
        raise WebhookBodyError from None


def id_in(event: Event) -> str:
    if event.data.object.id is None:
        raise WebhookBodyError
    return event.data.object.id


def as_subscription(answer: SubscriptionAnswer) -> Subscription:
    status: Literal["open", "active", "ended"] = "open"
    if answer.status in {"active", "trialing"}:
        status = "active"
    elif answer.status in {"canceled", "incomplete_expired"}:
        status = "ended"
    ends = [item.current_period_end for item in answer.items.data]
    invoice = answer.latest_invoice
    url = invoice.hosted_invoice_url if isinstance(invoice, LatestInvoice) else None
    return Subscription(
        status,
        datetime.fromtimestamp(min(ends), UTC) if ends else None,
        answer.cancel_at_period_end,
        url if status == "open" else None,
    )


def invoice_status(status: str) -> Literal["open", "paid", "void"]:
    if status == "paid":
        return "paid"
    return "void" if status == "void" else "open"


@dataclass(frozen=True)
class Stripe:
    http: httpx.AsyncClient
    settings: Settings

    async def _ask[M: BaseModel](
        self,
        method: str,
        path: str,
        answer: type[M],
        form: Mapping[str, str] | None = None,
        params: Mapping[str, str | list[str]] | None = None,
        key: str | None = None,
    ) -> M:
        secret = self.settings.stripe_secret_key.get_secret_value()
        headers = {"Authorization": basic(secret, ""), "Stripe-Version": VERSION}
        if key is not None:
            headers["Idempotency-Key"] = key
        request = self.http.build_request(
            method,
            f"{BASE_URL}{path}",
            data=form,
            params=params,
            headers=headers,
        )
        return await ask(PLATFORM.name, self.http, request, answer)

    async def _checkout(self, buyer: Buyer, attempt: str, form: dict[str, str]) -> Checkout:
        made = await self._ask(
            "POST",
            "/checkout/sessions",
            CreatedSession,
            {
                **form,
                "line_items[0][quantity]": "1",
                "success_url": buyer.return_url,
                "cancel_url": buyer.return_url,
                "client_reference_id": buyer.user_id,
                "customer_email": buyer.email,
            },
            key=attempt,
        )
        return Checkout(made.id, made.url)

    def _subscribe(self) -> dict[str, str]:
        return {"mode": "subscription", "line_items[0][price]": self.settings.stripe_price_id}

    async def start_subscription(self, buyer: Buyer, attempt: str) -> Checkout:
        return await self._checkout(buyer, attempt, self._subscribe())

    async def start_subscription_with_codes(self, buyer: Buyer, attempt: str) -> Checkout:
        form = {**self._subscribe(), "allow_promotion_codes": "true"}
        return await self._checkout(buyer, attempt, form)

    async def _session(
        self, reference: str, params: Mapping[str, str | list[str]] | None = None
    ) -> SessionAnswer:
        return await self._ask(
            "GET", f"/checkout/sessions/{reference}", SessionAnswer, params=params
        )

    async def _subscription_id(self, reference: str) -> str | None:
        found = (await self._session(reference)).subscription
        return found if isinstance(found, str) else None

    async def read_subscription(self, reference: str) -> Subscription:
        session = await self._session(reference, EXPAND)
        if isinstance(session.subscription, SubscriptionAnswer):
            return as_subscription(session.subscription)
        if session.status == "expired":
            return Subscription("ended", None, None, None)
        return Subscription("open", None, None, session.url)

    async def cancel_subscription(self, reference: str) -> Subscription:
        subscription = await self._subscription_id(reference)
        if subscription is None:
            raise PaymentFailed(PLATFORM.name, code="no_subscription")
        answer = await self._ask(
            "POST",
            f"/subscriptions/{subscription}",
            SubscriptionAnswer,
            {"cancel_at_period_end": "true"},
            key=uuid.uuid4().hex,
        )
        return as_subscription(answer)

    async def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> str | None:
        self._verify(body, headers.get("Stripe-Signature", ""))
        event = read_event(body)
        if event.type.startswith("checkout.session."):
            return id_in(event) if event.data.object.mode == "subscription" else None
        if not event.type.startswith("customer.subscription."):
            return None
        sessions = await self._ask(
            "GET", "/checkout/sessions", SessionList, params={"subscription": id_in(event)}
        )
        return sessions.data[0].id if sessions.data else None

    def _verify(self, body: bytes, header: str) -> None:
        parts = [part.partition("=") for part in header.split(",")]
        stamp = next((value for name, _, value in parts if name == "t"), "")
        if not (stamp.isascii() and stamp.isdigit()):
            raise WebhookSignatureError
        secret = self.settings.stripe_webhook_secret.get_secret_value()
        signed = stamp.encode() + b"." + body
        expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest().encode()
        matches = [
            hmac.compare_digest(expected, value.encode())
            for name, _, value in parts
            if name == "v1"
        ]
        if not any(matches) or abs(time.time() - int(stamp)) > TOLERANCE_SECONDS:
            raise WebhookSignatureError

    async def start_payment(
        self, buyer: Buyer, product: str, price: Money, attempt: str
    ) -> Checkout:
        return await self._checkout(
            buyer,
            attempt,
            {
                "mode": "payment",
                "line_items[0][price_data][currency]": price.currency.lower(),
                "line_items[0][price_data][unit_amount]": str(price.amount),
                "line_items[0][price_data][product_data][name]": product,
            },
        )

    async def read_payment(self, reference: str) -> Payment:
        session = await self._session(reference)
        if session.payment_status == "paid":
            return Payment("paid")
        return Payment("ended" if session.status == "expired" else "open")

    def payment_in_webhook(self, body: bytes) -> str | None:
        event = read_event(body)
        if event.type.startswith("checkout.session.") and event.data.object.mode == "payment":
            return id_in(event)
        return None

    async def refund(self, reference: str, amount: int, key: str) -> None:
        intent = (await self._session(reference)).payment_intent
        if intent is None:
            raise PaymentFailed(PLATFORM.name, code="no_payment_intent")
        answer = await self._ask(
            "POST",
            "/refunds",
            RefundAnswer,
            {"payment_intent": intent, "amount": str(amount)},
            key=key,
        )
        if answer.status in {"failed", "canceled"}:
            raise PaymentFailed(PLATFORM.name, code="refund_failed")

    async def list_invoices(self, reference: str) -> list[Invoice]:
        subscription = await self._subscription_id(reference)
        if subscription is None:
            return []
        found = await self._ask(
            "GET", "/invoices", InvoiceList, params={"subscription": subscription}
        )
        return [
            Invoice(
                item.id,
                Money(item.total, item.currency.upper()),
                invoice_status(item.status),
                datetime.fromtimestamp(item.created, UTC),
                item.hosted_invoice_url,
            )
            for item in found.data
        ]

    async def portal(self, reference: str, return_url: str) -> str | None:
        customer = (await self._session(reference)).customer
        if customer is None:
            return None
        page = await self._ask(
            "POST",
            "/billing_portal/sessions",
            PortalAnswer,
            {"customer": customer, "return_url": return_url},
            key=uuid.uuid4().hex,
        )
        return page.url


def connect(http: httpx.AsyncClient) -> Payments:
    return Stripe(http, Settings.read())
