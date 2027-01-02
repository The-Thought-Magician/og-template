"""The base of the secrets service: routing, error shapes for crashes and stored values, the
store's locks, page tokens and removal, the keys the owner makes, and the token format."""

import json
import os
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.exc import DataError
from starlette.requests import Request as HttpRequest

from app.cloud import auth, commands, secret_store, tokens
from app.cloud.auth import box
from app.cloud.call import Refused
from app.cloud.secrets import CLOUDS, claims, serve
from app.config import Settings
from app.models import CloudKey, CloudSecret, CloudSecretVersion

from .conftest import SECRET, Aws


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", os.environ["TEST_DATABASE_URL"])
    monkeypatch.setenv("CLOUD_SECRET", SECRET)


def test_a_caller_may_use_only_the_secrets_under_its_prefix(cloud_settings: Settings) -> None:
    caller = auth.Caller("k", None, None, "google", "app-")
    assert caller.may_use_secret("app-one")
    assert not caller.may_use_secret("other")
    assert not auth.Caller("k", None, None).may_use_secret("anything")
    assert auth.Caller("k", None, None, "azure", "").may_use_secret("anything")
    without = cloud_settings.model_copy(update={"cloud_secret": None})
    with pytest.raises(ValueError, match="Set CLOUD_SECRET"):
        auth.server_secret(without)


def test_the_request_decides_the_cloud() -> None:
    amazon = {"x-amz-target": "secretsmanager.GetSecretValue"}
    assert claims("/", amazon)
    assert not claims("/", {"x-amz-target": "AmazonSQS.ListQueues"})
    assert claims("/v1/projects/p/secrets", {})
    assert claims("/google/token", {})
    assert claims("/secrets", {})
    assert claims("/secrets/one/abc", {})
    assert claims("/deletedsecrets/one", {})
    assert not claims("/tenant/oauth2/v2.0/token", {})
    assert not claims("/tenant/v2.0/.well-known/openid-configuration", {})
    assert claims("/20180608/vaults", {})
    assert claims("/20190301/secretBundles/x", {})
    assert not claims("/queue-name", {})
    assert len(CLOUDS) == 4


