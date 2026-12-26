import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from stripe import SignatureVerificationError, StripeClient, StripeError

from app.auth import CurrentUser
from app.config import AppSettings, Settings
from app.db import Session
from app.models import User

router = APIRouter(prefix="/api/billing")
logger = logging.getLogger(__name__)

PLAN_EVENTS = {
    "checkout.session.completed",
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
}


def stripe_client(request: Request, settings: AppSettings) -> StripeClient:
    if not settings.payments_ready:
        raise HTTPException(503, "Payments are not set up yet.")
    assert settings.stripe_secret_key
    return StripeClient(settings.stripe_secret_key, http_client=request.app.state.stripe_http)


Stripe = Annotated[StripeClient, Depends(stripe_client)]


ALREADY_PRO = "You are already on the pro plan."


async def subscribed(stripe: StripeClient, customer: str, settings: Settings) -> bool:
    assert settings.stripe_price_id
    found = await stripe.v1.subscriptions.list_async(
        {"customer": customer, "price": settings.stripe_price_id, "limit": 100}
    )
    statuses = [subscription.status async for subscription in found.auto_paging_iter()]
    return bool({"active", "trialing"}.intersection(statuses))


class Link(BaseModel):
    url: str


async def explain_stripe_failure(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, StripeError)
    # The message is left out because Stripe may quote customer data or parts of a key in it.
    logger.error(
        "Stripe failed: %s http_status=%s code=%s request_id=%s",
        type(error).__name__,
        error.http_status,
        error.code,
        error.request_id,
    )
    return JSONResponse(
        {"detail": "The payment service did not answer. Try again."}, status_code=502
    )


@router.post("/checkout")
async def checkout(
    user: CurrentUser, stripe: Stripe, session: Session, settings: AppSettings
) -> Link:
    # Locked so that a double click cannot create two customers.
    await session.refresh(user, with_for_update=True)
    if user.plan == "pro":
        raise HTTPException(409, ALREADY_PRO)
    if user.stripe_customer_id is None:
        customer = await stripe.v1.customers.create_async(
            {"email": user.email}, {"idempotency_key": f"customer-{user.id}"}
        )
        user.stripe_customer_id = customer.id
    elif await subscribed(stripe, user.stripe_customer_id, settings):
        # The webhook has not arrived yet, and a second checkout would charge twice.
        user.plan = "pro"
        await session.commit()
        raise HTTPException(409, ALREADY_PRO)
    await session.commit()
    assert settings.stripe_price_id
    page = await stripe.v1.checkout.sessions.create_async(
        {
            "mode": "subscription",
            "customer": user.stripe_customer_id,
            "line_items": [{"price": settings.stripe_price_id, "quantity": 1}],
            "success_url": f"{settings.web_origin}/account?checkout=success",
            "cancel_url": f"{settings.web_origin}/account",
        }
    )
    assert page.url
    return Link(url=page.url)


@router.post("/portal")
async def portal(user: CurrentUser, stripe: Stripe, settings: AppSettings) -> Link:
    if user.stripe_customer_id is None:
        raise HTTPException(409, "There is no billing account yet.")
    page = await stripe.v1.billing_portal.sessions.create_async(
        {"customer": user.stripe_customer_id, "return_url": f"{settings.web_origin}/account"}
    )
    return Link(url=page.url)


@router.post("/webhook", status_code=204)
async def webhook(
    request: Request, stripe: Stripe, session: Session, settings: AppSettings
) -> None:
    try:
        event = stripe.construct_event(
            await request.body(),
            request.headers.get("stripe-signature"),
            settings.stripe_webhook_secret,
        )
    except (ValueError, SignatureVerificationError) as error:
        raise HTTPException(400, "The webhook signature is not valid.") from error
    if event.type not in PLAN_EVENTS:
        return
    customer = event.data.object["customer"]
    if customer is None:
        return
    # Locked before asking Stripe, so that an older answer cannot overwrite a newer one.
    user = await session.scalar(
        select(User).where(User.stripe_customer_id == customer).with_for_update()
    )
    if user is None:
        return
    user.plan = "pro" if await subscribed(stripe, customer, settings) else "free"
    await session.commit()
