"""Taking payments. A platform file has PLATFORM and `connect(http) -> Payments`.

A reference is the platform's own id for what one of the start methods made. It is what the
database keeps and what every later call is given. Every platform does the Payments part. The
other Protocols are optional: a platform that lacks one does not define its methods.
"""

import pkgutil
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, ValidationError

from app.platforms import PlatformError, call, connect

NAMES = [info.name for info in pkgutil.iter_modules(__path__)]


@dataclass(frozen=True)
class Money:
    amount: int
    """In the smallest unit of the currency, such as paise or cents."""
    currency: str
    """Three capital letters, such as INR."""


@dataclass(frozen=True)
class Buyer:
    user_id: str
    email: str
    return_url: str
    """Where the hosted page sends the buyer back to."""


@dataclass(frozen=True)
class Checkout:
    reference: str
    url: str


@dataclass(frozen=True)
class Subscription:
    status: Literal["open", "active", "ended"]
    """open: not paid for now. active: paid for. ended: final, it never becomes active again."""
    ends_at: datetime | None
    """The end of the paid period."""
    ends_at_period_end: bool | None
    """None when the platform does not say."""
    url: str | None
    """While open, the hosted page where the buyer can pay."""


@dataclass(frozen=True)
class Payment:
    status: Literal["open", "paid", "ended"]
    """ended: it was never paid and no longer can be."""


@dataclass(frozen=True)
class Invoice:
    id: str
    total: Money
    status: Literal["open", "paid", "void"]
    created_at: datetime
    url: str | None


class WebhookSignatureError(Exception):
    """The webhook was not signed with our secret, or is too old."""


class WebhookBodyError(Exception):
    """A signed webhook that cannot be read."""


class PaymentFailed(PlatformError):
    """A payment platform refused, did not answer, or sent something unexpected."""


class Payments(Protocol):
    async def start_subscription(self, buyer: Buyer, attempt: str) -> Checkout:
        """`attempt` is new for every subscription we store, and safe as an idempotency key."""
        ...

    async def read_subscription(self, reference: str) -> Subscription: ...

    async def cancel_subscription(self, reference: str) -> Subscription:
        """Cancels at the end of the paid period, so the answer holds that end."""
        ...

    async def check_webhook(self, body: bytes, headers: Mapping[str, str]) -> str | None:
        """The reference of the subscription the event is about, or None.

        `headers` must ignore case. Raises WebhookSignatureError or WebhookBodyError.
        """
        ...


@runtime_checkable
class OneTimePayments(Protocol):
    async def start_payment(
        self, buyer: Buyer, product: str, price: Money, attempt: str
    ) -> Checkout: ...

    async def read_payment(self, reference: str) -> Payment: ...

    def payment_in_webhook(self, body: bytes) -> str | None:
        """The payment's reference. Only for a body that check_webhook accepted."""
        ...


@runtime_checkable
class Refunds(Protocol):
    async def refund(self, reference: str, amount: int, key: str) -> None:
        """Gives back part or all of a one-time payment. One key never refunds twice."""
        ...


@runtime_checkable
class DiscountCodes(Protocol):
    async def start_subscription_with_codes(self, buyer: Buyer, attempt: str) -> Checkout:
        """As start_subscription, with a field on the hosted page for a discount code."""
        ...


@runtime_checkable
class Invoices(Protocol):
    async def list_invoices(self, reference: str) -> list[Invoice]:
        """The invoices of one subscription, newest first."""
        ...


@runtime_checkable
class Portal(Protocol):
    async def portal(self, reference: str, return_url: str) -> str | None:
        """The platform's page to manage payment, or None before the buyer has paid once."""
        ...


def available(name: str, http: httpx.AsyncClient) -> Payments | None:
    """The platform, when there is a file for it and its settings are all there."""
    if name not in NAMES:
        return None
    try:
        return connect("payments", name, http, Payments)
    except ValueError:
        return None


def error_code(response: httpx.Response) -> str | None:
    """The code in `{"error": {"code": ...}}`, the shape several platforms share."""
    try:
        return str(response.json()["error"]["code"])
    except (ValueError, KeyError, TypeError):
        return None


async def ask[M: BaseModel](
    platform: str,
    http: httpx.AsyncClient,
    request: httpx.Request,
    answer: type[M],
    code_in: Callable[[httpx.Response], str | None] = error_code,
) -> M:
    """Sends the request and reads the parts of the answer that `answer` names."""
    try:
        response = await call(platform, http, request, code_in)
    except PlatformError as error:
        raise PaymentFailed(*error.args) from None
    try:
        return answer.model_validate_json(response.content)
    except ValidationError:
        # The validation error quotes the body, which can hold the buyer's details.
        raise PaymentFailed(platform, response.status_code) from None
