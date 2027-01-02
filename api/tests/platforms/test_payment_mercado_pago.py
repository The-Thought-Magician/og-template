"""What the common test cannot say for Mercado Pago: its statuses, refusals and signed manifest."""

import hashlib
import hmac
from typing import Any

import httpx
import pytest
from samples import load_sample, use_settings

from app.platforms.payments import (
    Buyer,
    PaymentFailed,
    WebhookBodyError,
    WebhookSignatureError,
    mercado_pago,
)

NOW = 1_800_000_000
PRE = "2c938084726fca480172750000000000"
INIT = "https://www.mercadopago.com.br/subscriptions/checkout?preapproval_id=x"
KEY = b"test-webhook-secret"


def serving(answer_body: dict[str, Any]) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=answer_body))
    )


def provider(monkeypatch: pytest.MonkeyPatch, http: httpx.AsyncClient) -> mercado_pago.MercadoPago:
    use_settings(monkeypatch, load_sample("payments", "mercado_pago"))
    return mercado_pago.MercadoPago(http, mercado_pago.Settings.read())


@pytest.mark.parametrize(
    ("theirs", "init", "ours", "url"),
    [
        ("pending", INIT, "open", INIT),
        ("pending", None, "open", None),
        ("paused", INIT, "open", None),
        ("authorized", None, "active", None),
        ("cancelled", None, "ended", None),
    ],
)
async def test_preapproval_statuses(
    theirs: str, init: str | None, ours: str, url: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    body = {"id": PRE, "status": theirs, "init_point": init}
    async with serving(body) as http:
        found = await provider(monkeypatch, http).read_subscription(PRE)
    assert (found.status, found.url, found.ends_at_period_end) == (ours, url, False)


async def test_a_preapproval_without_a_page_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    async with serving({"id": PRE, "status": "pending", "init_point": None}) as http:
        with pytest.raises(PaymentFailed) as caught:
            await provider(monkeypatch, http).start_subscription(
                Buyer("11111111-1111-4111-8111-111111111111", "x@example.com", "https://a.test"),
                "attempt",
            )
    assert caught.value.code == "no_checkout"


def sign(data_id: str, stamp: int = NOW, request_id: str | None = "req-1") -> dict[str, str]:
    manifest = f"id:{data_id};"
    if request_id is not None:
        manifest += f"request-id:{request_id};"
    manifest += f"ts:{stamp};"
    digest = hmac.new(KEY, manifest.encode(), hashlib.sha256).hexdigest()
    headers = {"x-signature": f"ts={stamp},v1={digest}"}
    if request_id is not None:
        headers["x-request-id"] = request_id
    return headers


async def deliver(
    monkeypatch: pytest.MonkeyPatch, body: bytes, headers: dict[str, str]
) -> str | None:
    use_settings(monkeypatch, load_sample("payments", "mercado_pago"))
    async with serving({}) as http:
        settings = mercado_pago.Settings.read()
        return await mercado_pago.MercadoPago(http, settings).check_webhook(
            body, httpx.Headers(headers)
        )


async def test_a_manifest_without_a_request_id_is_checked_without_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    body = f'{{"type": "subscription_preapproval", "data": {{"id": "{PRE}"}}}}'.encode()
    found = await deliver(monkeypatch, body, sign(PRE, request_id=None))
    assert found == PRE


async def test_a_timestamp_older_than_five_minutes_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW + 301)
    body = f'{{"type": "subscription_preapproval", "data": {{"id": "{PRE}"}}}}'.encode()
    with pytest.raises(WebhookSignatureError):
        await deliver(monkeypatch, body, sign(PRE))


async def test_a_signature_without_a_time_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    body = f'{{"type": "subscription_preapproval", "data": {{"id": "{PRE}"}}}}'.encode()
    headers = {"x-signature": "v1=abc", "x-request-id": "req-1"}
    with pytest.raises(WebhookSignatureError):
        await deliver(monkeypatch, body, headers)


async def test_a_body_that_is_not_json_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    with pytest.raises(WebhookBodyError):
        await deliver(monkeypatch, b"not json", sign(PRE))


async def test_an_event_about_something_else_needs_no_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    body = b'{"type": "payment", "data": {"id": "99999"}}'
    assert await deliver(monkeypatch, body, sign("99999")) is None


async def test_a_signed_event_without_a_data_id_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("time.time", lambda: NOW)
    body = b'{"type": "subscription_preapproval", "data": {}}'
    with pytest.raises(WebhookSignatureError):
        await deliver(monkeypatch, body, sign(PRE))
