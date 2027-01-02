"""Google's Secret Manager calls over REST, in process: secrets, versions, backups, operations."""

import base64
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud import secret_store, tokens
from app.cloud.keys import make_azure, make_google
from app.cloud.secrets import google_backups, google_secrets
from app.cloud.secrets.google_values import crc32c
from app.config import Settings
from app.models import CloudSecret, CloudSecretVersion

from .conftest import SECRET
from .secrets_support import jwt

API = "https://secretmanager.googleapis.com/"
PROJECT = "p1"
BASE = f"/v1/projects/{PROJECT}"
REGION = "us-east-1"


class Google:
    """Sends REST calls with a bearer token made from the key file of a service account."""

    def __init__(self, http: httpx.AsyncClient, key: dict[str, Any]) -> None:
        self.http = http
        self.key = key
        private = serialization.load_pem_private_key(key["private_key"].encode(), None)
        assert isinstance(private, rsa.RSAPrivateKey)
        self.private = private
        self.token = self.sign(API, datetime.now(UTC))

    def sign(self, audience: str, now: datetime) -> str:
        header = {"alg": "RS256", "typ": "JWT", "kid": self.key["private_key_id"]}
        claims = {
            "iss": self.key["client_email"],
            "sub": self.key["client_email"],
            "aud": audience,
            "iat": int(now.timestamp()),
            "exp": int((now + timedelta(minutes=30)).timestamp()),
        }
        return jwt(self.private, header, claims)

    async def send(
        self,
        method: str,
        path: str,
        *,
        body: object = None,
        query: dict[str, Any] | None = None,
        raw: bytes | None = None,
        token: str | None = None,
    ) -> httpx.Response:
        bearer = self.token if token is None else token
        headers = {"authorization": f"Bearer {bearer}"}
        if raw is not None:
            return await self.http.request(method, path, content=raw, params=query, headers=headers)
        return await self.http.request(method, path, json=body, params=query, headers=headers)

    async def ok(
        self,
        method: str,
        path: str,
        *,
        body: object = None,
        query: dict[str, Any] | None = None,
        raw: bytes | None = None,
        token: str | None = None,
    ) -> dict[str, Any]:
        response = await self.send(method, path, body=body, query=query, raw=raw, token=token)
        assert response.status_code == 200, response.text
        return response.json()

    async def refused(
        self,
        method: str,
        path: str,
        *,
        body: object = None,
        query: dict[str, Any] | None = None,
        raw: bytes | None = None,
        token: str | None = None,
    ) -> tuple[int, str]:
        response = await self.send(method, path, body=body, query=query, raw=raw, token=token)
        assert response.status_code >= 400, response.text
        error = response.json()["error"]
        assert error["code"] == response.status_code
        return response.status_code, error["status"]


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def google(cloud: FastAPI, cloud_settings: Settings, http: httpx.AsyncClient) -> Google:
    async with cloud.state.sessions.begin() as session:
        text = await make_google(session, cloud_settings, "")
    return Google(http, json.loads(text))


@pytest.fixture
async def limited(cloud: FastAPI, cloud_settings: Settings, http: httpx.AsyncClient) -> Google:
    async with cloud.state.sessions.begin() as session:
        text = await make_google(session, cloud_settings, "app-")
    return Google(http, json.loads(text))


@pytest.fixture
async def shut(cloud: FastAPI, cloud_settings: Settings, http: httpx.AsyncClient) -> Google:
    """A key that may use no secret at all."""
    async with cloud.state.sessions.begin() as session:
        text = await make_google(session, cloud_settings, None)
    return Google(http, json.loads(text))


async def make(google: Google, secret_id: str, **body: object) -> dict[str, Any]:
    return await google.ok(
        "POST",
        f"{BASE}/secrets",
        query={"secretId": secret_id},
        body={"replication": {"automatic": {}}} | body,
    )


async def add(google: Google, secret_id: str, data: bytes) -> dict[str, Any]:
    payload = {"payload": {"data": b64(data)}}
    return await google.ok("POST", f"{BASE}/secrets/{secret_id}:addVersion", body=payload)


async def age(cloud: FastAPI, secret_id: str, **changes: object) -> None:
    """Sets a secret's times, as the clock would have them."""
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(CloudSecret).where(CloudSecret.name == secret_id))
        assert row is not None
        for field, value in changes.items():
            setattr(row, field, value)


async def test_a_call_needs_a_token_of_a_key_and_not_of_another_cloud(
    google: Google, cloud_settings: Settings, cloud: FastAPI
) -> None:
    status, name = await google.refused("GET", f"{BASE}/secrets", token="")
    assert (status, name) == (401, "UNAUTHENTICATED")
    status, name = await google.refused("GET", f"{BASE}/secrets", token="x.y.z")
    assert (status, name) == (401, "UNAUTHENTICATED")
    async with cloud.state.sessions.begin() as session:
        azure = await make_azure(session, cloud_settings, "")
    tenant = dict(line.split("=", 1) for line in azure.splitlines())
    token = tokens.issue(
        SECRET,
        "azure",
        {"key": tenant["AZURE_CLIENT_ID"]},
        datetime.now(UTC),
    )
    status, name = await google.refused("GET", f"{BASE}/secrets", token=token)
    assert (status, name) == (401, "UNAUTHENTICATED")
    issued = tokens.issue(
        SECRET,
        "google",
        {"key": "no-such-key"},
        datetime.now(UTC),
    )
    status, name = await google.refused("GET", f"{BASE}/secrets", token=issued)
    assert (status, name) == (401, "UNAUTHENTICATED")


async def test_a_self_signed_token_for_another_audience_is_refused(google: Google) -> None:
    token = google.sign("https://elsewhere.example/", datetime.now(UTC))
    status, name = await google.refused("GET", f"{BASE}/secrets", token=token)
    assert (status, name) == (401, "UNAUTHENTICATED")


async def test_a_token_from_our_token_address_opens_the_calls(
    google: Google, http: httpx.AsyncClient
) -> None:
    grant = jwt(
        google.private,
        {"alg": "RS256", "typ": "JWT", "kid": google.key["private_key_id"]},
        {
            "iss": google.key["client_email"],
            "aud": "https://oauth2.googleapis.com/token",
            "iat": int(datetime.now(UTC).timestamp()),
            "exp": int((datetime.now(UTC) + timedelta(minutes=10)).timestamp()),
        },
    )
    response = await http.post(
        "/google/token",
        data={"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": grant},
    )
    assert response.status_code == 200
    token = response.json()["access_token"]
    assert await google.ok("GET", f"{BASE}/secrets", token=token) == {
        "secrets": [],
        "totalSize": 0,
    }


