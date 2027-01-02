"""Dodo Payments: subscriptions sold through a checkout session, with Standard Webhooks.

A subscription's reference is its checkout session. The session makes a payment, and the payment
names the subscription. The webhook of a paid payment names the session. Subscription events name
only the subscription, so they are not mapped to a session here.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.platforms import Platform, PlatformSettings, ServerAddress, standard_webhooks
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
    name="Dodo Payments",
    kind="backend",
    docs="https://docs.dodopayments.com/api-reference/checkout-sessions/create",
    tested="fake",
)
# Dodo's docs say a timestamp outside the tolerance of the Standard Webhooks library is refused.
TOLERANCE_SECONDS = 300


class Settings(PlatformSettings):
    dodo_api_key: SecretStr
    dodo_webhook_secret: SecretStr
    dodo_product_id: str
    # Test mode is https://test.dodopayments.com, live mode is https://live.dodopayments.com.
    dodo_base_url: ServerAddress = "https://live.dodopayments.com"


class SessionCreated(BaseModel):
    session_id: str
    checkout_url: str


class SessionAnswer(BaseModel):
    id: str
    # Both are null until the buyer has submitted payment.
    payment_id: str | None = None


class PaymentAnswer(BaseModel):
    payment_id: str
    subscription_id: str | None = None


class SubscriptionAnswer(BaseModel):
    subscription_id: str
    status: str
    next_billing_date: datetime | None = None
    cancel_at_next_billing_date: bool = False


class EventData(BaseModel):
    # Only payment events have it.
    checkout_session_id: str | None = None


class Event(BaseModel):
    type: str
    data: EventData


def read_event(body: bytes) -> Event:
    try:
        return Event.model_validate_json(body)
    except ValidationError:
        raise WebhookBodyError from None


def as_subscription(answer: SubscriptionAnswer) -> Subscription:
    status: Literal["open", "active", "ended"] = "open"
    if answer.status == "active":
        status = "active"
    elif answer.status in {"cancelled", "expired", "failed"}:
        status = "ended"
    return Subscription(
        status,
        answer.next_billing_date,
        answer.cancel_at_next_billing_date,
        None,
    )


@dataclass(frozen=True)
class Dodo:
    http: httpx.AsyncClient
    settings: Settings

    async def _ask[M: BaseModel](
        self,
        method: str,
        path: str,
        answer: type[M],
        body: Mapping[str, object] | None = None,
    ) -> M:
        key = self.settings.dodo_api_key.get_secret_value()
        request = self.http.build_request(
            method,
            f"{self.settings.dodo_base_url}{path}",
            json=body,
            headers={"Authorization": f"Bearer {key}"},
        )
        return await ask(PLATFORM.name, self.http, request, answer)

    async def _payment_of(self, reference: str) -> str | None:
        """The subscription of the session's payment, or None while nothing has been paid."""
        session = await self._ask("GET", f"/checkouts/{reference}", SessionAnswer)
        if session.payment_id is None:
            return None
        payment = await self._ask("GET", f"/payments/{session.payment_id}", PaymentAnswer)
        return payment.subscription_id

    async def start_subscription(self, buyer: Buyer, attempt: str) -> Checkout:
        body = {
            "product_cart": [{"product_id": self.settings.dodo_product_id, "quantity": 1}],
            "customer": {"email": buyer.email},
            "metadata": {"user_id": buyer.user_id, "attempt": attempt},
            "return_url": buyer.return_url,
        }
        made = await self._ask("POST", "/checkouts", SessionCreated, body)
        return Checkout(made.session_id, made.checkout_url)

    async def read_subscription(self, reference: str) -> Subscription:
        subscription = await self._payment_of(reference)
        if subscription is None:
            # Dodo's session read has no page address, so an open session gives no url here.
            return Subscription("open", None, None, None)
        found = await self._ask("GET", f"/subscriptions/{subscription}", SubscriptionAnswer)
        return as_subscription(found)

    async def cancel_subscription(self, reference: str) -> Subscription:
        subscription = await self._payment_of(reference)
        if subscription is None:
            raise PaymentFailed(PLATFORM.name, code="no_subscription")
        answer = await self._ask(
            "PATCH",
            f"/subscriptions/{subscription}",
            SubscriptionAnswer,
            {"cancel_at_next_billing_date": True},
        )
        return as_subscription(answer)

    async def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> str | None:
        secret = self.settings.dodo_webhook_secret.get_secret_value()
        try:
            standard_webhooks.verify(secret, body, headers, TOLERANCE_SECONDS)
        except standard_webhooks.Refused:
            raise WebhookSignatureError from None
        event = read_event(body)
        if event.type == "payment.succeeded":
            return event.data.checkout_session_id
        return None


def connect(http: httpx.AsyncClient) -> Payments:
    return Dodo(http, Settings.read())
