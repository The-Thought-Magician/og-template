"""Mercado Pago: subscriptions (preapprovals) the buyer authorizes on a page, with signed webhooks.

A subscription's reference is its preapproval id, which is also the id in the subscription
webhooks, so no lookup is needed to tell which one an event is about.
"""

import hashlib
import hmac
import time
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
    name="Mercado Pago",
    kind="backend",
    docs="https://www.mercadopago.com.br/developers/pt/reference/subscriptions/_preapproval/post",
    tested="fake",
)
BASE_URL = "https://api.mercadopago.com"
# The official SDK checks the drift only when asked. Five minutes is our choice, not theirs.
TOLERANCE_SECONDS = 300
SUBSCRIPTION_TOPIC = "subscription_preapproval"
REASON = "Subscription"


class Settings(PlatformSettings):
    mercado_pago_access_token: SecretStr
    mercado_pago_webhook_secret: SecretStr
    # Written as the docs write it, such as "50.00".
    mercado_pago_amount: str
    mercado_pago_currency: str


class PreapprovalAnswer(BaseModel):
    id: str
    status: str
    # Only for a preapproval that still waits for the buyer.
    init_point: str | None = None


class EventData(BaseModel):
    # Sent as text for subscriptions, as a number for some other topics.
    id: str | int | None = None


class Event(BaseModel):
    type: str
    data: EventData


def read_event(body: bytes) -> Event:
    try:
        return Event.model_validate_json(body)
    except ValidationError:
        raise WebhookBodyError from None


def as_subscription(answer: PreapprovalAnswer) -> Subscription:
    status: Literal["open", "active", "ended"] = "open"
    url = None
    if answer.status == "authorized":
        status = "active"
    elif answer.status == "cancelled":
        status = "ended"
    elif answer.status == "pending":
        url = answer.init_point
    # Mercado Pago ends a preapproval at once. Its docs give no end of period, so none is set.
    return Subscription(status, None, False, url)


@dataclass(frozen=True)
class MercadoPago:
    http: httpx.AsyncClient
    settings: Settings

    async def _ask[M: BaseModel](
        self,
        method: str,
        path: str,
        answer: type[M],
        body: Mapping[str, object] | None = None,
    ) -> M:
        token = self.settings.mercado_pago_access_token.get_secret_value()
        request = self.http.build_request(
            method,
            f"{BASE_URL}{path}",
            json=body,
            headers={"Authorization": f"Bearer {token}"},
        )
        return await ask(PLATFORM.name, self.http, request, answer)

    async def start_subscription(self, buyer: Buyer, attempt: str) -> Checkout:
        body = {
            "reason": REASON,
            "external_reference": attempt,
            "payer_email": buyer.email,
            "back_url": buyer.return_url,
            "auto_recurring": {
                "frequency": 1,
                "frequency_type": "months",
                "transaction_amount": self.settings.mercado_pago_amount,
                "currency_id": self.settings.mercado_pago_currency,
            },
            "status": "pending",
        }
        made = await self._ask("POST", "/preapproval", PreapprovalAnswer, body)
        if made.init_point is None:
            raise PaymentFailed(PLATFORM.name, code="no_checkout")
        return Checkout(made.id, made.init_point)

    async def read_subscription(self, reference: str) -> Subscription:
        found = await self._ask("GET", f"/preapproval/{reference}", PreapprovalAnswer)
        return as_subscription(found)

    async def cancel_subscription(self, reference: str) -> Subscription:
        # Cancelling is final and at once, so the answer is the end.
        answer = await self._ask(
            "PUT", f"/preapproval/{reference}", PreapprovalAnswer, {"status": "cancelled"}
        )
        return as_subscription(answer)

    async def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> str | None:
        event = read_event(body)
        self._verify(event, headers)
        if event.type != SUBSCRIPTION_TOPIC or event.data.id is None:
            return None
        return str(event.data.id)

    def _verify(self, event: Event, headers: Mapping[str, str]) -> None:
        """HMAC-SHA256 of `id:<data.id>;request-id:<x-request-id>;ts:<ts>;` with the secret.

        The signature covers the id, the request id and the time, not the body.
        """
        stamp, given = _split_signature(headers.get("x-signature", ""))
        if not (stamp.isascii() and stamp.isdigit()) or not given:
            raise WebhookSignatureError
        if abs(time.time() - int(stamp)) > TOLERANCE_SECONDS:
            raise WebhookSignatureError
        if event.data.id is None:
            raise WebhookSignatureError
        manifest = f"id:{event.data.id};"
        request_id = headers.get("x-request-id", "").strip()
        if request_id:
            manifest += f"request-id:{request_id};"
        manifest += f"ts:{stamp};"
        secret = self.settings.mercado_pago_webhook_secret.get_secret_value()
        expected = hmac.new(secret.encode(), manifest.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected.encode(), given.encode()):
            raise WebhookSignatureError


def _split_signature(header: str) -> tuple[str, str]:
    """`ts=<unix time>,v1=<hex>`: the time and the first version 1 signature."""
    pairs = [part.strip().partition("=") for part in header.split(",")]
    stamp = next((value for name, _, value in pairs if name == "ts"), "")
    given = next((value for name, _, value in pairs if name == "v1"), "")
    return stamp, given


def connect(http: httpx.AsyncClient) -> Payments:
    return MercadoPago(http, Settings.read())
