"""Queue Storage with a bearer token from our Entra address, the user delegation key, and a user
delegation SAS. Keys are made in the test; the tokens are made with the server's own secret.
"""

import base64
import hashlib
import hmac
import xml.etree.ElementTree as ET
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from urllib.parse import urlencode

import httpx
import pytest
from fastapi import FastAPI

from app import config
from app.cloud import auth, tokens
from app.cloud import keys as cloud_keys
from app.cloud.server import create_app
from app.cloud.topics import azure, storage_auth
from app.models import CloudKey
from tests.reset import empty_tables

ACCOUNT = "beareracct"
VERSION = "2026-10-06"
XML = '<?xml version="1.0" encoding="utf-8"?>'
STAMP = "%Y-%m-%dT%H:%M:%SZ"


@dataclass
class Setup:
    http: httpx.AsyncClient
    settings: config.Settings
    client: str  # the Entra client id, which is the key id of its tokens
    storage_key: str  # the account key, base64, as Shared Key calls are signed with it
    app: FastAPI


def stamp(when: datetime) -> str:
    return when.astimezone(UTC).strftime(STAMP)


def token(
    settings: config.Settings,
    client: str,
    *,
    aud: str = storage_auth.BEARER_AUDIENCE,
    cloud: str = "azure",
    now: datetime | None = None,
) -> str:
    claims = {"key": client, "aud": aud, "tid": auth.azure_tenant(settings)}
    return tokens.issue(auth.server_secret(settings), cloud, claims, now or datetime.now(UTC))


