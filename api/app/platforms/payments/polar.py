"""Polar: subscriptions sold through a hosted checkout, with Standard Webhooks.

A subscription's reference is its checkout session, because Polar makes the subscription when the
checkout succeeds, and the subscription then names the checkout it came from.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.platforms import Platform, PlatformSettings, standard_webhooks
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
    name="Polar",
    kind="backend",
    docs="https://polar.sh/docs/api-reference/checkouts/create-session",
    tested="fake",
)
BASE_URL = "https://api.polar.sh/v1"
# Polar's docs say a timestamp more than five minutes from our clock is refused.
TOLERANCE_SECONDS = 300


class Settings(PlatformSettings):
    polar_access_token: SecretStr
    polar_webhook_secret: SecretStr
    polar_product_id: str


class CheckoutAnswer(BaseModel):
    id: str
    status: str
    url: str
    subscription_id: str | None = None


class SubscriptionAnswer(BaseModel):
    id: str
    status: str
    cancel_at_period_end: bool = False
    current_period_end: datetime | None = None
    # The checkout session the subscription was made from.
    checkout_id: str | None = None


class EventData(BaseModel):
    id: str
    # Only checkout events have it.
    subscription_id: str | None = None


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
    if answer.status in {"active", "trialing"}:
        status = "active"
    elif answer.status in {"canceled", "incomplete_expired"}:
        status = "ended"
    return Subscription(status, answer.current_period_end, answer.cancel_at_period_end, None)


@dataclass(frozen=True)
class Polar:
    http: httpx.AsyncClient
    settings: Settings

    async def _ask[M: BaseModel](
        self,
        method: str,
        path: str,
        answer: type[M],
        body: Mapping[str, object] | None = None,
    ) -> M:
        token = self.settings.polar_access_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"{BASE_URL}{path}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await ask(PLATFORM.name, self.http, request, answer)

    async def _checkout(self, reference: str) -> CheckoutAnswer:
        return await self._ask("GET", f"/checkouts/{reference}", CheckoutAnswer)

    async def _subscription(self, subscription: str) -> SubscriptionAnswer:
        return await self._ask("GET", f"/subscriptions/{subscription}", SubscriptionAnswer)

    async def start_subscription(self, buyer: Buyer, attempt: str) -> Checkout:
        # Polar's docs give no idempotency key for this call. The attempt goes in the metadata.
        body = {
            "products": [self.settings.polar_product_id],
            "customer_email": buyer.email,
            "success_url": buyer.return_url,
            "return_url": buyer.return_url,
            "metadata": {"user_id": buyer.user_id, "attempt": attempt},
        }
        made = await self._ask("POST", "/checkouts/", CheckoutAnswer, body)
        return Checkout(made.id, made.url)

    async def read_subscription(self, reference: str) -> Subscription:
        checkout = await self._checkout(reference)
        if checkout.subscription_id is not None:
            found = await self._subscription(checkout.subscription_id)
            return as_subscription(found)
        if checkout.status in {"expired", "failed"}:
            return Subscription("ended", None, None, None)
        # Succeeded without a subscription yet, or confirmed: nothing to pay on the page.
        url = checkout.url if checkout.status == "open" else None
        return Subscription("open", None, None, url)

    async def cancel_subscription(self, reference: str) -> Subscription:
        checkout = await self._checkout(reference)
        if checkout.subscription_id is None:
            raise PaymentFailed(PLATFORM.name, code="no_subscription")
        answer = await self._ask(
            "PATCH",
            f"/subscriptions/{checkout.subscription_id}",
            SubscriptionAnswer,
            {"cancel_at_period_end": True},
        )
        return as_subscription(answer)

    async def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> str | None:
        self._verify(body, headers)
        event = read_event(body)
        if event.type.startswith("checkout."):
            return event.data.id if event.data.subscription_id is not None else None
        if event.type.startswith("subscription."):
            found = await self._subscription(event.data.id)
            return found.checkout_id
        return None

    def _verify(self, body: bytes, headers: Mapping[str, str]) -> None:
        secret = self.settings.polar_webhook_secret.get_secret_value()
        try:
            standard_webhooks.verify(secret, body, headers, TOLERANCE_SECONDS)
        except standard_webhooks.Refused:
            raise WebhookSignatureError from None


def connect(http: httpx.AsyncClient) -> Payments:
    return Polar(http, Settings.read())
