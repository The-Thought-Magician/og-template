"""Sign-in on the bus: PLAIN with a SAS token, the $cbs tokens of each audience, and the refusal of
a token that is for another audience, cloud, key or time. Nothing here waits on the clock."""

import asyncio
import base64
import contextlib
import hashlib
import hmac
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from urllib.parse import quote_plus, urlencode

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.cloud import keys, tokens
from app.cloud.auth import azure_caller, server_secret
from app.cloud.bus import Link, LinkRefused, Peer
from app.cloud.bus.broker import UNAUTHORIZED, Broker
from app.cloud.bus.cbs import JWT_TYPE, CbsNode, Identity, TokenRefused, plain_identity, put_token
from app.cloud.bus.codec import Message
from app.cloud.call import Call, Refused, Request
from app.cloud.topics import storage_auth
from app.config import Settings

VAULT = "https://vault.azure.net"
STORAGE = "https://storage.azure.com"
BUS = "https://servicebus.azure.net"
HOUR = timedelta(hours=1)


@pytest.fixture
async def sessions(
    cloud_settings: Settings, tables: None
) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(cloud_settings.database_url)
    yield async_sessionmaker(engine, expire_on_commit=False)
    await engine.dispose()


def watch(key: object) -> contextlib.AbstractContextManager[asyncio.Event]:
    return contextlib.nullcontext(asyncio.Event())