async def test_a_crash_is_answered_in_each_clouds_shape(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def crash(call: object) -> None:
        raise RuntimeError("SECRET-VALUE-in-the-message")

    for module in CLOUDS:
        monkeypatch.setattr(module, "answer", crash)
    amazon = await http.post(
        "/",
        content=b"{}",
        headers={"x-amz-target": "secretsmanager.GetSecretValue"},
    )
    assert amazon.status_code == 500
    assert amazon.json() == {
        "__type": "InternalServiceError",
        "Message": "An error occurred on the server side.",
    }
    assert "SECRET-VALUE" not in amazon.text
    google = await http.get("/v1/projects/p/secrets")
    assert google.status_code == 500
    assert google.json()["error"]["status"] == "INTERNAL"
    assert "SECRET-VALUE" not in google.text
    azure = await http.get("/secrets/one")
    assert azure.json()["error"]["code"] == "InternalServerError"
    oracle = await http.get("/20180608/vaults")
    assert oracle.status_code == 500
    assert oracle.json()["code"] == "InternalServerError"
    assert oracle.headers["opc-request-id"]


async def test_a_value_postgres_cannot_store_is_refused_in_each_clouds_shape(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(call: object) -> None:
        raise DataError("insert", {}, Exception("NUL"))

    for module in CLOUDS:
        monkeypatch.setattr(module, "answer", refuse)
    amazon = await http.post("/", content=b"{}", headers={"x-amz-target": "secretsmanager.X"})
    assert (amazon.status_code, amazon.json()["__type"]) == (400, "InvalidParameterException")
    google = await http.get("/v1/projects/p/secrets")
    assert (google.status_code, google.json()["error"]["status"]) == (400, "INVALID_ARGUMENT")
    azure = await http.get("/secrets/one")
    assert (azure.status_code, azure.json()["error"]["code"]) == (400, "BadParameter")
    oracle = await http.get("/20180608/vaults")
    assert (oracle.status_code, oracle.json()["code"]) == (400, "InvalidParameter")


async def test_a_vault_refusal_that_is_not_a_missing_token_is_sent_as_it_is(
    http: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def forbid(call: object) -> None:
        raise Refused("Forbidden", "No access to this vault.", 403)

    monkeypatch.setattr(auth, "azure_caller", forbid)
    response = await http.get("/secrets/one")
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "Forbidden"


async def test_a_body_over_the_limit_is_refused_in_the_clouds_shape(aws: Aws) -> None:
    body = b" " * (8 * 1024 * 1024 + 1)
    headers = {"x-amz-target": "secretsmanager.GetSecretValue"}
    answer = await aws.send("POST", "/", body, headers, "secretsmanager")
    assert answer.status_code == 413
    assert answer.json()["__type"] == "RequestEntityTooLarge"


async def test_an_unsigned_amazon_call_is_refused_in_its_shape(
    http: httpx.AsyncClient,
) -> None:
    unsigned = await http.post(
        "/", content=b"{}", headers={"x-amz-target": "secretsmanager.GetSecretValue"}
    )
    assert unsigned.status_code == 403
    assert unsigned.json()["__type"] == "MissingAuthenticationToken"


async def test_serve_is_only_for_a_secrets_call(cloud: FastAPI, cloud_settings: Settings) -> None:
    scope: dict[str, Any] = {
        "type": "http",
        "method": "GET",
        "raw_path": b"/queue",
        "query_string": b"",
        "headers": [],
    }
    request = HttpRequest(scope)
    with pytest.raises(ValueError, match="secrets calls"):
        await serve(request, "id", cloud.state.sessions, cloud_settings)


def test_a_next_token_is_opaque_and_refused_when_changed_or_for_another_list() -> None:
    secret = SECRET
    filters = secret_store.digest("list", "a")
    token = secret_store.seal_page(secret, "amazon", filters, {"after": "x"})
    assert secret_store.open_page(secret, token, "amazon", filters) == {"after": "x"}
    for bad in (token[:-2] + "xx", "not a token", ""):
        with pytest.raises(secret_store.PageError):
            secret_store.open_page(secret, bad, "amazon", filters)
    with pytest.raises(secret_store.PageError, match="not for this list"):
        secret_store.open_page(secret, token, "amazon", secret_store.digest("list", "b"))
    with pytest.raises(secret_store.PageError, match="not for this list"):
        secret_store.open_page(secret, token, "google", filters)
    not_a_list = box(secret).encrypt(b"[1]").decode()
    with pytest.raises(secret_store.PageError):
        secret_store.open_page(secret, not_a_list, "amazon", filters)
    no_position = box(secret).encrypt(b'{"c": "a", "f": "x", "p": 1}').decode()
    with pytest.raises(secret_store.PageError):
        secret_store.open_page(secret, no_position, "a", "x")


def test_a_value_opens_only_for_its_own_secret_and_version() -> None:
    sealed = secret_store.seal(SECRET, b"value", 1, 2)
    assert secret_store.open_value(SECRET, sealed, 1, 2) == b"value"
    with pytest.raises(ValueError, match="another secret or version"):
        secret_store.open_value(SECRET, sealed, 1, 3)
    with pytest.raises(ValueError, match="another secret or version"):
        secret_store.open_value(SECRET, sealed, 9, 2)
    with pytest.raises(ValueError, match="cannot be opened"):
        secret_store.open_value("other secret", sealed, 1, 2)
    plain_box = box(SECRET).encrypt(b"no separator here")
    with pytest.raises(ValueError, match="another secret or version"):
        secret_store.open_value(SECRET, plain_box, 1, 2)


def test_a_token_is_signed_for_one_cloud_and_lives_one_hour() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)
    token = tokens.issue(SECRET, "azure", {"key": "k", "n": 1}, now)
    assert tokens.check(SECRET, token, "azure", now + timedelta(minutes=59))["key"] == "k"
    with pytest.raises(tokens.TokenError, match="expired"):
        tokens.check(SECRET, token, "azure", now + timedelta(hours=1))
    with pytest.raises(tokens.TokenError, match="dated in the future"):
        tokens.check(SECRET, token, "azure", now - timedelta(hours=1))
    with pytest.raises(tokens.TokenError, match="signature"):
        tokens.check("another secret", token, "azure", now)
    with pytest.raises(tokens.TokenError, match="not in the form"):
        tokens.check(SECRET, "no-dot", "azure", now)
    with pytest.raises(tokens.TokenError, match="not in the form"):
        tokens.check(SECRET, f"{token}.extra", "azure", now)
    with pytest.raises(tokens.TokenError, match="not in the form"):
        tokens.check(SECRET, ".sig", "azure", now)


def test_a_token_with_bad_contents_is_refused() -> None:
    now = datetime(2027, 1, 1, tzinfo=UTC)

    def signed(payload: str) -> str:
        return f"{payload}.{tokens._mac(SECRET, payload)}"  # pyright: ignore[reportPrivateUsage]

    encode = tokens._encode  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(tokens.TokenError, match="cannot be read"):
        tokens.check(SECRET, signed(encode(b"not json")), "azure", now)
    with pytest.raises(tokens.TokenError, match="another cloud"):
        tokens.check(SECRET, signed(encode(b"[1]")), "azure", now)
    no_times = json.dumps({"cloud": "azure"}).encode()
    with pytest.raises(tokens.TokenError, match="no valid times"):
        tokens.check(SECRET, signed(encode(no_times)), "azure", now)


async def test_the_store_locks_purges_and_removes_what_is_due(
    cloud: FastAPI,
) -> None:
    now = datetime.now(UTC)
    async with cloud.state.sessions.begin() as session:
        gone = CloudSecret(cloud="amazon", name="gone", purge_at=now - timedelta(minutes=1))
        kept = CloudSecret(cloud="amazon", name="kept", purge_at=now + timedelta(days=1))
        session.add_all([gone, kept])
        await session.flush()
        session.add(CloudSecretVersion(secret_id=gone.id, name="v1", number=1, state="enabled"))
    async with cloud.state.sessions.begin() as session:
        locked = await secret_store.lock(session, "amazon", "", "kept")
        assert locked is not None and locked.name == "kept"
        assert await secret_store.lock(session, "amazon", "", "missing") is None
        assert secret_store.removed(locked, now) is False
        assert secret_store.removed(gone, now) is True
        assert secret_store.removed(CloudSecret(cloud="a", name="b"), now) is False
    async with cloud.state.sessions.begin() as session:
        await secret_store.purge(session, now)
    async with cloud.state.sessions.begin() as session:
        names = list(await session.scalars(select(CloudSecret.name)))
        versions = list(await session.scalars(select(CloudSecretVersion.name)))
    assert names == ["kept"]
    assert versions == []


async def test_the_owner_can_make_each_cloud_key_and_keeps_only_what_is_needed(
    environment: None, capsys: pytest.CaptureFixture[str], cloud: FastAPI
) -> None:
    async def run(*args: str) -> str:
        assert await commands.main(list(args)) == 0
        return capsys.readouterr().out

    key_file = json.loads(await run("key", "add", "--cloud", "google", "--secrets", "app-"))
    assert key_file["token_uri"] == "http://127.0.0.1:8200/google/token"
    lines = dict(
        line.split("=", 1)
        for line in (await run("key", "add", "--cloud", "azure", "--secrets", "")).splitlines()
    )
    assert lines["AZURE_AUTHORITY_HOST"] == "http://127.0.0.1:8200"
    oracle = await run("key", "add", "--cloud", "oracle")
    assert "[DEFAULT]" in oracle
    assert "BEGIN PRIVATE KEY" in oracle
    with pytest.raises(SystemExit, match="--groups is not for google keys"):
        await commands.main(["key", "add", "--cloud", "google", "--groups", "x"])
    listed = await run("key", "list")
    assert "cloud=google  secrets='app-'" in listed
    assert "cloud=azure  secrets=''" in listed
    assert "cloud=oracle  secrets=None" in listed
    async with cloud.state.sessions.begin() as session:
        azure_key = await session.get(CloudKey, lines["AZURE_CLIENT_ID"])
        assert azure_key is not None and azure_key.secret is not None
        stored = box(SECRET).decrypt(azure_key.secret).decode()
        assert stored == lines["AZURE_CLIENT_SECRET"]
        google_key = await session.get(CloudKey, key_file["private_key_id"])
        assert google_key is not None and google_key.secret is None
        assert google_key.public_key is not None and "BEGIN PUBLIC KEY" in google_key.public_key