async def test_a_secret_is_made_read_changed_and_removed(google: Google, cloud: FastAPI) -> None:
    made = await make(
        google,
        "one",
        labels={"env": "prod"},
        annotations={"note.x": "yes"},
        versionDestroyTtl="3600s",
        secretType="OTHER",
    )
    assert made["name"] == f"projects/{PROJECT}/secrets/one"
    assert made["labels"] == {"env": "prod"}
    assert made["versionDestroyTtl"] == "3600s"
    assert made["secretType"] == "OTHER"
    assert made["state"] == "STATE_ACTIVE"
    assert made["replication"] == {"automatic": {}}
    assert "expireTime" not in made
    got = await google.ok("GET", f"{BASE}/secrets/one")
    assert got["etag"] == made["etag"]
    patched = await google.ok(
        "PATCH",
        f"{BASE}/secrets/one",
        query={"updateMask": "labels,versionDestroyTtl,versionAliases"},
        body={
            "labels": {"env": "test"},
            "versionDestroyTtl": "1.5s",
            "etag": got["etag"],
        },
    )
    assert patched["labels"] == {"env": "test"}
    assert patched["versionDestroyTtl"] == "1.5s"
    assert patched["etag"] != got["etag"]
    await google.ok("DELETE", f"{BASE}/secrets/one", query={"etag": patched["etag"]})
    status, name = await google.refused("GET", f"{BASE}/secrets/one")
    assert (status, name) == (404, "NOT_FOUND")


async def test_a_deleted_name_can_be_made_again(google: Google) -> None:
    await make(google, "again")
    await google.ok("DELETE", f"{BASE}/secrets/again")
    await make(google, "again")
    assert (await google.ok("GET", f"{BASE}/secrets/again"))["name"].endswith("/again")


async def test_a_secret_made_twice_is_refused(google: Google) -> None:
    await make(google, "dup")
    status, name = await google.refused(
        "POST", f"{BASE}/secrets", query={"secretId": "dup"}, body={}
    )
    assert (status, name) == (409, "ALREADY_EXISTS")


async def test_a_secret_that_expired_is_gone_at_the_next_read(
    google: Google, cloud: FastAPI
) -> None:
    await make(google, "soon", ttl="3600s")
    assert "expireTime" in await google.ok("GET", f"{BASE}/secrets/soon")
    past = datetime.now(UTC) - timedelta(seconds=1)
    await age(cloud, "soon", expires_at=past, purge_at=past)
    status, name = await google.refused("GET", f"{BASE}/secrets/soon")
    assert (status, name) == (404, "NOT_FOUND")
    again = await google.ok("POST", f"{BASE}/secrets", query={"secretId": "soon"}, body={})
    assert again["name"].endswith("/soon")


async def test_an_expiry_is_set_and_cleared_by_patch(google: Google) -> None:
    await make(google, "timed", expireTime="2099-01-01T00:00:00.5Z")
    got = await google.ok("GET", f"{BASE}/secrets/timed")
    assert got["expireTime"] == "2099-01-01T00:00:00.500000Z"
    cleared = await google.ok(
        "PATCH", f"{BASE}/secrets/timed", query={"updateMask": "expireTime"}, body={}
    )
    assert "expireTime" not in cleared
    later = await google.ok(
        "PATCH", f"{BASE}/secrets/timed", query={"updateMask": "ttl"}, body={"ttl": "60s"}
    )
    assert "expireTime" in later
    assert later["name"].endswith("/timed")


async def test_secret_names_and_bodies_that_are_not_valid_are_refused(google: Google) -> None:
    cases: list[tuple[str, str, dict[str, Any], str]] = [
        ("", f"{BASE}/secrets", {}, "missing"),
        ("a%00b", f"{BASE}/secrets", {}, "nul"),
        ("x" * 256, f"{BASE}/secrets", {}, "long"),
        ("bad.name", f"{BASE}/secrets", {}, "dot"),
    ]
    for secret_id, path, body, label in cases:
        query = {"secretId": secret_id} if secret_id else {}
        status, name = await google.refused("POST", path, query=query, body=body)
        assert (status, name) == (400, "INVALID_ARGUMENT"), label
    for body, label in [
        ({"unknownField": 1}, "unknown"),
        ({"labels": {"Bad Key": "x"}}, "label key"),
        ({"labels": {"k": "has space"}}, "label value"),
        ({"labels": {f"k{i}": "v" for i in range(65)}}, "too many labels"),
        ({"annotations": {"-bad": "x"}}, "annotation key"),
        ({"annotations": {"k": "v" * 17000}}, "annotations too big"),
        ({"labels": "not a map"}, "labels type"),
        ({"versionDestroyTtl": "soon"}, "duration"),
        ({"versionDestroyTtl": "-3s"}, "negative duration"),
        ({"secretType": "NOPE"}, "secret type"),
        ({"secretType": ["OTHER"]}, "secret type list"),
        ({"expireTime": "yesterday"}, "time"),
        ({"expireTime": "2001-02-30T00:00:00Z"}, "not a real time"),
        ({"expireTime": "2000-01-01T00:00:00Z"}, "past expiry"),
        ({"expireTime": "2099-01-01T00:00:00Z", "ttl": "60s"}, "two expiries"),
        ({"versionAliases": {"a": "1"}}, "alias before a version"),
        ({"replication": {"nope": {}}}, "replication field"),
        ({"replication": "automatic"}, "replication type"),
        ({"replication": {"automatic": 3}}, "automatic type"),
        ({"replication": {"automatic": {"customerManagedEncryption": {}}}}, "cmek"),
        ({"replication": {"userManaged": {"replicas": []}}}, "user managed"),
        ({"topics": [{"name": "projects/p/topics/t"}]}, "topics"),
        ({"rotation": {"rotationPeriod": "3600s"}}, "rotation"),
        ({"tags": {"1/env": "prod"}}, "tags"),
    ]:
        status, name = await google.refused(
            "POST", f"{BASE}/secrets", query={"secretId": "valid"}, body=body
        )
        expected = 501 if label in ("cmek", "user managed", "topics", "rotation", "tags") else 400
        assert status == expected, label
        assert name in ("INVALID_ARGUMENT", "UNIMPLEMENTED"), label


