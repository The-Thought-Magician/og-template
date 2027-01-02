"""The $cbs put-token request: a good SAS token is accepted and its grant kept, a bad one is
answered with 401, and a SAS token whose expiry is not a time is refused before the key is read."""

import base64
import hashlib
import hmac
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from urllib.parse import quote_plus, urlencode

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud import keys
from app.cloud.bus.cbs import SAS_TYPE, CbsNode, Identity, TokenRefused, put_token
from app.cloud.bus.codec import Message
from app.config import Settings

RESOURCE = "sb://127.0.0.1/orders-1"
HOUR = timedelta(hours=1)


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


@pytest.fixture
async def bus_key(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> dict[str, str]:
    async with sessions.begin() as session:
        text = await keys.make_azure(session, cloud_settings, None, queues="orders-")
    lines = dict(line.split("=", 1) for line in text.splitlines())
    bus = dict(part.split("=", 1) for part in lines["SERVICEBUS_CONNECTION_STRING"].split(";"))
    return {"name": bus["SharedAccessKeyName"], "key": bus["SharedAccessKey"]}


def sas(name: str, key: str, expiry: str) -> str:
    text = quote_plus(RESOURCE) + "\n" + expiry
    digest = hmac.new(key.encode(), text.encode(), hashlib.sha256).digest()
    fields = {"sr": RESOURCE, "sig": base64.b64encode(digest).decode(), "se": expiry, "skn": name}
    return "SharedAccessSignature " + urlencode(fields)


def put_token_request(token: str) -> Message:
    application = {"operation": "put-token", "name": RESOURCE, "type": SAS_TYPE}
    return Message(application=application, value=token)


async def test_a_good_sas_token_is_accepted_and_its_grant_is_kept(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    expiry = str(int((now + HOUR).timestamp()))
    identity = Identity()
    node = CbsNode(identity, sessions, cloud_settings)
    reply = await node.request(put_token_request(sas(bus_key["name"], bus_key["key"], expiry)))
    assert reply.application["status-code"] == 202
    assert identity.grant_for("orders-1", now) is not None


async def test_a_sas_token_signed_with_another_key_is_answered_401_and_grants_nothing(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    expiry = str(int((now + HOUR).timestamp()))
    identity = Identity()
    node = CbsNode(identity, sessions, cloud_settings)
    reply = await node.request(put_token_request(sas(bus_key["name"], "not-the-key", expiry)))
    assert reply.application["status-code"] == 401
    assert identity.grant_for("orders-1", now) is None


async def test_a_sas_token_whose_expiry_is_not_a_time_is_refused_before_the_key_is_read(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    now = datetime.now(UTC)
    token = sas("any-name", "any-key", "soon")
    async with sessions.begin() as session:
        with pytest.raises(TokenRefused) as refused:
            await put_token(session, cloud_settings, Identity(), token, RESOURCE, SAS_TYPE, now)
    assert refused.value.status == 401
    assert refused.value.text == "The token expiry is not a time."
