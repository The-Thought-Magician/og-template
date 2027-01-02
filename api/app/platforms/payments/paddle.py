"""Paddle Billing: subscriptions that start from a transaction with a checkout that Paddle hosts.

A subscription's reference is the transaction that started it, because Paddle makes the
subscription when that transaction is paid. Paddle takes no return address on a transaction, so
the buyer goes back to the default payment link set in the Paddle dashboard.
"""

import hashlib
import hmac
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.platforms import Platform, PlatformSettings
from app.platforms.payments import (
    Buyer,
    Checkout,
    PaymentFailed,
    Payments,
    Subscription,
    WebhookBodyError,
    WebhookSignatureError,
    ask,
)

PLATFORM = Platform(
    name="Paddle",
    kind="backend",
    docs="https://developer.paddle.com/api-reference/transactions/create-transaction",
    tested="fake",
)
BASE_URL = "https://api.paddle.com"
# Paddle's own SDKs refuse a signature that is more than five seconds old.
TOLERANCE_SECONDS = 5


class Settings(PlatformSettings):
    paddle_api_key: SecretStr
    paddle_webhook_secret: SecretStr
    paddle_price_id: str


class CheckoutLink(BaseModel):
    url: str | None = None


class TransactionAnswer(BaseModel):
    id: str
    status: str
    subscription_id: str | None = None
    checkout: CheckoutLink | None = None


class TransactionEnvelope(BaseModel):
    data: TransactionAnswer


class TransactionList(BaseModel):
    data: list[TransactionAnswer]


class Period(BaseModel):
    ends_at: datetime


class Change(BaseModel):
    action: str


class SubscriptionAnswer(BaseModel):
    id: str
    status: str
    current_billing_period: Period | None = None
    # Set when a cancel or pause is waiting for its date, otherwise null.
    scheduled_change: Change | None = None


class SubscriptionEnvelope(BaseModel):
    data: SubscriptionAnswer


class EventData(BaseModel):
    id: str
    # Only transaction events have it.
    subscription_id: str | None = None


class Event(BaseModel):
    event_type: str
    data: EventData


def read_event(body: bytes) -> Event:
    try:
        return Event.model_validate_json(body)
    except ValidationError:
        raise WebhookBodyError from None


def as_subscription(answer: SubscriptionAnswer) -> Subscription:
    status: Literal["open", "active", "ended"] = "open"
    if answer.status in {"active", "trialing"}:
        status = "active"
    elif answer.status == "canceled":
        status = "ended"
    period = answer.current_billing_period
    change = answer.scheduled_change
    return Subscription(
        status,
        period.ends_at if period else None,
        change.action == "cancel" if change else False,
        None,
    )


def unpaid(found: TransactionAnswer) -> Subscription:
    """A transaction with no subscription yet: it is either waiting for the buyer or dropped."""
    if found.status == "canceled":
        return Subscription("ended", None, None, None)
    url = found.checkout.url if found.checkout else None
    return Subscription("open", None, None, url)


@dataclass(frozen=True)
class Paddle:
    http: httpx.AsyncClient
    settings: Settings

    async def _ask[M: BaseModel](
        self,
        method: str,
        path: str,
        answer: type[M],
        body: Mapping[str, object] | None = None,
        params: Mapping[str, str] | None = None,
    ) -> M:
        key = self.settings.paddle_api_key.get_secret_value()
        request = self.http.build_request(
            method,
            f"{BASE_URL}{path}",
            json=body,
            params=params,
            headers={"Authorization": f"Bearer {key}"},
        )
        return await ask(PLATFORM.name, self.http, request, answer)

    async def _transaction(self, reference: str) -> TransactionAnswer:
        return (await self._ask("GET", f"/transactions/{reference}", TransactionEnvelope)).data

    async def _subscription(self, subscription: str) -> SubscriptionAnswer:
        answer = await self._ask("GET", f"/subscriptions/{subscription}", SubscriptionEnvelope)
        return answer.data

    async def start_subscription(self, buyer: Buyer, attempt: str) -> Checkout:
        # Paddle's docs give no idempotency key for this call. A repeat makes another unpaid
        # transaction, which nobody pays. The attempt is kept in custom data to trace it.
        body = {
            "items": [{"price_id": self.settings.paddle_price_id, "quantity": 1}],
            "custom_data": {"user_id": buyer.user_id, "attempt": attempt},
        }
        made = await self._ask("POST", "/transactions", TransactionEnvelope, body=body)
        url = made.data.checkout.url if made.data.checkout else None
        if url is None:
            raise PaymentFailed(PLATFORM.name, code="no_checkout")
        return Checkout(made.data.id, url)

    async def read_subscription(self, reference: str) -> Subscription:
        found = await self._transaction(reference)
        if found.subscription_id is None:
            return unpaid(found)
        return as_subscription(await self._subscription(found.subscription_id))

    async def cancel_subscription(self, reference: str) -> Subscription:
        found = await self._transaction(reference)
        if found.subscription_id is None:
            raise PaymentFailed(PLATFORM.name, code="no_subscription")
        answer = await self._ask(
            "POST",
            f"/subscriptions/{found.subscription_id}/cancel",
            SubscriptionEnvelope,
            body={"effective_from": "next_billing_period"},
        )
        return as_subscription(answer.data)

    async def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> str | None:
        self._verify(body, headers.get("Paddle-Signature", ""))
        event = read_event(body)
        if event.event_type.startswith("transaction."):
            subscription = event.data.subscription_id
        elif event.event_type.startswith("subscription."):
            subscription = event.data.id
        else:
            return None
        if subscription is None:
            return None
        return await self._first_transaction(subscription)

    async def _first_transaction(self, subscription: str) -> str | None:
        # Renewals have another origin, so the only api transaction is the one we started with.
        found = await self._ask(
            "GET",
            "/transactions",
            TransactionList,
            params={"subscription_id": subscription, "origin": "api"},
        )
        return found.data[0].id if found.data else None

    def _verify(self, body: bytes, header: str) -> None:
        """The header is `ts=<unix time>;h1=<hex>`. The signed text is `ts:` and the raw body."""
        parts = [part.partition("=") for part in header.split(";")]
        stamp = next((value for name, _, value in parts if name == "ts"), "")
        given = next((value for name, _, value in parts if name == "h1"), "")
        if not (stamp.isascii() and stamp.isdigit()) or not given:
            raise WebhookSignatureError
        secret = self.settings.paddle_webhook_secret.get_secret_value()
        signed = stamp.encode() + b":" + body
        expected = hmac.new(secret.encode(), signed, hashlib.sha256).hexdigest()
        # Bytes, so a header with characters outside ASCII is refused and not an error.
        if not hmac.compare_digest(expected.encode(), given.encode()):
            raise WebhookSignatureError
        if abs(time.time() - int(stamp)) > TOLERANCE_SECONDS:
            raise WebhookSignatureError


def connect(http: httpx.AsyncClient) -> Payments:
    return Paddle(http, Settings.read())
