import logging
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal
from uuid import uuid4

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth import CurrentUser, lock_user
from app.config import AppSettings, Settings
from app.db import Session
from app.live import Live
from app.models import Payment, Subscription, User
from app.platforms import payments as platforms
from app.platforms.payments import (
    Buyer,
    DiscountCodes,
    Invoices,
    Money,
    OneTimePayments,
    PaymentFailed,
    Payments,
    Portal,
    WebhookBodyError,
    WebhookSignatureError,
)
from app.platforms.payments import Subscription as Reading

router = APIRouter(prefix="/api/billing")
logger = logging.getLogger(__name__)

# What present .env files mean when they do not name a platform.
DEFAULT_PROVIDER = "razorpay"
NOT_SET_UP = "Payments are not set up yet."
ALREADY_PRO = "You are already on the pro plan."
NO_SUBSCRIPTION = "There is no active subscription."
NO_ACCOUNT = "There is no billing account yet."


class Link(BaseModel):
    url: str


class Ends(BaseModel):
    ends_at: datetime


class InvoiceOut(BaseModel):
    id: str
    amount: int
    currency: str
    status: Literal["open", "paid", "void"]
    created_at: datetime
    url: str | None


@dataclass(frozen=True)
class Offered:
    payments: bool
    invoices: bool
    portal: bool


def current_name(settings: Settings) -> str:
    return settings.payments_provider or DEFAULT_PROVIDER


def offered(http: httpx.AsyncClient, settings: Settings) -> Offered:
    """What the web app can show. Old subscriptions keep their platform, so all of them count."""
    found = [platforms.available(name, http) for name in platforms.NAMES]
    return Offered(
        payments=platforms.available(current_name(settings), http) is not None,
        invoices=any(isinstance(provider, Invoices) for provider in found),
        portal=any(isinstance(provider, Portal) for provider in found),
    )


def provider_for(request: Request, name: str) -> Payments:
    provider = platforms.available(name, request.app.state.http)
    if provider is None:
        raise HTTPException(503, NOT_SET_UP)
    return provider


def buyer(user: User, settings: Settings) -> Buyer:
    return Buyer(str(user.id), user.email, f"{settings.web_origin}/account")


async def explain_payment_failure(_: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, PaymentFailed)
    # The body is left out because it can repeat customer data, and the request holds the keys.
    logger.error("%s failed: http_status=%s code=%s", error.platform, error.http_status, error.code)
    return JSONResponse(
        {"detail": "The payment service did not answer. Try again."}, status_code=502
    )


async def live_subscription(session: AsyncSession, user: User) -> Subscription | None:
    return await session.scalar(
        select(Subscription).where(Subscription.user_id == user.id, Subscription.status != "ended")
    )


async def subscriptions(session: AsyncSession, user: User) -> list[Subscription]:
    """Newest first."""
    rows = await session.scalars(
        select(Subscription)
        .where(Subscription.user_id == user.id)
        .order_by(Subscription.created_at.desc())
    )
    return list(rows)


def record(user: User, row: Subscription, reading: Reading) -> None:
    """The only place the plan changes. `row` is the user's one subscription that has not ended."""
    row.status = reading.status
    row.ends_at = reading.ends_at or row.ends_at
    user.plan = "pro" if reading.status == "active" else "free"


@router.post("/checkout")
async def checkout(
    request: Request, user: CurrentUser, session: Session, settings: AppSettings
) -> Link:
    # Locked so that a double click cannot create two subscriptions.
    await session.refresh(user, with_for_update=True)
    if user.plan == "pro":
        raise HTTPException(409, ALREADY_PRO)
    row = await live_subscription(session, user)
    if row is not None:
        reading = await provider_for(request, row.provider).read_subscription(row.external_id)
        record(user, row, reading)
        if reading.status == "active":
            # The webhook has not arrived yet, and a second subscription would charge twice.
            await session.commit()
            raise HTTPException(409, ALREADY_PRO)
        if reading.status == "open":
            await session.commit()
            if reading.url is None:
                raise HTTPException(409, "Your subscription is waiting for a payment.")
            return Link(url=reading.url)
        # Written before the new row, which the one-subscription index would otherwise refuse.
        await session.flush()
    name = current_name(settings)
    provider = provider_for(request, name)
    row_id = uuid4()
    start = provider.start_subscription
    if isinstance(provider, DiscountCodes):
        start = provider.start_subscription_with_codes
    made = await start(buyer(user, settings), str(row_id))
    session.add(
        Subscription(
            id=row_id, user_id=user.id, provider=name, external_id=made.reference, status="open"
        )
    )
    await session.commit()
    return Link(url=made.url)


@router.post("/cancel")
async def cancel(
    request: Request, user: CurrentUser, session: Session, settings: AppSettings
) -> Ends:
    await session.refresh(user, with_for_update=True)
    row = await live_subscription(session, user)
    if row is None:
        provider_for(request, current_name(settings))
        raise HTTPException(409, NO_SUBSCRIPTION)
    provider = provider_for(request, row.provider)
    if user.plan != "pro":
        raise HTTPException(409, NO_SUBSCRIPTION)
    reading = await provider.cancel_subscription(row.external_id)
    if reading.ends_at is None:
        raise PaymentFailed(row.provider, code="no_end_date")
    # Only the end is kept: the subscription stays as it is until then.
    row.ends_at = reading.ends_at
    await session.commit()
    return Ends(ends_at=reading.ends_at)