async def test_a_body_that_is_not_a_json_object_is_refused(google: Google) -> None:
    status, name = await google.refused(
        "POST", f"{BASE}/secrets", query={"secretId": "raw"}, raw=b"{not json"
    )
    assert (status, name) == (400, "INVALID_ARGUMENT")
    status, name = await google.refused(
        "POST", f"{BASE}/secrets", query={"secretId": "raw"}, raw=b"[1, 2]"
    )
    assert (status, name) == (400, "INVALID_ARGUMENT")
    await google.ok("POST", f"{BASE}/secrets", query={"secretId": "empty"}, raw=b"")


async def test_a_patch_without_a_mask_or_with_a_bad_one_is_refused(google: Google) -> None:
    await make(google, "masked")
    for query in [{}, {"updateMask": " , "}, {"updateMask": "nope"}]:
        status, name = await google.refused("PATCH", f"{BASE}/secrets/masked", query=query, body={})
        assert (status, name) == (400, "INVALID_ARGUMENT")
    for field in ["replication", "secretType"]:
        status, name = await google.refused(
            "PATCH", f"{BASE}/secrets/masked", query={"updateMask": field}, body={}
        )
        assert (status, name) == (400, "INVALID_ARGUMENT")
    status, name = await google.refused(
        "PATCH", f"{BASE}/secrets/masked", query={"updateMask": "rotation"}, body={}
    )
    assert (status, name) == (501, "UNIMPLEMENTED")


async def test_an_etag_that_is_old_is_refused_by_patch_and_delete(google: Google) -> None:
    made = await make(google, "tagged")
    status, name = await google.refused(
        "PATCH",
        f"{BASE}/secrets/tagged",
        query={"updateMask": "labels"},
        body={"labels": {"a": "b"}, "etag": "old"},
    )
    assert (status, name) == (409, "ABORTED")
    status, name = await google.refused("DELETE", f"{BASE}/secrets/tagged", query={"etag": "old"})
    assert (status, name) == (409, "ABORTED")
    await google.ok("DELETE", f"{BASE}/secrets/tagged", query={"etag": made["etag"]})


async def test_versions_are_added_read_listed_and_accessed(google: Google) -> None:
    await make(google, "vault")
    first = await add(google, "vault", b"one")
    assert first["name"] == f"projects/{PROJECT}/secrets/vault/versions/1"
    assert first["state"] == "ENABLED"
    assert first["clientSpecifiedPayloadChecksum"] is False
    await add(google, "vault", b"two")
    crc = str(crc32c(b"three"))
    third = await google.ok(
        "POST",
        f"{BASE}/secrets/vault:addVersion",
        body={"payload": {"data": b64(b"three"), "dataCrc32c": crc}},
    )
    assert third["clientSpecifiedPayloadChecksum"] is True
    access = await google.ok("GET", f"{BASE}/secrets/vault/versions/latest:access")
    assert access["name"].endswith("/versions/3")
    assert base64.b64decode(access["payload"]["data"]) == b"three"
    assert access["payload"]["dataCrc32c"] == crc
    old = await google.ok("GET", f"{BASE}/secrets/vault/versions/1:access")
    assert base64.b64decode(old["payload"]["data"]) == b"one"
    page = await google.ok("GET", f"{BASE}/secrets/vault/versions", query={"pageSize": 2})
    assert [item["name"][-1] for item in page["versions"]] == ["3", "2"]
    assert page["totalSize"] == 3
    rest = await google.ok(
        "GET", f"{BASE}/secrets/vault/versions", query={"pageToken": page["nextPageToken"]}
    )
    assert [item["name"][-1] for item in rest["versions"]] == ["1"]
    assert "nextPageToken" not in rest
    only = await google.ok(
        "GET", f"{BASE}/secrets/vault/versions", query={"filter": 'state = "ENABLED"'}
    )
    assert len(only["versions"]) == 3
    assert "totalSize" not in only


async def test_a_version_payload_that_is_not_right_is_refused(google: Google) -> None:
    await make(google, "checked")
    for body in [
        {},
        {"payload": "text"},
        {"payload": {}},
        {"payload": {"data": "!!!"}},
        {"payload": {"data": 7}},
        {"payload": {"data": b64(b"x"), "extra": 1}},
        {"payload": {"data": b64(b"x"), "dataCrc32c": "1"}},
        {"payload": {"data": b64(b"x" * 65537)}},
        {"payload": {"data": b64(b"x")}, "other": 1},
    ]:
        status, name = await google.refused("POST", f"{BASE}/secrets/checked:addVersion", body=body)
        assert (status, name) == (400, "INVALID_ARGUMENT"), body


async def test_payload_bytes_are_read_in_standard_or_url_safe_base64(google: Google) -> None:
    await make(google, "bytes")
    urlsafe = base64.urlsafe_b64encode(b"\xfb\xff").decode()
    await google.ok("POST", f"{BASE}/secrets/bytes:addVersion", body={"payload": {"data": urlsafe}})
    access = await google.ok("GET", f"{BASE}/secrets/bytes/versions/1:access")
    assert base64.b64decode(access["payload"]["data"]) == b"\xfb\xff"
    await google.ok("POST", f"{BASE}/secrets/bytes:addVersion", body={"payload": {"data": ""}})
    empty = await google.ok("GET", f"{BASE}/secrets/bytes/versions/2:access")
    assert empty["payload"]["data"] == ""


async def test_a_version_can_be_disabled_enabled_and_destroyed(google: Google) -> None:
    await make(google, "states")
    await add(google, "states", b"a")
    disabled = await google.ok("POST", f"{BASE}/secrets/states/versions/1:disable", body={})
    assert disabled["state"] == "DISABLED"
    status, name = await google.refused("GET", f"{BASE}/secrets/states/versions/1:access")
    assert (status, name) == (400, "FAILED_PRECONDITION")
    enabled = await google.ok("POST", f"{BASE}/secrets/states/versions/1:enable", body={})
    assert enabled["state"] == "ENABLED"
    destroyed = await google.ok("POST", f"{BASE}/secrets/states/versions/1:destroy", body={})
    assert destroyed["state"] == "DESTROYED"
    assert "destroyTime" in destroyed
    status, name = await google.refused("GET", f"{BASE}/secrets/states/versions/1:access")
    assert (status, name) == (400, "FAILED_PRECONDITION")
    status, name = await google.refused("POST", f"{BASE}/secrets/states/versions/1:enable", body={})
    assert (status, name) == (400, "FAILED_PRECONDITION")
    status, name = await google.refused(
        "POST", f"{BASE}/secrets/states/versions/1:destroy", body={}
    )
    assert (status, name) == (400, "FAILED_PRECONDITION")
    status, name = await google.refused("GET", f"{BASE}/secrets/states/versions/9")
    assert (status, name) == (404, "NOT_FOUND")
    status, name = await google.refused("GET", f"{BASE}/secrets/states/versions/0")
    assert (status, name) == (404, "NOT_FOUND")


