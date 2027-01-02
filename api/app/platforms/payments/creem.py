"""Creem: subscriptions sold through a hosted checkout, with webhooks signed with HMAC-SHA256.

A subscription's reference is its checkout session. The checkout names the subscription once the
buyer pays. Creem's signature has no time in it, so a replayed webhook is not caught here.
"""

import hashlib
import hmac
from collections.abc import Mapping
from dataclasses import dataclass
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
    name="Creem",
    kind="backend",
    docs="https://docs.creem.io/api-reference/endpoint/create-checkout",
    tested="fake",
)
BASE_URL = "https://api.creem.io/v1"
PAID_EVENT = "checkout.completed"


class Settings(PlatformSettings):
    creem_api_key: SecretStr
    creem_webhook_secret: SecretStr
    creem_product_id: str


class CreatedCheckout(BaseModel):
    id: str
    checkout_url: str


class CheckoutAnswer(BaseModel):
    id: str
    status: str
    checkout_url: str | None = None
    # The subscription's id, once the buyer has paid.
    subscription: str | None = None


class SubscriptionAnswer(BaseModel):
    id: str
    status: str


class EventObject(BaseModel):
    id: str


class Event(BaseModel):
    eventType: str
    object: EventObject


def read_event(body: bytes) -> Event:
    try:
        return Event.model_validate_json(body)
    except ValidationError:
        raise WebhookBodyError from None


def as_subscription(answer: SubscriptionAnswer) -> Subscription:
    status: Literal["open", "active", "ended"] = "open"
    if answer.status in {"active", "paid", "trialing"}:
        status = "active"
    elif answer.status in {"canceled", "expired"}:
        status = "ended"
    # Creem's docs give no period end on the subscription, so none is set.
    return Subscription(status, None, None, None)


@dataclass(frozen=True)
class Creem:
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
        key = self.settings.creem_api_key.get_secret_value()
        request = self.http.build_request(
            method,
            f"{BASE_URL}{path}",
            json=body,
            params=params,
            headers={"x-api-key": key},
        )
        return await ask(PLATFORM.name, self.http, request, answer)

    async def _checkout(self, reference: str) -> CheckoutAnswer:
        return await self._ask(
            "GET", "/checkouts", CheckoutAnswer, params={"checkout_id": reference}
        )

    async def _subscription(self, subscription: str) -> SubscriptionAnswer:
        return await self._ask(
            "GET", "/subscriptions", SubscriptionAnswer, params={"subscription_id": subscription}
        )

    async def start_subscription(self, buyer: Buyer, attempt: str) -> Checkout:
        body = {
            "request_id": attempt,
            "product_id": self.settings.creem_product_id,
            "customer": {"email": buyer.email},
            "success_url": buyer.return_url,
            "metadata": {"user_id": buyer.user_id},
        }
        made = await self._ask("POST", "/checkouts", CreatedCheckout, body)
        return Checkout(made.id, made.checkout_url)

    async def read_subscription(self, reference: str) -> Subscription:
        checkout = await self._checkout(reference)
        if checkout.subscription is not None:
            return as_subscription(await self._subscription(checkout.subscription))
        if checkout.status == "expired":
            return Subscription("ended", None, None, None)
        url = checkout.checkout_url if checkout.status == "pending" else None
        return Subscription("open", None, None, url)

    async def cancel_subscription(self, reference: str) -> Subscription:
        checkout = await self._checkout(reference)
        if checkout.subscription is None:
            raise PaymentFailed(PLATFORM.name, code="no_subscription")
        # Creem's docs show only an immediate cancel, so the answer is the end.
        answer = await self._ask(
            "POST",
            f"/subscriptions/{checkout.subscription}/cancel",
            SubscriptionAnswer,
            {"mode": "immediate", "onExecute": "cancel"},
        )
        return as_subscription(answer)

    async def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> str | None:
        self._verify(body, headers.get("creem-signature", ""))
        event = read_event(body)
        if event.eventType == PAID_EVENT:
            return event.object.id
        # Subscription events name the subscription, not the checkout, so they are not mapped.
        return None

    def _verify(self, body: bytes, given: str) -> None:
        secret = self.settings.creem_webhook_secret.get_secret_value()
        expected = hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), given.encode()):
            raise WebhookSignatureError


def connect(http: httpx.AsyncClient) -> Payments:
    return Creem(http, Settings.read())