@router.post("/pay")
async def pay(request: Request, user: CurrentUser, session: Session, settings: AppSettings) -> Link:
    """Sells the one product in the settings. The browser never names an amount."""
    if not (settings.pay_product and settings.pay_amount and settings.pay_currency):
        raise HTTPException(503, "One-time payments are not set up yet.")
    name = current_name(settings)
    provider = provider_for(request, name)
    if not isinstance(provider, OneTimePayments):
        raise HTTPException(501, "This payment service does not take one-time payments.")
    price = Money(settings.pay_amount, settings.pay_currency)
    row_id = uuid4()
    made = await provider.start_payment(
        buyer(user, settings), settings.pay_product, price, str(row_id)
    )
    session.add(
        Payment(
            id=row_id,
            user_id=user.id,
            provider=name,
            external_id=made.reference,
            amount=price.amount,
            currency=price.currency,
            status="open",
        )
    )
    await session.commit()
    return Link(url=made.url)


@router.get("/invoices")
async def invoices(
    request: Request, user: CurrentUser, session: Session, settings: AppSettings
) -> list[InvoiceOut]:
    rows = await subscriptions(session, user)
    names = {row.provider for row in rows} or {current_name(settings)}
    found = {name: platforms.available(name, request.app.state.http) for name in names}
    if not any(found.values()):
        raise HTTPException(503, NOT_SET_UP)
    if not any(isinstance(provider, Invoices) for provider in found.values()):
        raise HTTPException(501, "This payment service has no invoices.")
    listed: list[InvoiceOut] = []
    for row in rows:
        provider = found[row.provider]
        if isinstance(provider, Invoices):
            listed += [
                InvoiceOut(
                    id=item.id,
                    amount=item.total.amount,
                    currency=item.total.currency,
                    status=item.status,
                    created_at=item.created_at,
                    url=item.url,
                )
                for item in await provider.list_invoices(row.external_id)
            ]
    return listed


@router.post("/portal")
async def portal(
    request: Request, user: CurrentUser, session: Session, settings: AppSettings
) -> Link:
    rows = await subscriptions(session, user)
    names = [row.provider for row in rows] or [current_name(settings)]
    found = [platforms.available(name, request.app.state.http) for name in names]
    if not any(found):
        raise HTTPException(503, NOT_SET_UP)
    if not any(isinstance(provider, Portal) for provider in found):
        raise HTTPException(501, "This payment service has no page to manage payment.")
    # The newest may be a checkout that was never paid, while an older one has an account.
    for row, provider in zip(rows, found, strict=False):
        if isinstance(provider, Portal):
            url = await provider.portal(row.external_id, f"{settings.web_origin}/account")
            if url is not None:
                return Link(url=url)
    raise HTTPException(409, NO_ACCOUNT)


async def settle_subscription(
    session: AsyncSession, name: str, provider: Payments, reference: str, live: Live
) -> None:
    matches = (Subscription.provider == name, Subscription.external_id == reference)
    user_id = await session.scalar(select(Subscription.user_id).where(*matches))
    if user_id is None:
        return
    # Locked before asking the platform, so that an older answer cannot overwrite a newer one.
    user = await lock_user(session, User.id == user_id)
    row = await session.scalar(
        select(Subscription).where(*matches).execution_options(populate_existing=True)
    )
    # An ended subscription is final, and the user may have a newer one.
    if user is None or row is None or row.status == "ended":
        return
    record(user, row, await provider.read_subscription(reference))
    await session.commit()
    await live.changed(user.id, "account", user.id)


async def settle_payment(
    session: AsyncSession, name: str, provider: OneTimePayments, reference: str
) -> None:
    row = await session.scalar(
        select(Payment)
        .where(Payment.provider == name, Payment.external_id == reference)
        .with_for_update()
    )
    if row is None:
        return
    row.status = (await provider.read_payment(reference)).status
    await session.commit()


async def receive(
    name: str, request: Request, headers: Mapping[str, str], session: AsyncSession
) -> None:
    if name not in platforms.NAMES:
        raise HTTPException(404, "Not Found")
    provider = provider_for(request, name)
    body = await request.body()
    try:
        reference = await provider.check_webhook(body, headers)
        if reference is not None:
            live = request.app.state.live
            await settle_subscription(session, name, provider, reference, live)
        elif isinstance(provider, OneTimePayments):
            paid = provider.payment_in_webhook(body)
            if paid is not None:
                await settle_payment(session, name, provider, paid)
    except WebhookSignatureError as error:
        raise HTTPException(400, "The webhook signature is not valid.") from error
    except WebhookBodyError as error:
        raise HTTPException(400, "The webhook body is not valid.") from error


@router.post("/webhook", status_code=204)
async def razorpay_webhook(request: Request, session: Session) -> None:
    # The address Razorpay was given before there were other platforms.
    await receive("razorpay", request, request.headers, session)


@router.post("/webhook/{provider}", status_code=204)
async def webhook(provider: str, request: Request, session: Session) -> None:
    await receive(provider, request, request.headers, session)