async def test_a_delayed_destroy_is_disabled_and_then_gone(google: Google, cloud: FastAPI) -> None:
    await make(google, "later", versionDestroyTtl="3600s")
    await add(google, "later", b"keep")
    delayed = await google.ok("POST", f"{BASE}/secrets/later/versions/1:destroy", body={})
    assert delayed["state"] == "DISABLED"
    assert "scheduledDestroyTime" in delayed
    status, name = await google.refused("GET", f"{BASE}/secrets/later/versions/1:access")
    assert (status, name) == (400, "FAILED_PRECONDITION")
    async with cloud.state.sessions.begin() as session:
        version = await session.scalar(select(CloudSecretVersion))
        assert version is not None
        version.settings = version.settings | {
            "scheduled_destroy_time": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
        }
    gone = await google.ok("GET", f"{BASE}/secrets/later/versions/1")
    assert gone["state"] == "DESTROYED"
    assert "destroyTime" in gone
    status, name = await google.refused("GET", f"{BASE}/secrets/later/versions/1:access")
    assert (status, name) == (400, "FAILED_PRECONDITION")
    status, name = await google.refused("POST", f"{BASE}/secrets/later/versions/1:enable", body={})
    assert (status, name) == (400, "FAILED_PRECONDITION")


async def test_a_version_with_a_due_destroy_loses_its_value_in_the_loop(
    google: Google, cloud: FastAPI
) -> None:
    await make(google, "loop", versionDestroyTtl="10s")
    await add(google, "loop", b"x")
    await google.ok("POST", f"{BASE}/secrets/loop/versions/1:destroy", body={})
    later = datetime.now(UTC) + timedelta(days=1)
    async with cloud.state.sessions.begin() as session:
        version = await session.scalar(select(CloudSecretVersion))
        assert version is not None
        version.settings = version.settings | {"scheduled_destroy_time": later.isoformat()}
    async with cloud.state.sessions.begin() as session:
        await secret_store.purge(session, later + timedelta(seconds=1))
    async with cloud.state.sessions.begin() as session:
        version = await session.scalar(select(CloudSecretVersion))
        assert version is not None and version.value is None


async def test_a_version_etag_that_is_old_is_refused(google: Google) -> None:
    await make(google, "versioned")
    await add(google, "versioned", b"v")
    status, name = await google.refused(
        "POST", f"{BASE}/secrets/versioned/versions/1:disable", body={"etag": "stale"}
    )
    assert (status, name) == (409, "ABORTED")
    version = await google.ok("GET", f"{BASE}/secrets/versioned/versions/1")
    await google.ok(
        "POST",
        f"{BASE}/secrets/versioned/versions/1:disable",
        body={"etag": version["etag"]},
    )
    status, name = await google.refused(
        "POST", f"{BASE}/secrets/versioned/versions/1:enable", body={"other": 1}
    )
    assert (status, name) == (400, "INVALID_ARGUMENT")


async def test_aliases_name_versions_and_are_checked(google: Google) -> None:
    await make(google, "aliased")
    await add(google, "aliased", b"a")
    await add(google, "aliased", b"b")
    patched = await google.ok(
        "PATCH",
        f"{BASE}/secrets/aliased",
        query={"updateMask": "versionAliases"},
        body={
            "versionAliases": {
                "stable": f"projects/{PROJECT}/secrets/aliased/versions/1",
                "new2": "2",
            }
        },
    )
    assert patched["versionAliases"]["stable"].endswith("/versions/1")
    access = await google.ok("GET", f"{BASE}/secrets/aliased/versions/stable:access")
    assert base64.b64decode(access["payload"]["data"]) == b"a"
    got = await google.ok("GET", f"{BASE}/secrets/aliased/versions/new2")
    assert got["name"].endswith("/versions/2")
    for aliases in [
        {"latest": "1"},
        {"1bad": "1"},
        {"x": "9"},
        {"x": "nope"},
        {"x": f"projects/{PROJECT}/secrets/other/versions/1"},
        {"x": "0"},
        ["list"],
        {f"a{i}": "1" for i in range(51)},
    ]:
        status, name = await google.refused(
            "PATCH",
            f"{BASE}/secrets/aliased",
            query={"updateMask": "versionAliases"},
            body={"versionAliases": aliases},
        )
        assert status == 400 or (status, name) == (404, "NOT_FOUND"), aliases
    cleared = await google.ok(
        "PATCH", f"{BASE}/secrets/aliased", query={"updateMask": "versionAliases"}, body={}
    )
    assert "versionAliases" not in cleared


async def test_an_alias_to_a_version_that_is_missing_is_not_found(google: Google) -> None:
    await make(google, "empty")
    status, name = await google.refused(
        "PATCH",
        f"{BASE}/secrets/empty",
        query={"updateMask": "versionAliases"},
        body={"versionAliases": {"x": "1"}},
    )
    assert (status, name) == (404, "NOT_FOUND")
    status, name = await google.refused("GET", f"{BASE}/secrets/empty/versions/latest")
    assert (status, name) == (404, "NOT_FOUND")
    status, name = await google.refused("GET", f"{BASE}/secrets/empty/versions/9")
    assert (status, name) == (404, "NOT_FOUND")