@pytest.fixture
async def setup(tables: None, cloud_settings: config.Settings) -> AsyncIterator[Setup]:
    app = create_app(cloud_settings)
    async with app.state.sessions.begin() as session:
        await empty_tables(session)
        lines = await cloud_keys.make_azure(session, cloud_settings, None)
        client = dict(line.split("=", 1) for line in lines.splitlines())["AZURE_CLIENT_ID"]
        row = await session.get(CloudKey, client)
        assert row is not None
        row.queue_prefix = "app-"
        account_key = await storage_auth.make_key(session, cloud_settings, ACCOUNT, "app-")
    transport = httpx.ASGITransport(app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as http:
        yield Setup(http, cloud_settings, client, account_key, app)


def bearer(token_text: str) -> dict[str, str]:
    return {"x-ms-version": VERSION, "authorization": f"Bearer {token_text}"}


async def issue_key(setup: Setup, token_text: str, start: datetime, expiry: datetime) -> ET.Element:
    body = f"{XML}<KeyInfo><Start>{stamp(start)}</Start><Expiry>{stamp(expiry)}</Expiry></KeyInfo>"
    sent = await setup.http.post(
        f"/{ACCOUNT}?restype=service&comp=userdelegationkey",
        content=body.encode(),
        headers=bearer(token_text),
    )
    assert sent.status_code == 200, sent.text
    return ET.fromstring(sent.text)


def field(root: ET.Element, name: str) -> str:
    found = root.find(name)
    assert found is not None
    return found.text or ""


# Routing -------------------------------------------------------------------------------------


def test_a_storage_bearer_call_is_claimed_and_key_vault_is_not() -> None:
    storage = {"authorization": "Bearer x", "x-ms-version": VERSION}
    assert azure.matches(f"/{ACCOUNT}/app-jobs", "", storage) is True
    assert azure.matches("/secrets/a", "", storage) is False
    assert azure.matches("/deletedsecrets/a", "", storage) is False
    # Google's bearer calls carry no x-ms-version, so they are not this cloud's.
    assert azure.matches("/v1/projects/p/topics/t", "", {"authorization": "Bearer x"}) is False


# Sign-in -------------------------------------------------------------------------------------


async def test_a_bearer_token_makes_and_lists_queues(setup: Setup) -> None:
    good = token(setup.settings, setup.client)
    made = await setup.http.put(f"/{ACCOUNT}/app-jobs", headers=bearer(good))
    assert made.status_code < 300, made.text
    listed = await setup.http.get(f"/{ACCOUNT}?comp=list", headers=bearer(good))
    assert listed.status_code == 200, listed.text
    assert "app-jobs" in listed.text


async def test_a_key_vault_token_is_refused_for_storage(setup: Setup) -> None:
    vault = token(setup.settings, setup.client, aud="https://vault.azure.net")
    sent = await setup.http.put(f"/{ACCOUNT}/app-jobs", headers=bearer(vault))
    assert sent.status_code == 401


async def test_a_token_from_another_cloud_is_refused(setup: Setup) -> None:
    other = token(setup.settings, setup.client, cloud="google")
    sent = await setup.http.put(f"/{ACCOUNT}/app-jobs", headers=bearer(other))
    assert sent.status_code == 401


async def test_an_expired_token_is_refused(setup: Setup) -> None:
    old = token(setup.settings, setup.client, now=datetime.now(UTC) - timedelta(hours=3))
    sent = await setup.http.put(f"/{ACCOUNT}/app-jobs", headers=bearer(old))
    assert sent.status_code == 401


async def test_a_token_whose_key_is_gone_is_refused(setup: Setup) -> None:
    good = token(setup.settings, setup.client)
    gone = token(setup.settings, "no-such-client")
    sent = await setup.http.put(f"/{ACCOUNT}/app-jobs", headers=bearer(gone))
    assert sent.status_code == 401
    assert (await setup.http.put(f"/{ACCOUNT}/app-jobs", headers=bearer(good))).status_code < 300


# User delegation key -------------------------------------------------------------------------


async def test_a_user_delegation_key_is_issued_to_a_bearer_caller(setup: Setup) -> None:
    now = datetime.now(UTC)
    root = await issue_key(
        setup, token(setup.settings, setup.client), now, now + timedelta(hours=2)
    )
    assert field(root, "SignedOid") == setup.client
    assert field(root, "SignedService") == "q"
    assert field(root, "SignedVersion") == VERSION
    assert len(base64.b64decode(field(root, "Value"))) == 32


async def test_a_user_delegation_key_needs_a_bearer_token(setup: Setup) -> None:
    """A Shared Key call for the key is refused: the key needs a bearer token."""
    when = format_datetime(datetime.now(UTC), usegmt=True)
    body = (
        f"{XML}<KeyInfo><Expiry>{stamp(datetime.now(UTC) + timedelta(hours=1))}</Expiry></KeyInfo>"
    )
    sent_headers = {"x-ms-date": when, "x-ms-version": VERSION, "content-type": "application/xml"}
    signing = {name.lower(): value for name, value in sent_headers.items()}
    signing["content-length"] = str(len(body))
    query = "restype=service&comp=userdelegationkey"
    text_ = storage_auth.string_to_sign("POST", f"/{ACCOUNT}", query, signing, ACCOUNT)
    mac = hmac.new(base64.b64decode(setup.storage_key), text_.encode(), hashlib.sha256).digest()
    sent_headers["authorization"] = f"SharedKey {ACCOUNT}:{base64.b64encode(mac).decode()}"
    sent = await setup.http.post(f"/{ACCOUNT}?{query}", content=body.encode(), headers=sent_headers)
    assert sent.status_code == 403


@pytest.mark.parametrize("offset", [timedelta(days=8), timedelta(hours=-1)])
async def test_a_bad_key_window_is_refused(setup: Setup, offset: timedelta) -> None:
    now = datetime.now(UTC)
    body = f"{XML}<KeyInfo><Expiry>{stamp(now + offset)}</Expiry></KeyInfo>"
    sent = await setup.http.post(
        f"/{ACCOUNT}?restype=service&comp=userdelegationkey",
        content=body.encode(),
        headers=bearer(token(setup.settings, setup.client)),
    )
    assert sent.status_code == 400


async def test_a_key_body_must_be_a_key_info(setup: Setup) -> None:
    sent = await setup.http.post(
        f"/{ACCOUNT}?restype=service&comp=userdelegationkey",
        content=b"<Other/>",
        headers=bearer(token(setup.settings, setup.client)),
    )
    assert sent.status_code == 400


# Delegated SAS -------------------------------------------------------------------------------


def delegated_query(
    value: bytes,
    fields: dict[str, str],
    permissions: str,
    sig_over: str | None = None,
    expiry: str | None = None,
) -> str:
    """A user delegation SAS for GET of the queue's messages, signed with the key's value."""
    expiry = expiry or stamp(datetime.now(UTC) + timedelta(minutes=30))
    values = {"sp": permissions, "se": expiry, "sv": VERSION} | fields
    text_ = "\n".join(
        [
            permissions,
            "",
            expiry,
            f"/queue/{ACCOUNT}/app-jobs",
            fields["skoid"],
            fields["sktid"],
            fields["skt"],
            fields["ske"],
            fields["sks"],
            fields["skv"],
            "",
            "",
            "",
            "",
            VERSION,
        ]
    )
    mac = hmac.new(value, text_.encode(), hashlib.sha256).digest()
    signed = base64.b64encode(mac).decode() if sig_over is None else sig_over
    return urlencode(values | {"sig": signed})


def key_fields(root: ET.Element) -> dict[str, str]:
    return {
        "skoid": field(root, "SignedOid"),
        "sktid": field(root, "SignedTid"),
        "skt": field(root, "SignedStart"),
        "ske": field(root, "SignedExpiry"),
        "sks": field(root, "SignedService"),
        "skv": field(root, "SignedVersion"),
    }


async def test_a_delegated_sas_is_checked_with_the_key_value(setup: Setup) -> None:
    now = datetime.now(UTC)
    good = token(setup.settings, setup.client)
    await setup.http.put(f"/{ACCOUNT}/app-jobs", headers=bearer(good))
    root = await issue_key(setup, good, now, now + timedelta(hours=2))
    value = base64.b64decode(field(root, "Value"))
    fields = key_fields(root)
    query = delegated_query(value, fields, "r")
    sent = await setup.http.get(
        f"/{ACCOUNT}/app-jobs/messages?{query}", headers={"x-ms-version": VERSION}
    )
    assert sent.status_code == 200, sent.text


async def test_a_delegated_sas_with_a_wrong_signature_is_refused(setup: Setup) -> None:
    now = datetime.now(UTC)
    good = token(setup.settings, setup.client)
    root = await issue_key(setup, good, now, now + timedelta(hours=2))
    fields = key_fields(root)
    other = b"0" * 32
    query = delegated_query(other, fields, "r")
    sent = await setup.http.get(f"/{ACCOUNT}/app-jobs/messages?{query}")
    assert sent.status_code == 403


async def test_a_delegated_sas_for_another_service_is_refused(setup: Setup) -> None:
    now = datetime.now(UTC)
    good = token(setup.settings, setup.client)
    root = await issue_key(setup, good, now, now + timedelta(hours=2))
    fields = key_fields(root) | {"sks": "b"}
    value = base64.b64decode(field(root, "Value"))
    sent = await setup.http.get(
        f"/{ACCOUNT}/app-jobs/messages?{delegated_query(value, fields, 'r')}"
    )
    assert sent.status_code == 403


async def test_a_delegated_sas_needs_its_key_to_be_valid_now(setup: Setup) -> None:
    now = datetime.now(UTC)
    fields = {
        "skoid": setup.client,
        "sktid": auth.azure_tenant(setup.settings),
        "skt": stamp(now - timedelta(hours=3)),
        "ske": stamp(now - timedelta(hours=1)),
        "sks": "q",
        "skv": VERSION,
    }
    value = storage_auth.delegation_value(setup.settings, ACCOUNT, fields)
    sent = await setup.http.get(
        f"/{ACCOUNT}/app-jobs/messages?{delegated_query(value, fields, 'r')}"
    )
    assert sent.status_code == 403


async def test_a_delegated_sas_for_another_tenant_is_refused(setup: Setup) -> None:
    now = datetime.now(UTC)
    fields = {
        "skoid": setup.client,
        "sktid": "00000000-0000-4000-8000-000000000000",
        "skt": stamp(now),
        "ske": stamp(now + timedelta(hours=1)),
        "sks": "q",
        "skv": VERSION,
    }
    value = storage_auth.delegation_value(setup.settings, ACCOUNT, fields)
    sent = await setup.http.get(
        f"/{ACCOUNT}/app-jobs/messages?{delegated_query(value, fields, 'r')}"
    )
    assert sent.status_code == 403


async def test_a_key_body_that_is_empty_or_has_a_bad_date_is_refused(setup: Setup) -> None:
    url = f"/{ACCOUNT}?restype=service&comp=userdelegationkey"
    good = bearer(token(setup.settings, setup.client))
    assert (await setup.http.post(url, content=b"", headers=good)).status_code == 400
    bad_date = f"{XML}<KeyInfo><Expiry>tomorrow</Expiry></KeyInfo>"
    assert (await setup.http.post(url, content=bad_date.encode(), headers=good)).status_code == 400


async def test_a_key_call_without_an_account_is_refused(setup: Setup) -> None:
    body = (
        f"{XML}<KeyInfo><Expiry>{stamp(datetime.now(UTC) + timedelta(hours=1))}</Expiry></KeyInfo>"
    )
    sent = await setup.http.post(
        "/?restype=service&comp=userdelegationkey",
        content=body.encode(),
        headers=bearer(token(setup.settings, setup.client)),
    )
    assert sent.status_code == 400
