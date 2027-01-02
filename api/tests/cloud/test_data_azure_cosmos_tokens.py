"""How a Cosmos call signs in, through the HTTP door: the master key and its date, a resource token
made for a user's permission, and an Entra-style token for the Cosmos audience. Each refusal says
why. The tokens are made here the way the server makes them; no network is used.
"""

import base64
import hashlib
import hmac
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from app.cloud import tokens
from app.cloud.auth import server_secret
from app.cloud.data import azure_cosmos_auth
from app.config import Settings
from app.models import CloudKey

from .data_azure_support import ACCOUNT, Master, cosmos_key, door

DB = "/dbs/d1"
CONTAINER = "/dbs/d1/colls/c1"


@pytest.fixture
async def cosmos(
    cloud: FastAPI, cloud_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Master]:
    monkeypatch.setenv("AZURE_COSMOS_ENABLED", "true")
    key = await cosmos_key(cloud, cloud_settings, ACCOUNT)
    async with door(cloud) as http:
        client = Master(http, key, ACCOUNT)
        assert (await client.call("POST", "/dbs", {"id": "d1"})).status_code == 201
        body = {"id": "c1", "partitionKey": {"paths": ["/pk"], "kind": "Hash", "version": 2}}
        assert (await client.call("POST", "/dbs/d1/colls", body)).status_code == 201
        yield client


def message(response: httpx.Response) -> str:
    return response.json()["message"]


def signed_as(kind: str, value: str) -> dict[str, str]:
    """The authorization header of a client that signs in with a token of the given type."""
    return {"authorization": quote(f"type={kind}&ver=1.0&sig={value}", safe="")}


async def with_header(
    client: Master, method: str, path: str, header: dict[str, str], body: object = None
) -> httpx.Response:
    """A call whose authorization header is given, not signed with the master key."""
    return await client.send(method, path, "colls", "dbs/d1", body, header)


async def permission(client: Master, mode: str, resource: str, user: str = "u1") -> str:
    assert (await client.call("POST", "/dbs/d1/users", {"id": user})).status_code == 201
    body = {"id": "p1", "permissionMode": mode, "resource": resource}
    made = await client.call("POST", f"/dbs/d1/users/{user}/permissions", body)
    assert made.status_code == 201, made.text
    return str(made.json()["_token"])


def forged(settings: Settings, payload: bytes) -> str:
    """A resource token whose signature is right for the payload, whatever the payload is."""
    text = base64.urlsafe_b64encode(payload).decode().rstrip("=")
    key = hashlib.sha256(b"cosmos-resource\n" + server_secret(settings).encode()).digest()
    return f"{text}.{hmac.new(key, text.encode(), hashlib.sha256).hexdigest()}"


async def test_a_master_call_needs_a_date_a_close_one_and_a_right_key(cosmos: Master) -> None:
    no_date = await cosmos.send("GET", "/dbs", "dbs", "", None, {"x-ms-date": ""})
    assert no_date.status_code == 401
    assert "has no date" in message(no_date)
    not_a_date = await cosmos.send("GET", "/dbs", "dbs", "", None, {"x-ms-date": "soon"})
    assert not_a_date.status_code == 401
    assert "not a date" in message(not_a_date)
    long_ago = format_datetime(datetime(2000, 1, 1, tzinfo=UTC), usegmt=True)
    far = await cosmos.send("GET", "/dbs", "dbs", "", None, {"x-ms-date": long_ago})
    assert far.status_code == 401
    assert "too far from" in message(far)
    other = Master(cosmos.http, b"z" * 64, ACCOUNT)
    wrong = await other.call("GET", "/dbs")
    assert wrong.status_code == 401
    assert "Check the master key" in message(wrong)


async def test_an_authorization_with_a_bare_word_still_reads_its_parts(cosmos: Master) -> None:
    token = await permission(cosmos, "All", "dbs/d1/colls/c1")
    header = {"authorization": quote(f"type=resource&junk&ver=1.0&sig={token}", safe="")}
    got = await with_header(cosmos, "GET", f"{CONTAINER}/docs", header)
    assert got.status_code == 200, got.text


async def test_a_resource_token_reads_what_its_permission_covers(cosmos: Master) -> None:
    token = await permission(cosmos, "Read", "dbs/d1/colls/c1")
    reader = signed_as("resource", token)
    got = await with_header(cosmos, "GET", f"{CONTAINER}/docs", reader)
    assert got.status_code == 200, got.text
    write = await with_header(cosmos, "POST", f"{CONTAINER}/docs", reader, {"id": "x", "pk": "p"})
    assert write.status_code == 403
    assert "allows only reads" in message(write)
    outside = await with_header(cosmos, "GET", "/dbs/d1/colls/c2", reader)
    assert outside.status_code == 403
    assert "does not cover" in message(outside)


async def test_a_resource_token_all_mode_may_write_what_it_covers(cosmos: Master) -> None:
    assert (
        await cosmos.call(
            "POST",
            "/dbs/d1/colls",
            {"id": "c2", "partitionKey": {"paths": ["/pk"], "kind": "Hash", "version": 2}},
        )
    ).status_code == 201
    token = await permission(cosmos, "All", "dbs/d1/colls/c2")
    writer = signed_as("resource", token)
    made = await with_header(
        cosmos, "POST", "/dbs/d1/colls/c2/docs", writer, {"id": "x", "pk": "p"}
    )
    assert made.status_code == 201, made.text