async def test_secrets_are_listed_newest_first_with_a_filter_and_paging(google: Google) -> None:
    for name in ["alpha", "beta", "gamma"]:
        await make(google, name, labels={"team": "core" if name != "beta" else "ops"})
    page = await google.ok("GET", f"{BASE}/secrets", query={"pageSize": 2})
    assert [item["name"].rsplit("/", 1)[1] for item in page["secrets"]] == ["gamma", "beta"]
    assert page["totalSize"] == 3
    rest = await google.ok(
        "GET", f"{BASE}/secrets", query={"pageToken": page["nextPageToken"], "pageSize": 2}
    )
    assert [item["name"].rsplit("/", 1)[1] for item in rest["secrets"]] == ["alpha"]
    assert "nextPageToken" not in rest
    filtered = await google.ok(
        "GET", f"{BASE}/secrets", query={"filter": "labels.team:cor AND NOT name = x"}
    )
    assert len(filtered["secrets"]) == 2
    assert "totalSize" not in filtered
    ops = await google.ok("GET", f"{BASE}/secrets", query={"filter": "labels.team=ops"})
    assert [item["name"].rsplit("/", 1)[1] for item in ops["secrets"]] == ["beta"]
    status, name = await google.refused(
        "GET", f"{BASE}/secrets", query={"pageToken": page["nextPageToken"] + "x"}
    )
    assert (status, name) == (400, "INVALID_ARGUMENT")
    status, name = await google.refused("GET", f"{BASE}/secrets", query={"pageSize": "x"})
    assert (status, name) == (400, "INVALID_ARGUMENT")
    status, name = await google.refused("GET", f"{BASE}/secrets", query={"pageSize": -1})
    assert (status, name) == (400, "INVALID_ARGUMENT")
    status, name = await google.refused("GET", f"{BASE}/secrets", query={"filter": "oops"})
    assert (status, name) == (400, "INVALID_ARGUMENT")


async def test_a_page_token_of_another_list_is_refused(google: Google) -> None:
    await make(google, "one")
    await make(google, "two")
    page = await google.ok("GET", f"{BASE}/secrets", query={"pageSize": 1})
    await add(google, "one", b"x")
    status, name = await google.refused(
        "GET", f"{BASE}/secrets/one/versions", query={"pageToken": page["nextPageToken"]}
    )
    assert (status, name) == (400, "INVALID_ARGUMENT")


async def test_the_key_sees_only_its_prefix_and_is_refused_elsewhere(
    google: Google, limited: Google, shut: Google
) -> None:
    await make(google, "app-one")
    await make(google, "other")
    listed = await limited.ok("GET", f"{BASE}/secrets")
    assert [item["name"].rsplit("/", 1)[1] for item in listed["secrets"]] == ["app-one"]
    status, name = await limited.refused("GET", f"{BASE}/secrets/other")
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused("GET", f"{BASE}/secrets/missing-one")
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused(
        "POST", f"{BASE}/secrets", query={"secretId": "other2"}, body={}
    )
    assert (status, name) == (403, "PERMISSION_DENIED")
    await make(limited, "app-two")
    status, name = await limited.refused(
        "POST", f"{BASE}/secrets", query={"secretId": "app-two"}, body={}
    )
    assert (status, name) == (409, "ALREADY_EXISTS")
    assert await shut.ok("GET", f"{BASE}/secrets") == {"secrets": [], "totalSize": 0}
    status, name = await shut.refused("GET", f"{BASE}/secrets/app-one")
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused(
        "PATCH", f"{BASE}/secrets/other", query={"updateMask": "labels"}, body={}
    )
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused("DELETE", f"{BASE}/secrets/other")
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused(
        "POST", f"{BASE}/secrets/other:addVersion", body={"payload": {"data": ""}}
    )
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused("GET", f"{BASE}/secrets/other/versions/1:access")
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused("GET", f"{BASE}/secrets/other/versions")
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused("GET", f"{BASE}/secrets/other/versions/1")
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused("POST", f"{BASE}/secrets/other/versions/1:enable", body={})
    assert (status, name) == (403, "PERMISSION_DENIED")


async def test_the_regional_scope_is_separate_and_only_our_location_is_served(
    google: Google,
) -> None:
    here = f"{BASE}/locations/{REGION}"
    await make(google, "site")
    made = await google.ok(
        "POST",
        f"{here}/secrets",
        query={"secretId": "site"},
        body={"labels": {"r": "yes"}},
    )
    assert made["name"] == f"projects/{PROJECT}/locations/{REGION}/secrets/site"
    assert "replication" not in made
    listed = await google.ok("GET", f"{here}/secrets")
    assert [item["name"].rsplit("/", 1)[1] for item in listed["secrets"]] == ["site"]
    global_list = await google.ok("GET", f"{BASE}/secrets")
    assert [item["name"].rsplit("/", 1)[1] for item in global_list["secrets"]] == ["site"]
    await google.ok(
        "POST", f"{here}/secrets/site:addVersion", body={"payload": {"data": b64(b"r")}}
    )
    access = await google.ok("GET", f"{here}/secrets/site/versions/latest:access")
    assert base64.b64decode(access["payload"]["data"]) == b"r"
    status, name = await google.refused("GET", f"{BASE}/locations/elsewhere/secrets")
    assert (status, name) == (404, "NOT_FOUND")
    status, name = await google.refused("GET", f"{BASE}/locations/elsewhere")
    assert (status, name) == (404, "NOT_FOUND")
    location = await google.ok("GET", f"{BASE}/locations/{REGION}")
    assert location == {
        "name": f"projects/{PROJECT}/locations/{REGION}",
        "locationId": REGION,
        "displayName": REGION,
        "labels": {},
        "metadata": {},
    }
    locations = await google.ok("GET", f"{BASE}/locations")
    assert [item["locationId"] for item in locations["locations"]] == [REGION]
    only = await google.ok("GET", f"{BASE}/locations", query={"filter": "displayName=tokyo"})
    assert only["locations"] == []


async def test_rotation_and_access_policies_are_refused_as_not_built(google: Google) -> None:
    await make(google, "policy")
    for verb, method in [
        ("rotateSecret", "POST"),
        ("enableManagedRotation", "POST"),
        ("getIamPolicy", "GET"),
        ("setIamPolicy", "POST"),
        ("testIamPermissions", "POST"),
    ]:
        status, name = await google.refused(method, f"{BASE}/secrets/policy:{verb}", body={})
        assert (status, name) == (501, "UNIMPLEMENTED"), verb


