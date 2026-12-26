import hashlib
import hmac
import logging
from datetime import UTC, datetime
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from sqlalchemy import select

from app.auth import CurrentUser
from app.config import AppSettings
from app.db import Session
from app.models import User

router = APIRouter(prefix="/api/billing")
logger = logging.getLogger(__name__)

BASE_URL = "https://api.razorpay.com/v1"
ENDED = {"cancelled", "completed", "expired"}
ALREADY_PRO = "You are already on the pro plan."
NO_SUBSCRIPTION = "There is no active subscription."


class PaymentFailed(Exception):
    def __init__(self, http_status: int | None, code: object) -> None:
        super().__init__(http_status, code)
        self.http_status = http_status
        self.code = code


class Subscription(BaseModel):
    id: str
    status: str
    short_url: str
    current_end: int | None


class Link(BaseModel):
    url: str


class Ends(BaseModel):
    ends_at: datetime


class Entity(BaseModel):
    id: str


class SubscriptionPayload(BaseModel):
    entity: Entity


class Payload(BaseModel):
    subscription: SubscriptionPayload | None = None


class WebhookEvent(BaseModel):
    event: str
    payload: Payload


class Razorpay:
    def __init__(self, http: httpx.AsyncClient, key_id: str, key_secret: str) -> None:
        self.http = http
        self.auth = (key_id, key_secret)

    async def send(
        self, method: str, path: str, body: dict[str, Any] | None = None
    ) -> Subscription:
        try:
            response = await self.http.request(
                method, f"{BASE_URL}{path}", json=body, auth=self.auth
            )
        except httpx.HTTPError as error:
            raise PaymentFailed(None, None) from error
        if not response.is_success:
            raise PaymentFailed(response.status_code, error_code(response))
        try:
            return Subscription.model_validate_json(response.content)
        except ValidationError as error:
            raise PaymentFailed(response.status_code, None) from error

    async def create(self, plan_id: str, user: User) -> Subscription:
        return await self.send(
            "POST",
            "/subscriptions",
            {
                "plan_id": plan_id,
                "total_count": 120,
                "customer_notify": True,
                "notes": {"user_id": str(user.id)},
            },
        )

    async def fetch(self, subscription_id: str) -> Subscription:
        return await self.send("GET", f"/subscriptions/{subscription_id}")

    async def cancel_at_period_end(self, subscription_id: str) -> Subscription:
        return await self.send(
            "POST", f"/subscriptions/{subscription_id}/cancel", {"cancel_at_cycle_end": True}
        )


def error_code(response: httpx.Response) -> object:
    try:
        return response.json()["error"]["code"]
    except (ValueError, KeyError, TypeError):
        return None


def razorpay_client(request: Request, settings: AppSettings) -> Razorpay:
    if not settings.payments_ready:
        raise HTTPException(503, "Payments are not set up yet.")
    assert settings.razorpay_key_id and settings.razorpay_key_secret
    return Razorpay(request.app.state.http, settings.razorpay_key_id, settings.razorpay_key_secret)


Payments = Annotated[Razorpay, Depends(razorpay_client)]


async def explain_payment_failure(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, PaymentFailed)
    # The body is left out because it can repeat customer data, and the request holds the keys.
    logger.error("Razorpay failed: http_status=%s code=%s", error.http_status, error.code)
    return JSONResponse(
        {"detail": "The payment service did not answer. Try again."}, status_code=502
    )


@router.post("/checkout")
async def checkout(
    user: CurrentUser, payments: Payments, session: Session, settings: AppSettings
) -> Link:
    # Locked so that a double click cannot create two subscriptions.
    await session.refresh(user, with_for_update=True)
    if user.plan == "pro":
        raise HTTPException(409, ALREADY_PRO)
    if user.razorpay_subscription_id is not None:
        current = await payments.fetch(user.razorpay_subscription_id)
        if current.status == "active":
            # The webhook has not arrived yet, and a second subscription would charge twice.
            user.plan = "pro"
            await session.commit()
            raise HTTPException(409, ALREADY_PRO)
        if current.status not in ENDED:
            return Link(url=current.short_url)
    assert settings.razorpay_plan_id
    subscription = await payments.create(settings.razorpay_plan_id, user)
    user.razorpay_subscription_id = subscription.id
    await session.commit()
    return Link(url=subscription.short_url)


@router.post("/cancel")
async def cancel(user: CurrentUser, payments: Payments, session: Session) -> Ends:
    if user.razorpay_subscription_id is None or user.plan != "pro":
        raise HTTPException(409, NO_SUBSCRIPTION)
    subscription = await payments.cancel_at_period_end(user.razorpay_subscription_id)
    if subscription.current_end is None:
        raise PaymentFailed(None, None)
    return Ends(ends_at=datetime.fromtimestamp(subscription.current_end, UTC))


@router.post("/webhook", status_code=204)
async def webhook(
    request: Request, payments: Payments, session: Session, settings: AppSettings
) -> None:
    body = await request.body()
    expected = hmac.new(
        (settings.razorpay_webhook_secret or "").encode(), body, hashlib.sha256
    ).hexdigest()
    given = request.headers.get("X-Razorpay-Signature", "")
    if not hmac.compare_digest(expected.encode(), given.encode()):
        raise HTTPException(400, "The webhook signature is not valid.")
    try:
        event = WebhookEvent.model_validate_json(body)
    except ValidationError as error:
        raise HTTPException(400, "The webhook body is not valid.") from error
    if not event.event.startswith("subscription."):
        return
    if event.payload.subscription is None:
        raise HTTPException(400, "The webhook body is not valid.")
    subscription_id = event.payload.subscription.entity.id
    # Locked before asking Razorpay, so that an older answer cannot overwrite a newer one.
    user = await session.scalar(
        select(User).where(User.razorpay_subscription_id == subscription_id).with_for_update()
    )
    if user is None:
        return
    current = await payments.fetch(subscription_id)
    user.plan = "pro" if current.status == "active" else "free"
    await session.commit()
