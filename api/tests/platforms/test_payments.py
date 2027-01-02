"""The common test every payment platform passes. Each one has a sample in samples/payments/."""

import importlib
import re
from collections.abc import Awaitable, Callable
from dataclasses import asdict
from datetime import datetime
from types import ModuleType
from typing import Any

import httpx
import pytest
from samples import (
    FAULTS,
    Script,
    assert_nothing_private,
    assert_request_matches,
    load_sample,
    platform_names,
    private_settings,
    sample_names,
    use_settings,
)

from app.platforms import PlatformError
from app.platforms.payments import (
    Buyer,
    DiscountCodes,
    Invoices,
    Money,
    OneTimePayments,
    Portal,
    Refunds,
    WebhookSignatureError,
)

FEATURE = "payments"
BUYER = Buyer(
    user_id="11111111-1111-4111-8111-111111111111",
    email="reader@example.com",
    return_url="https://app.example.com/account",
)
ATTEMPT = "22222222-2222-4222-8222-222222222222"
PRICE = Money(amount=1000, currency="INR")
PRODUCT = "Report pack"
PRIVATE = [BUYER.email]
NAMES = platform_names(FEATURE)

Operation = Callable[[Any, dict[str, Any]], Awaitable[object]]
REQUIRED: dict[str, Operation] = {
    "start_subscription": lambda p, _: p.start_subscription(BUYER, ATTEMPT),
    "read_subscription": lambda p, sample: p.read_subscription(sample["reference"]),
    "cancel_subscription": lambda p, sample: p.cancel_subscription(sample["reference"]),
}
OPTIONAL: dict[type, dict[str, Operation]] = {
    OneTimePayments: {
        "start_payment": lambda p, _: p.start_payment(BUYER, PRODUCT, PRICE, ATTEMPT),
        "read_payment": lambda p, sample: p.read_payment(sample["reference"]),
    },
    Refunds: {"refund": lambda p, sample: p.refund(sample["reference"], 400, ATTEMPT)},
    DiscountCodes: {
        "start_subscription_with_codes": lambda p, _: p.start_subscription_with_codes(
            BUYER, ATTEMPT
        )
    },
    Invoices: {"list_invoices": lambda p, sample: p.list_invoices(sample["reference"])},
    Portal: {"portal": lambda p, sample: p.portal(sample["reference"], BUYER.return_url)},
}
OPERATIONS = {**REQUIRED, **{k: v for part in OPTIONAL.values() for k, v in part.items()}}
CASES = [(name, op) for name in NAMES for op in load_sample(FEATURE, name)["operations"]]
WEBHOOKS = [
    (name, index) for name in NAMES for index in range(len(load_sample(FEATURE, name)["webhooks"]))
]


def platform(name: str) -> ModuleType:
    return importlib.import_module(f"app.platforms.{FEATURE}.{name}")


def plain(value: object) -> object:
    """A result as JSON would hold it."""
    if isinstance(value, list):
        return [plain(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if value is None or isinstance(value, str | int):
        return value
    return plain(asdict(value))  # pyright: ignore[reportArgumentType]


def script(sample: dict[str, Any], names: list[str], fault: str | None = None) -> Script:
    private = [*private_settings(sample), *PRIVATE]
    return Script([sample["calls"][name] for name in names], fault, private)


def test_every_platform_has_a_sample_and_every_sample_a_platform() -> None:
    assert sample_names(FEATURE) == NAMES


@pytest.mark.parametrize("name", NAMES)
async def test_the_sample_covers_exactly_the_parts_the_platform_has(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    async with httpx.AsyncClient() as http:
        provider = platform(name).connect(http)
    expected = set(REQUIRED)
    for part, operations in OPTIONAL.items():
        if isinstance(provider, part):
            expected |= set(operations)
    assert set(sample["operations"]) == expected


@pytest.mark.parametrize(("name", "operation"), CASES)
async def test_sends_exactly_the_documented_requests(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    case = sample["operations"][operation]
    network = script(sample, case["calls"])
    async with network.client() as http:
        result = await OPERATIONS[operation](platform(name).connect(http), case)
    assert len(network.requests) == len(case["calls"])
    for request, call in zip(network.requests, case["calls"], strict=True):
        assert_request_matches(request, sample["calls"][call]["request"])
    assert plain(result) == case["result"]


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize(("name", "operation"), CASES)
async def test_failure_is_a_platform_error_with_nothing_private(
    name: str,
    operation: str,
    fault: str,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    case = sample["operations"][operation]
    network = script(sample, case["calls"], fault)
    with pytest.raises(PlatformError) as caught:
        async with network.client() as http:
            await OPERATIONS[operation](platform(name).connect(http), case)
    assert caught.value.platform == platform(name).PLATFORM.name
    assert_nothing_private(caught.value, network.private, caplog.text)


@pytest.mark.parametrize(("name", "operation"), CASES)
async def test_an_unreadable_answer_is_a_platform_error(
    name: str, operation: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    case = sample["operations"][operation]
    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"<html>"))
    ) as http:
        with pytest.raises(PlatformError):
            await OPERATIONS[operation](platform(name).connect(http), case)


async def deliver(
    name: str, sample: dict[str, Any], event: dict[str, Any], body: bytes, headers: dict[str, str]
) -> tuple[str | None, str | None]:
    network = script(sample, event["calls"])
    async with network.client() as http:
        provider = platform(name).connect(http)
        subscription = await provider.check_webhook(
            body, httpx.Headers(headers, encoding="latin-1")
        )
        payment = None
        if isinstance(provider, OneTimePayments):
            payment = provider.payment_in_webhook(body)
    for request, call in zip(network.requests, event["calls"], strict=True):
        assert_request_matches(request, sample["calls"][call]["request"])
    return subscription, payment


@pytest.mark.parametrize(("name", "index"), WEBHOOKS)
async def test_a_signed_webhook_says_what_it_is_about(
    name: str, index: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    event = sample["webhooks"][index]
    monkeypatch.setattr("time.time", lambda: event["now"])
    found = await deliver(name, sample, event, event["body"].encode(), event["headers"])
    assert found == (event["subscription"], event["payment"])


@pytest.mark.parametrize("damage", ["changed body", "no signature", "non ascii signature"])
@pytest.mark.parametrize(("name", "index"), WEBHOOKS)
async def test_a_webhook_that_is_not_signed_is_refused(
    name: str, index: int, damage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    sample = load_sample(FEATURE, name)
    use_settings(monkeypatch, sample)
    event = sample["webhooks"][index]
    monkeypatch.setattr("time.time", lambda: event["now"])
    body = event["body"].encode()
    headers: dict[str, str] = dict(event["headers"])
    if damage == "changed body" and name == "mercado_pago":
        # Mercado Pago signs the id, the request id and the time, not the body: a new id is refused.
        body = re.sub(rb'("data":\{"id":"?)', rb"\g<1>9", body, count=1)
    elif damage == "changed body":
        body += b" "
    elif damage == "no signature":
        headers = {}
    else:
        # A hex signature (64 characters) or a base64 one (Standard Webhooks) is damaged alike.
        signature = "[0-9a-f]{64}|[A-Za-z0-9+/]{40,}={0,2}"
        headers = {key: re.sub(signature, "sig\u00e9", v) for key, v in headers.items()}
    with pytest.raises(WebhookSignatureError):
        await deliver(name, sample, {**event, "calls": []}, body, headers)