async def test_an_address_that_does_not_exist_is_not_found(google: Google) -> None:
    for method, path in [
        ("GET", f"{BASE}/secrets/one/extra/more"),
        ("GET", f"{BASE}/secrets/one/versions/1/extra"),
        ("GET", f"{BASE}/nothing"),
        ("GET", f"{BASE}/secrets/one:wrongverb"),
        ("GET", f"{BASE}/secrets/one:addVersion"),
        ("PUT", f"{BASE}/secrets"),
        ("GET", "/v1/projects/bad@project/secrets"),
        ("GET", f"{BASE}/locations/bad%2Fname/secrets"),
        ("GET", f"{BASE}/backups"),
        ("GET", f"{BASE}/operations"),
        ("GET", f"{BASE}/secrets/bad%00name"),
    ]:
        status, name = await google.refused(method, path)
        assert status in (400, 404), path
        assert name in ("NOT_FOUND", "INVALID_ARGUMENT"), path


async def test_a_backup_copies_a_secret_and_can_be_restored(google: Google) -> None:
    here = f"{BASE}/locations/{REGION}"
    await make(google, "source", labels={"a": "b"})
    await add(google, "source", b"one")
    await add(google, "source", b"two")
    await google.ok("POST", f"{BASE}/secrets/source/versions/2:destroy", body={})
    made = await google.ok(
        "POST",
        f"{here}/backups",
        query={"backupId": "copy"},
        body={"sourceSecret": f"projects/{PROJECT}/secrets/source", "labels": {"why": "test"}},
    )
    assert made["done"] is True
    backup = made["response"]
    assert backup["@type"].endswith("Backup")
    assert backup["versionCount"] == 1
    assert backup["labels"] == {"why": "test"}
    assert backup["name"] == f"projects/{PROJECT}/locations/{REGION}/backups/copy"
    got = await google.ok("GET", f"{here}/backups/copy")
    assert got["sourceSecret"] == f"projects/{PROJECT}/secrets/source"
    listed = await google.ok("GET", f"{here}/backups", query={"pageSize": 1})
    assert [item["name"].rsplit("/", 1)[1] for item in listed["backups"]] == ["copy"]
    assert "nextPageToken" not in listed
    restored = await google.ok(
        "POST",
        f"{here}/backups/copy:restore",
        body={
            "destinationSecretId": "restored",
            "destinationSecretParent": f"projects/{PROJECT}",
        },
    )
    assert restored["response"]["name"] == f"projects/{PROJECT}/secrets/restored"
    assert restored["response"]["labels"] == {"a": "b"}
    access = await google.ok("GET", f"{BASE}/secrets/restored/versions/1:access")
    assert base64.b64decode(access["payload"]["data"]) == b"one"
    destroyed = await google.ok("GET", f"{BASE}/secrets/restored/versions/2")
    assert destroyed["state"] == "DESTROYED"
    patched = await google.ok(
        "PATCH",
        f"{here}/backups/copy",
        query={"updateMask": "labels"},
        body={"labels": {"now": "x"}},
    )
    assert patched["response"]["labels"] == {"now": "x"}
    operation = await google.ok("GET", f"{here}/operations/{made['name'].rsplit('/', 1)[1]}")
    assert operation["name"] == made["name"]
    operations = await google.ok("GET", f"{here}/operations", query={"pageSize": 1})
    assert len(operations["operations"]) == 1
    assert "nextPageToken" in operations
    pages = await google.ok(
        "GET", f"{here}/operations", query={"pageToken": operations["nextPageToken"]}
    )
    assert len(pages["operations"]) >= 1
    status, name = await google.refused(
        "POST", f"{here}/operations/{made['name'].rsplit('/', 1)[1]}:cancel", body={}
    )
    assert (status, name) == (400, "FAILED_PRECONDITION")
    status, name = await google.refused("GET", f"{here}/operations/none")
    assert (status, name) == (404, "NOT_FOUND")
    deleted = await google.ok("DELETE", f"{here}/backups/copy")
    assert deleted["response"]["@type"].endswith("Empty")
    status, name = await google.refused("GET", f"{here}/backups/copy")
    assert (status, name) == (404, "NOT_FOUND")