@pytest.fixture
async def bus_key(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> dict[str, str]:
    """A key made the way `key add --cloud azure` makes it, read back from its printed lines."""
    async with sessions.begin() as session:
        text = await keys.make_azure(session, cloud_settings, None, queues="orders-")
    lines = dict(line.split("=", 1) for line in text.splitlines())
    bus = dict(part.split("=", 1) for part in lines["SERVICEBUS_CONNECTION_STRING"].split(";"))
    return {
        "name": bus["SharedAccessKeyName"],
        "key": bus["SharedAccessKey"],
        "endpoint": bus["Endpoint"],
        "tenant": lines["AZURE_TENANT_ID"],
    }


def sas(name: str, key: str, resource: str, expires: datetime) -> str:
    """A SAS token made the way the official client makes one."""
    se = str(int(expires.timestamp()))
    text = quote_plus(resource) + "\n" + se
    digest = hmac.new(key.encode(), text.encode(), hashlib.sha256).digest()
    fields = {"sr": resource, "sig": base64.b64encode(digest).decode(), "se": se, "skn": name}
    return "SharedAccessSignature " + urlencode(fields)


def plain(user: str, password: str, authzid: str = "") -> bytes:
    return authzid.encode() + b"\0" + user.encode() + b"\0" + password.encode()


def entra(settings: Settings, bus_key: dict[str, str], audience: str, when: datetime) -> str:
    claims = {"key": bus_key["name"], "aud": audience, "tid": bus_key["tenant"]}
    return tokens.issue(server_secret(settings), "azure", claims, when)


# PLAIN


async def test_plain_with_a_sas_token_signs_in_for_its_namespace(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    token = sas(bus_key["name"], bus_key["key"], "sb://127.0.0.1/", now + HOUR)
    broker = Broker(cloud_settings, sessions, watch)
    identity = await broker.sign_in("PLAIN", plain(bus_key["name"], token))
    assert isinstance(identity, Identity)
    assert identity.grant_for("orders-1", now) is not None
    assert identity.grant_for("other", now) is None


async def test_plain_with_a_sas_token_for_one_entity_covers_only_it(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    token = sas(bus_key["name"], bus_key["key"], "sb://127.0.0.1/orders-1", now + HOUR)
    async with sessions.begin() as session:
        identity = await plain_identity(session, cloud_settings, plain(bus_key["name"], token), now)
    assert identity.grant_for("orders-1", now) is not None
    assert identity.grant_for("orders-2", now) is None


async def test_plain_ends_when_its_token_ends(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    token = sas(bus_key["name"], bus_key["key"], "sb://127.0.0.1/", now + timedelta(minutes=5))
    broker = Broker(cloud_settings, sessions, watch)
    identity = await broker.sign_in("PLAIN", plain(bus_key["name"], token))
    assert isinstance(identity, Identity)
    assert identity.grant_for("orders-1", now + timedelta(minutes=6)) is None


@pytest.mark.parametrize(
    "response",
    [
        pytest.param(None, id="no-response"),
        pytest.param(b"only-one-part", id="one-part"),
        pytest.param(b"x\0name\0token", id="authzid-not-empty"),
        pytest.param(b"\0\xff\0\xff", id="not-text"),
        pytest.param(b"\0nobody\0plain-password", id="not-a-sas-token"),
    ],
)
async def test_a_plain_response_that_is_not_a_sign_in_is_refused(
    sessions: async_sessionmaker[AsyncSession],
    cloud_settings: Settings,
    response: bytes | None,
) -> None:
    broker = Broker(cloud_settings, sessions, watch)
    assert await broker.sign_in("PLAIN", response) is None


async def test_plain_is_refused_for_a_wrong_key_a_wrong_user_an_old_token_or_an_unknown_key(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    name = bus_key["name"]
    broker = Broker(cloud_settings, sessions, watch)
    cases = {
        "wrong key": plain(name, sas(name, "not-the-key", "sb://127.0.0.1/", now + HOUR)),
        "wrong user": plain("other", sas(name, bus_key["key"], "sb://127.0.0.1/", now + HOUR)),
        "expired": plain(name, sas(name, bus_key["key"], "sb://127.0.0.1/", now - HOUR)),
        "unknown key": plain("nobody", sas("nobody", "x", "sb://127.0.0.1/", now + HOUR)),
        "not a bus address": plain(name, sas(name, bus_key["key"], "http://x/", now + HOUR)),
    }
    for case, response in cases.items():
        assert await broker.sign_in("PLAIN", response) is None, case


async def test_another_mechanism_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    broker = Broker(cloud_settings, sessions, watch)
    assert await broker.sign_in("GSSAPI", None) is None


async def test_anonymous_and_mssbcbs_sign_in_with_no_grant(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    broker = Broker(cloud_settings, sessions, watch)
    for mechanism in ("ANONYMOUS", "MSSBCBS"):
        identity = await broker.sign_in(mechanism, None)
        assert isinstance(identity, Identity), mechanism
        assert identity.grant_for("orders-1", datetime.now(UTC)) is None


# $cbs tokens


async def test_a_service_bus_token_opens_its_entities_through_cbs(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    identity = Identity()
    token = entra(cloud_settings, bus_key, BUS, now)
    async with sessions.begin() as session:
        grant = await put_token(
            session, cloud_settings, identity, token, "sb://127.0.0.1/orders-1", JWT_TYPE, now
        )
    assert grant.prefix == "orders-"
    assert identity.grant_for("orders-1", now) is not None


@pytest.mark.parametrize(
    "audience",
    [pytest.param(VAULT, id="vault"), pytest.param(STORAGE, id="storage")],
)
async def test_a_token_for_another_audience_is_refused_by_cbs(
    sessions: async_sessionmaker[AsyncSession],
    cloud_settings: Settings,
    bus_key: dict[str, str],
    audience: str,
) -> None:
    now = datetime.now(UTC)
    token = entra(cloud_settings, bus_key, audience, now)
    async with sessions.begin() as session:
        with pytest.raises(TokenRefused) as refused:
            await put_token(
                session, cloud_settings, Identity(), token,
                "sb://127.0.0.1/orders-1", JWT_TYPE, now,
            )  # fmt: skip
    assert refused.value.status == 401


async def test_a_token_of_another_cloud_a_removed_key_or_an_old_one_is_refused_by_cbs(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    secret = server_secret(cloud_settings)
    other_cloud = tokens.issue(secret, "google", {"key": bus_key["name"], "aud": BUS}, now)
    gone = tokens.issue(secret, "azure", {"key": "nobody", "aud": BUS, "tid": "t"}, now)
    old = entra(cloud_settings, bus_key, BUS, now - 2 * HOUR)
    cases = {"other cloud": other_cloud, "removed key": gone, "old": old}
    for case, token in cases.items():
        async with sessions.begin() as session:
            with pytest.raises(TokenRefused) as refused:
                await put_token(
                    session, cloud_settings, Identity(), token,
                    "sb://127.0.0.1/orders-1", JWT_TYPE, now,
                )  # fmt: skip
        assert refused.value.status == 401, case


async def test_an_unknown_token_type_is_a_bad_request(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    async with sessions.begin() as session:
        with pytest.raises(TokenRefused) as refused:
            await put_token(
                session, cloud_settings, Identity(), "x", "sb://127.0.0.1/orders-1",
                "jwt-ish", datetime.now(UTC),
            )  # fmt: skip
    assert refused.value.status == 400


async def test_a_sas_token_for_another_entity_is_refused_by_cbs(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    token = sas(bus_key["name"], bus_key["key"], "sb://127.0.0.1/orders-2", now + HOUR)
    async with sessions.begin() as session:
        with pytest.raises(TokenRefused) as refused:
            await put_token(
                session, cloud_settings, Identity(), token,
                "sb://127.0.0.1/orders-1", "servicebus.windows.net:sastoken", now,
            )  # fmt: skip
    assert refused.value.status == 401


async def test_a_sas_token_sent_with_the_jwt_type_opens_its_entity_through_cbs(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    # The official SDK sends a connection string's SAS token with the type "jwt", so the token's
    # form decides, as it does for Azure.
    now = datetime.now(UTC)
    identity = Identity()
    token = sas(bus_key["name"], bus_key["key"], "sb://127.0.0.1/orders-1", now + HOUR)
    async with sessions.begin() as session:
        grant = await put_token(
            session, cloud_settings, identity, token, "sb://127.0.0.1/orders-1", JWT_TYPE, now
        )
    assert grant.prefix == "orders-"
    assert identity.grant_for("orders-1", now) is not None


async def test_the_cbs_node_answers_a_bad_operation_and_a_token_that_is_not_text(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    node = CbsNode(Identity(), sessions, cloud_settings)
    bad_operation = await node.request(Message(application={"operation": "get"}))
    assert bad_operation.application["status-code"] == 400
    not_text = await node.request(Message(application={"operation": "put-token"}, value=b"raw"))
    assert not_text.application["status-code"] == 400


# Each caller of the vault and of storage refuses the other audiences


async def test_each_caller_refuses_the_tokens_of_the_other_audiences(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    secret = server_secret(cloud_settings)
    vault_token = tokens.issue(secret, "azure", {"key": bus_key["name"], "aud": VAULT}, now)
    bus_token = entra(cloud_settings, bus_key, BUS, now)
    storage_token = storage_auth.issue_bearer(cloud_settings, bus_key["name"], now)

    async with sessions.begin() as session:

        def call_with(token: str) -> Call:
            request = Request(
                method="GET",
                raw_path="/",
                query="",
                headers={"authorization": f"Bearer {token}"},
                body=b"",
                request_id="test",
            )
            return Call(request=request, session=session, settings=cloud_settings, now=now)

        assert (await azure_caller(call_with(vault_token))).key_id == bus_key["name"]
        with pytest.raises(Refused):
            await azure_caller(call_with(bus_token))
        with pytest.raises(Refused):
            await azure_caller(call_with(storage_token))
        with pytest.raises(Refused):
            await storage_auth.bearer_caller(call_with(bus_token), bus_token)
        with pytest.raises(Refused):
            await storage_auth.bearer_caller(call_with(vault_token), vault_token)
        caller = await storage_auth.bearer_caller(call_with(storage_token), storage_token)
        assert caller.key_id == bus_key["name"]


# The attach of a link


async def test_a_link_with_no_sign_in_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    broker = Broker(cloud_settings, sessions, watch)
    link = Link(name="l", address="orders-1", role="receive", filters={}, peer=Peer())
    with pytest.raises(LinkRefused) as refused:
        await broker.attach(link)
    assert refused.value.condition == UNAUTHORIZED


async def test_a_link_for_an_entity_outside_the_token_is_refused(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings, bus_key: dict[str, str]
) -> None:
    now = datetime.now(UTC)
    token = sas(bus_key["name"], bus_key["key"], "sb://127.0.0.1/orders-1", now + HOUR)
    broker = Broker(cloud_settings, sessions, watch)
    identity = await broker.sign_in("PLAIN", plain(bus_key["name"], token))
    peer = Peer(identity=identity)
    link = Link(name="l", address="orders-2", role="send", filters={}, peer=peer)
    with pytest.raises(LinkRefused) as refused:
        await broker.attach(link)
    assert refused.value.condition == UNAUTHORIZED


async def test_a_cbs_link_is_open_to_a_connection_that_signed_in_with_nothing(
    sessions: async_sessionmaker[AsyncSession], cloud_settings: Settings
) -> None:
    broker = Broker(cloud_settings, sessions, watch)
    peer = Peer(identity=Identity())
    link = Link(name="c", address="$cbs", role="receive", filters={}, peer=peer)
    assert isinstance(await broker.attach(link), CbsNode)


# The key's connection string


async def test_the_key_prints_its_service_bus_string_with_our_host(
    bus_key: dict[str, str],
) -> None:
    assert bus_key["endpoint"] == "sb://127.0.0.1/"
    assert len(bus_key["name"]) == 36
    assert len(bus_key["key"]) > 20