async def test_a_resource_token_that_is_not_valid_is_refused(
    cosmos: Master, cloud_settings: Settings
) -> None:
    for value in ["nonsense", "payload.badmac", forged(cloud_settings, b"not json")]:
        got = await with_header(cosmos, "GET", f"{CONTAINER}/docs", signed_as("resource", value))
        assert got.status_code == 401, value
    listed = forged(cloud_settings, json.dumps([1]).encode())
    got = await with_header(cosmos, "GET", f"{CONTAINER}/docs", signed_as("resource", listed))
    assert got.status_code == 401
    assert "has expired" in message(got)


async def test_a_resource_token_is_refused_once_it_has_expired(
    cosmos: Master, cloud_settings: Settings
) -> None:
    long_ago = datetime.now(UTC) - timedelta(days=2)
    old = azure_cosmos_auth.issue_resource(
        cloud_settings, f"cosmos-{ACCOUNT}", "dbs/d1", "Read", 60, long_ago
    )
    got = await with_header(cosmos, "GET", f"{CONTAINER}/docs", signed_as("resource", old))
    assert got.status_code == 401
    assert "has expired" in message(got)


async def test_a_resource_token_of_a_key_that_is_gone_is_refused(
    cosmos: Master, cloud_settings: Settings
) -> None:
    gone = azure_cosmos_auth.issue_resource(
        cloud_settings, "cosmos-ghost", "dbs/d1", "Read", 60, datetime.now(UTC)
    )
    got = await with_header(cosmos, "GET", f"{CONTAINER}/docs", signed_as("resource", gone))
    assert got.status_code == 401
    assert "is gone" in message(got)


async def test_a_permission_lasts_the_seconds_asked_and_a_bad_number_means_the_default(
    cosmos: Master,
) -> None:
    assert (await cosmos.call("POST", "/dbs/d1/users", {"id": "u1"})).status_code == 201
    body = {"id": "p1", "permissionMode": "Read", "resource": "dbs/d1"}
    headers = {"x-ms-documentdb-expiry-seconds": "soon"}
    made = await cosmos.send(
        "POST", "/dbs/d1/users/u1/permissions", "permissions", "dbs/d1/users/u1", body, headers
    )
    assert made.status_code == 201, made.text
    token = made.json()["_token"]
    payload = token.split(".")[0]
    padded = payload + "=" * (-len(payload) % 4)
    life = json.loads(base64.urlsafe_b64decode(padded))["exp"] - int(datetime.now(UTC).timestamp())
    assert 17000 < life <= 18000


async def test_an_entra_token_for_the_cosmos_audience_is_accepted(
    cosmos: Master, cloud_settings: Settings
) -> None:
    claims = {"key": f"cosmos-{ACCOUNT}", "aud": azure_cosmos_auth.AUDIENCE}
    token = tokens.issue(server_secret(cloud_settings), "azure", claims, datetime.now(UTC))
    got = await with_header(cosmos, "GET", f"{DB}/colls", signed_as("aad", token))
    assert got.status_code == 200, got.text


async def test_an_entra_token_that_is_not_right_is_refused(
    cosmos: Master, cloud_settings: Settings
) -> None:
    now = datetime.now(UTC)
    other = tokens.issue(
        server_secret(cloud_settings),
        "azure",
        {"key": f"cosmos-{ACCOUNT}", "aud": "https://other.example"},
        now,
    )
    wrong = await with_header(cosmos, "GET", f"{DB}/colls", signed_as("aad", other))
    assert wrong.status_code == 401
    assert "another resource" in message(wrong)
    gone = tokens.issue(
        server_secret(cloud_settings),
        "azure",
        {"key": "cosmos-ghost", "aud": azure_cosmos_auth.AUDIENCE},
        now,
    )
    missing = await with_header(cosmos, "GET", f"{DB}/colls", signed_as("aad", gone))
    assert missing.status_code == 401
    assert "is gone" in message(missing)
    junk = await with_header(cosmos, "GET", f"{DB}/colls", signed_as("aad", "not-a-token"))
    assert junk.status_code == 401


async def test_a_master_call_names_an_account_it_can_open(cosmos: Master, cloud: FastAPI) -> None:
    no_dot = await cosmos.send("GET", "/dbs", "dbs", "", None, {"host": "localhost:8200"})
    assert no_dot.status_code == 401
    assert "is not known" in message(no_dot)
    async with cloud.state.sessions.begin() as session:
        session.add(CloudKey(id="cosmos-nodb", cloud=azure_cosmos_auth.KIND, settings={}))
        session.add(
            CloudKey(
                id="cosmos-nosecret",
                cloud=azure_cosmos_auth.KIND,
                settings={"databases": ""},
                secret=None,
            )
        )
    for name in ("nodb", "nosecret"):
        other = Master(cosmos.http, b"m" * 64, name)
        refused = await other.call("GET", "/dbs")
        assert refused.status_code == 401, name
        assert "is not known" in message(refused)


async def test_an_authorization_of_another_type_is_refused(cosmos: Master) -> None:
    got = await with_header(cosmos, "GET", "/dbs", signed_as("other", "x"))
    assert got.status_code == 401
    assert "no type of master, resource or aad" in message(got)