async def test_backup_calls_refuse_what_is_wrong(google: Google) -> None:
    here = f"{BASE}/locations/{REGION}"
    await make(google, "src")
    await make(google, "dst")
    await google.ok(
        "POST",
        f"{here}/backups",
        query={"backupId": "b1"},
        body={"sourceSecret": f"projects/{PROJECT}/secrets/src"},
    )
    cases: list[tuple[str, str, dict[str, Any], dict[str, str] | None, tuple[int, str]]] = [
        (
            "POST",
            f"{here}/backups",
            {"sourceSecret": f"projects/{PROJECT}/secrets/src"},
            None,
            (400, "INVALID_ARGUMENT"),
        ),
        (
            "POST",
            f"{here}/backups",
            {"sourceSecret": "nope"},
            {"backupId": "b2"},
            (400, "INVALID_ARGUMENT"),
        ),
        (
            "POST",
            f"{here}/backups",
            {"sourceSecret": f"projects/{PROJECT}/secrets/missing"},
            {"backupId": "b2"},
            (404, "NOT_FOUND"),
        ),
        (
            "POST",
            f"{here}/backups",
            {"sourceSecret": f"projects/{PROJECT}/secrets/src"},
            {"backupId": "b1"},
            (409, "ALREADY_EXISTS"),
        ),
        (
            "POST",
            f"{here}/backups",
            {"sourceSecret": f"projects/{PROJECT}/secrets/src", "extra": 1},
            {"backupId": "b3"},
            (400, "INVALID_ARGUMENT"),
        ),
        (
            "POST",
            f"{here}/backups",
            {"sourceSecret": "projects/other/secrets/src"},
            {"backupId": "b4"},
            (404, "NOT_FOUND"),
        ),
        (
            "POST",
            f"{here}/backups",
            {"sourceSecret": f"projects/{PROJECT}/locations/elsewhere/secrets/src"},
            {"backupId": "b5"},
            (404, "NOT_FOUND"),
        ),
        (
            "POST",
            f"{BASE}/backups",
            {"sourceSecret": f"projects/{PROJECT}/secrets/src"},
            {"backupId": "b6"},
            (404, "NOT_FOUND"),
        ),
        (
            "POST",
            f"{here}/backups/b1:restore",
            {"destinationSecretId": "dst", "destinationSecretParent": f"projects/{PROJECT}"},
            None,
            (409, "ALREADY_EXISTS"),
        ),
        (
            "POST",
            f"{here}/backups/b1:restore",
            {"destinationSecretParent": f"projects/{PROJECT}"},
            None,
            (400, "INVALID_ARGUMENT"),
        ),
        (
            "POST",
            f"{here}/backups/b1:restore",
            {"destinationSecretId": "x"},
            None,
            (400, "INVALID_ARGUMENT"),
        ),
        (
            "POST",
            f"{here}/backups/b1:restore",
            {"destinationSecretId": "x", "destinationSecretParent": "bad"},
            None,
            (400, "INVALID_ARGUMENT"),
        ),
        (
            "POST",
            f"{here}/backups/b1:restore",
            {
                "destinationSecretId": "x",
                "destinationSecretParent": f"projects/{PROJECT}/locations/elsewhere",
            },
            None,
            (404, "NOT_FOUND"),
        ),
        (
            "POST",
            f"{here}/backups/b1:restore",
            {
                "destinationSecretId": "x",
                "destinationSecretParent": f"projects/{PROJECT}",
                "kmsKeyName": "k",
            },
            None,
            (501, "UNIMPLEMENTED"),
        ),
        (
            "PATCH",
            f"{here}/backups/b1",
            {},
            {"updateMask": "versionCount"},
            (400, "INVALID_ARGUMENT"),
        ),
        ("PATCH", f"{here}/backups/b1", {}, None, (400, "INVALID_ARGUMENT")),
        (
            "PATCH",
            f"{here}/backups/b1",
            {"etag": "old"},
            {"updateMask": "labels"},
            (409, "ABORTED"),
        ),
        ("DELETE", f"{here}/backups/b1", {}, {"etag": "old"}, (409, "ABORTED")),
        ("GET", f"{here}/backups/none", {}, None, (404, "NOT_FOUND")),
        ("GET", f"{here}/backups", {}, {"orderBy": "nope"}, (400, "INVALID_ARGUMENT")),
        ("GET", f"{here}/backups", {}, {"filter": "oops"}, (400, "INVALID_ARGUMENT")),
        ("GET", f"{here}/backups", {}, {"pageToken": "bad"}, (400, "INVALID_ARGUMENT")),
        ("POST", f"{here}/operations/none:cancel", {}, None, (404, "NOT_FOUND")),
        ("GET", f"{here}/operations", {}, {"pageToken": "bad"}, (400, "INVALID_ARGUMENT")),
        ("GET", f"{here}/operations", {}, {"filter": "name = x y ("}, (400, "INVALID_ARGUMENT")),
        ("GET", f"{BASE}/locations", {}, {"pageToken": "bad"}, (400, "INVALID_ARGUMENT")),
    ]
    for method, path, body, query, expected in cases:
        status, name = await google.refused(method, path, body=body or None, query=query)
        assert (status, name) == expected, (method, path, body)


async def test_the_backup_and_operation_lists_follow_the_key(
    google: Google, limited: Google
) -> None:
    here = f"{BASE}/locations/{REGION}"
    await make(google, "app-a")
    await make(google, "zz")
    for source in ["app-a", "zz"]:
        await google.ok(
            "POST",
            f"{here}/backups",
            query={"backupId": f"b-{source}"},
            body={"sourceSecret": f"projects/{PROJECT}/secrets/{source}"},
        )
    listed = await limited.ok("GET", f"{here}/backups")
    assert [item["sourceSecret"].rsplit("/", 1)[1] for item in listed["backups"]] == ["app-a"]
    ops = await limited.ok("GET", f"{here}/operations")
    assert len(ops["operations"]) == 1
    status, name = await limited.refused("GET", f"{here}/backups/b-zz")
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused(
        "POST",
        f"{here}/backups/b-zz:restore",
        body={"destinationSecretId": "app-r", "destinationSecretParent": f"projects/{PROJECT}"},
    )
    assert (status, name) == (403, "PERMISSION_DENIED")
    ordered = await google.ok(
        "GET", f"{here}/backups", query={"orderBy": "name desc", "pageSize": 1}
    )
    assert ordered["backups"][0]["name"].endswith("/b-zz")
    by_name = await google.ok("GET", f"{here}/backups", query={"orderBy": "create_time desc"})
    assert len(by_name["backups"]) == 2
    status, name = await google.refused(
        "GET", f"{here}/backups", query={"orderBy": "name sideways"}
    )
    assert (status, name) == (400, "INVALID_ARGUMENT")
    status, name = await google.refused(
        "GET", f"{here}/backups", query={"orderBy": "name desc extra"}
    )
    assert (status, name) == (400, "INVALID_ARGUMENT")


async def test_a_regional_secret_copy_keeps_its_versions_sealed_for_the_copy(
    google: Google, cloud: FastAPI
) -> None:
    here = f"{BASE}/locations/{REGION}"
    await google.ok(
        "POST",
        f"{here}/secrets",
        query={"secretId": "reg"},
        body={"replication": {"automatic": {}}},
    )
    await google.ok("POST", f"{here}/secrets/reg:addVersion", body={"payload": {"data": b64(b"z")}})
    await google.ok(
        "POST",
        f"{here}/backups",
        query={"backupId": "regcopy"},
        body={"sourceSecret": f"projects/{PROJECT}/locations/{REGION}/secrets/reg"},
    )
    async with cloud.state.sessions.begin() as session:
        rows = list(
            await session.scalars(select(CloudSecretVersion).order_by(CloudSecretVersion.id))
        )
    assert len(rows) == 2
    assert rows[0].value != rows[1].value
    await google.ok(
        "POST",
        f"{here}/backups/regcopy:restore",
        body={
            "destinationSecretId": "regback",
            "destinationSecretParent": f"projects/{PROJECT}/locations/{REGION}",
        },
    )
    access = await google.ok("GET", f"{here}/secrets/regback/versions/1:access")
    assert base64.b64decode(access["payload"]["data"]) == b"z"


async def test_annotations_change_and_the_destroy_ttl_can_be_cleared(google: Google) -> None:
    await make(google, "notes", annotations={"a": "b"}, versionDestroyTtl="5s")
    patched = await google.ok(
        "PATCH",
        f"{BASE}/secrets/notes",
        query={"updateMask": "annotations,versionDestroyTtl"},
        body={"annotations": {"c": "d"}},
    )
    assert patched["annotations"] == {"c": "d"}
    assert "versionDestroyTtl" not in patched


