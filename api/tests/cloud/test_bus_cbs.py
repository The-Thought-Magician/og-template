"""Sign-in checks: a SAS signature is checked with the key text, and a key keeps its prefix."""

import base64
import hashlib
import hmac
from urllib.parse import quote_plus

import pytest

from app.cloud import keys
from app.cloud.bus.cbs import TokenRefused, _verify_sas
from app.config import Settings


class FakeSession:
    def __init__(self) -> None:
        self.added: list[object] = []

    def add(self, row: object) -> None:
        self.added.append(row)


def sas_fields(key_text: bytes) -> dict[str, str]:
    resource = "sb://namespace.servicebus.windows.net/orders"
    expiry = "4102444800"
    text = quote_plus(resource) + "\n" + expiry
    digest = hmac.new(key_text, text.encode(), hashlib.sha256).digest()
    return {"sr": resource, "se": expiry, "skn": "send", "sig": base64.b64encode(digest).decode()}


def test_a_sas_signature_is_checked_with_the_key_text() -> None:
    key_text = b"key-text-of-a-test=="
    _verify_sas(key_text, sas_fields(key_text))


def test_a_signature_made_with_another_key_is_refused() -> None:
    with pytest.raises(TokenRefused):
        _verify_sas(b"another-key==", sas_fields(b"key-text-of-a-test=="))


async def test_a_key_made_for_azure_keeps_its_queue_prefix(cloud_settings: Settings) -> None:
    session = FakeSession()
    await keys.make_azure(session, cloud_settings, "secrets-", queues="app-")  # type: ignore[arg-type]
    [row] = session.added
    assert row.queue_prefix == "app-"  # type: ignore[attr-defined]
    assert row.secret_prefix == "secrets-"  # type: ignore[attr-defined]


async def test_a_key_made_without_a_queue_option_may_use_no_queues(
    cloud_settings: Settings,
) -> None:
    session = FakeSession()
    await keys.make_azure(session, cloud_settings, "secrets-")  # type: ignore[arg-type]
    [row] = session.added
    assert row.queue_prefix is None  # type: ignore[attr-defined]
    assert row.secret_prefix == "secrets-"  # type: ignore[attr-defined]