async def test_a_secret_made_at_the_same_moment_as_another_is_refused(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make(google, "race")

    async def unseen(*args: object) -> None:
        return None

    monkeypatch.setattr(google_secrets, "find_row", unseen)
    status, name = await google.refused(
        "POST", f"{BASE}/secrets", query={"secretId": "race"}, body={}
    )
    assert (status, name) == (409, "ALREADY_EXISTS")


async def test_a_backup_made_at_the_same_moment_as_another_is_refused(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = f"{BASE}/locations/{REGION}"
    await make(google, "raced")
    await google.ok(
        "POST",
        f"{here}/backups",
        query={"backupId": "twice"},
        body={"sourceSecret": f"projects/{PROJECT}/secrets/raced"},
    )

    async def unseen(*args: object) -> None:
        return None

    monkeypatch.setattr(google_backups, "_find_backup", unseen)
    status, name = await google.refused(
        "POST",
        f"{here}/backups",
        query={"backupId": "twice"},
        body={"sourceSecret": f"projects/{PROJECT}/secrets/raced"},
    )
    assert (status, name) == (409, "ALREADY_EXISTS")


async def test_a_listing_reads_on_through_batches_and_pages(
    google: Google, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(google_secrets, "BATCH", 2)
    for name in ["s1", "s2", "s3", "s4", "s5"]:
        await make(google, name)
    one = await google.ok(
        "GET", f"{BASE}/secrets", query={"filter": f"name = projects/{PROJECT}/secrets/s2"}
    )
    assert [item["name"].rsplit("/", 1)[1] for item in one["secrets"]] == ["s2"]
    page = await google.ok("GET", f"{BASE}/secrets", query={"filter": "name:s", "pageSize": 1})
    assert [item["name"].rsplit("/", 1)[1] for item in page["secrets"]] == ["s5"]
    rest = await google.ok(
        "GET",
        f"{BASE}/secrets",
        query={"filter": "name:s", "pageSize": 1, "pageToken": page["nextPageToken"]},
    )
    assert [item["name"].rsplit("/", 1)[1] for item in rest["secrets"]] == ["s4"]


async def test_backups_and_operations_can_be_filtered(google: Google, limited: Google) -> None:
    here = f"{BASE}/locations/{REGION}"
    await make(google, "app-src")
    await make(google, "zz-src")
    for source in ["app-src", "zz-src"]:
        await google.ok(
            "POST",
            f"{here}/backups",
            query={"backupId": f"b-{source}"},
            body={"sourceSecret": f"projects/{PROJECT}/secrets/{source}"},
        )
    only = await google.ok("GET", f"{here}/backups", query={"filter": "source_secret:zz"})
    assert [item["name"].rsplit("/", 1)[1] for item in only["backups"]] == ["b-zz-src"]
    everything = await google.ok("GET", f"{here}/operations", query={"filter": "name:*"})
    assert len(everything["operations"]) == 2
    nothing = await google.ok("GET", f"{here}/operations", query={"filter": "name:zzz"})
    assert nothing["operations"] == []
    status, name = await limited.refused(
        "POST",
        f"{here}/backups",
        query={"backupId": "nope"},
        body={"sourceSecret": f"projects/{PROJECT}/secrets/zz-src"},
    )
    assert (status, name) == (403, "PERMISSION_DENIED")
    status, name = await limited.refused(
        "POST",
        f"{here}/backups/b-app-src:restore",
        body={
            "destinationSecretId": "zz-copy",
            "destinationSecretParent": f"projects/{PROJECT}",
        },
    )
    assert (status, name) == (403, "PERMISSION_DENIED")


async def test_a_restore_takes_the_name_of_a_secret_that_is_gone(
    google: Google, cloud: FastAPI
) -> None:
    here = f"{BASE}/locations/{REGION}"
    await make(google, "old")
    await google.ok(
        "POST",
        f"{here}/backups",
        query={"backupId": "oldcopy"},
        body={"sourceSecret": f"projects/{PROJECT}/secrets/old"},
    )
    past = datetime.now(UTC) - timedelta(seconds=1)
    await age(cloud, "old", purge_at=past)
    restored = await google.ok(
        "POST",
        f"{here}/backups/oldcopy:restore",
        body={
            "destinationSecretId": "old",
            "destinationSecretParent": f"projects/{PROJECT}",
        },
    )
    assert restored["response"]["name"].endswith("/secrets/old")


async def test_a_prefix_with_an_underscore_is_a_plain_prefix(
    google: Google, cloud: FastAPI, cloud_settings: Settings, http: httpx.AsyncClient
) -> None:
    async with cloud.state.sessions.begin() as session:
        text = await make_google(session, cloud_settings, "a_")
    under = Google(http, json.loads(text))
    await make(google, "a_one")
    await make(google, "abone")
    listed = await under.ok("GET", f"{BASE}/secrets")
    assert [item["name"].rsplit("/", 1)[1] for item in listed["secrets"]] == ["a_one"]
    assert listed["totalSize"] == 1


async def test_a_limited_key_is_refused_each_backup_call_outside_its_prefix(
    google: Google, limited: Google
) -> None:
    here = f"{BASE}/locations/{REGION}"
    await make(google, "app-src")
    await make(google, "zz-src")
    for backup_id, source in [("b-app", "app-src"), ("b-zz", "zz-src")]:
        await google.ok(
            "POST",
            f"{here}/backups",
            query={"backupId": backup_id},
            body={"sourceSecret": f"projects/{PROJECT}/secrets/{source}"},
        )
    refused = await limited.refused(
        "POST",
        f"{here}/backups",
        query={"backupId": "b-new"},
        body={"sourceSecret": f"projects/{PROJECT}/secrets/zz-src"},
    )
    assert refused == (403, "PERMISSION_DENIED")
    refused = await limited.refused("GET", f"{here}/backups/b-zz")
    assert refused == (403, "PERMISSION_DENIED")
    refused = await limited.refused(
        "POST",
        f"{here}/backups/b-app:restore",
        body={"destinationSecretId": "zz-copy", "destinationSecretParent": f"projects/{PROJECT}"},
    )
    assert refused == (403, "PERMISSION_DENIED")
    page = await google.ok("GET", f"{here}/backups", query={"pageSize": 1})
    assert len(page["backups"]) == 1 and "nextPageToken" in page
    deleted = await google.ok("DELETE", f"{here}/backups/b-zz")
    assert deleted["done"] is True
