"""Oracle IAM keys over the server: uploaded API signing keys, auth tokens and customer secret keys.
A token or secret is shown once by the call that made it and kept only as its SHA-256; a deleted
API key stops signing; another user's credential is hidden."""

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi import FastAPI
from sqlalchemy.exc import IntegrityError

from app.cloud.identity import oracle_keys
from app.cloud.identity.tables_oracle import OciCredential
from app.config import Settings
from app.models import CloudKey

from .identity_oracle_support import TENANCY, Api, make_admin, make_user, path, with_identity_on
from .secrets_support import rsa_pair


@pytest.fixture
def cloud_settings(settings: Settings) -> Settings:
    return with_identity_on(settings)


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def admin(cloud: FastAPI, http: httpx.AsyncClient) -> Api:
    return await make_admin(cloud, http)


def _pem(public: rsa.RSAPublicKey | ec.EllipticCurvePublicKey) -> str:
    return public.public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    ).decode()


async def test_an_api_key_is_uploaded_listed_and_signs_until_it_is_deleted(
    admin: Api, http: httpx.AsyncClient
) -> None:
    user = await make_user(admin)
    private, public = rsa_pair()
    made = await admin.send("POST", path("users", user, "apiKeys"), {"key": public})
    assert made.status_code == 200, made.text
    uploaded = made.json()
    assert uploaded["keyId"].startswith(f"{TENANCY}/{user}/")
    assert uploaded["fingerprint"] in uploaded["keyId"]
    listed = await admin.send("GET", path("users", user, "apiKeys"))
    assert [row["fingerprint"] for row in listed.json()] == [uploaded["fingerprint"]]
    owner = Api(http, private, uploaded["keyId"])
    assert (await owner.send("GET", path("users", user))).status_code == 200
    gone = await admin.send("DELETE", path("users", user, "apiKeys", uploaded["fingerprint"]))
    assert gone.status_code == 204
    refused = await owner.send("GET", path("users", user))
    assert refused.status_code == 401


async def test_an_api_key_whose_signing_row_is_gone_is_still_deleted(
    admin: Api, cloud: FastAPI
) -> None:
    user = await make_user(admin)
    _, public = rsa_pair()
    made = await admin.send("POST", path("users", user, "apiKeys"), {"key": public})
    async with cloud.state.sessions.begin() as session:
        signing = await session.get(CloudKey, made.json()["keyId"])
        assert signing is not None
        await session.delete(signing)
    gone = await admin.send("DELETE", path("users", user, "apiKeys", made.json()["fingerprint"]))
    assert gone.status_code == 204
    assert (await admin.send("GET", path("users", user, "apiKeys"))).json() == []


async def test_a_key_that_is_not_a_usable_rsa_public_key_is_refused(admin: Api) -> None:
    user = await make_user(admin)
    keys = path("users", user, "apiKeys")
    missing = await admin.send("POST", keys, {})
    assert missing.status_code == 400 and missing.json()["code"] == "MissingParameter"
    text = await admin.send("POST", keys, {"key": "not a key"})
    assert text.status_code == 400 and text.json()["code"] == "InvalidParameter"
    small = rsa.generate_private_key(public_exponent=65537, key_size=1024)
    too_small = await admin.send("POST", keys, {"key": _pem(small.public_key())})
    assert too_small.status_code == 400
    curve = ec.generate_private_key(ec.SECP256R1())
    not_rsa = await admin.send("POST", keys, {"key": _pem(curve.public_key())})
    assert not_rsa.status_code == 400 and not_rsa.json()["code"] == "InvalidParameter"


async def test_the_same_api_key_uploaded_twice_is_a_conflict(admin: Api) -> None:
    user = await make_user(admin)
    _, public = rsa_pair()
    keys = path("users", user, "apiKeys")
    assert (await admin.send("POST", keys, {"key": public})).status_code == 200
    again = await admin.send("POST", keys, {"key": public})
    assert again.status_code == 409 and again.json()["code"] == "Conflict"


async def test_an_upload_that_loses_a_race_is_a_conflict(
    admin: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    user = await make_user(admin)
    _, public = rsa_pair()

    async def lost(*_: object) -> None:
        raise IntegrityError("insert", {}, Exception("duplicate key"))

    monkeypatch.setattr(oracle_keys, "saved", lost)
    reply = await admin.send("POST", path("users", user, "apiKeys"), {"key": public})
    assert reply.status_code == 409 and reply.json()["code"] == "Conflict"


async def test_an_unknown_api_key_fingerprint_is_not_found(admin: Api) -> None:
    user = await make_user(admin)
    reply = await admin.send("DELETE", path("users", user, "apiKeys", "aa:bb:cc"))
    assert reply.status_code == 404 and reply.json()["code"] == "NotAuthorizedOrNotFound"


async def test_an_auth_token_is_shown_once_and_kept_as_a_hash(admin: Api, cloud: FastAPI) -> None:
    user = await make_user(admin)
    made = await admin.send("POST", path("users", user, "authTokens"), {"description": "ci"})
    assert made.status_code == 200, made.text
    token = str(made.json()["token"])
    token_ocid = str(made.json()["id"])
    assert token_ocid.startswith("ocid1.authToken.oc1..")
    expires = datetime.fromisoformat(made.json()["timeExpires"])
    assert timedelta(days=179) < expires - datetime.now(UTC) < timedelta(days=181)
    async with cloud.state.sessions.begin() as session:
        row = await session.get(OciCredential, int(token_ocid.rpartition("..")[2]))
        assert row is not None
        assert row.secret_hash == sha256(token.encode()).hexdigest()
    listed = await admin.send("GET", path("users", user, "authTokens"))
    assert listed.json()[0]["description"] == "ci"
    assert "token" not in listed.json()[0]


async def test_an_auth_token_is_renamed_then_deleted(admin: Api) -> None:
    user = await make_user(admin)
    token_ocid = await _token(admin, user)
    token = path("users", user, "authTokens", token_ocid)
    renamed = await admin.send("PUT", token, {"description": "deploy"})
    assert renamed.status_code == 200 and renamed.json()["description"] == "deploy"
    assert "token" not in renamed.json()
    deleted = await admin.send("DELETE", token)
    assert deleted.status_code == 204
    again = await admin.send("PUT", token, {"description": "late"})
    assert again.status_code == 404


async def test_a_credential_of_another_user_is_hidden(admin: Api) -> None:
    owner = await make_user(admin, "app-ann")
    other = await make_user(admin, "app-bob")
    token = await _token(admin, owner)
    reply = await admin.send("PUT", path("users", other, "authTokens", token), {"description": "x"})
    assert reply.status_code == 404
    gone = await admin.send("DELETE", path("users", other, "authTokens", token))
    assert gone.status_code == 404
    listed = await admin.send("GET", path("users", owner, "authTokens"))
    assert listed.json()[0]["description"] == ""


async def test_a_customer_secret_key_is_shown_once_renamed_and_deleted(admin: Api) -> None:
    user = await make_user(admin)
    keys = path("users", user, "customerSecretKeys")
    made = await admin.send("POST", keys, {"displayName": "s3"})
    assert made.status_code == 200, made.text
    key_ocid = str(made.json()["id"])
    assert key_ocid.startswith("ocid1.customerSecretKey.oc1..")
    assert made.json()["key"]
    listed = await admin.send("GET", keys)
    assert listed.json()[0]["displayName"] == "s3" and "key" not in listed.json()[0]
    renamed = await admin.send("PUT", f"{keys}/{key_ocid}", {"displayName": "s3-b"})
    assert renamed.status_code == 200 and renamed.json()["displayName"] == "s3-b"
    blank = await admin.send("PUT", f"{keys}/{key_ocid}", {"displayName": ""})
    assert blank.status_code == 400 and blank.json()["code"] == "MissingParameter"
    deleted = await admin.send("DELETE", f"{keys}/{key_ocid}")
    assert deleted.status_code == 204
    assert (await admin.send("GET", keys)).json() == []


async def _token(admin: Api, user: str) -> str:
    made = await admin.send("POST", path("users", user, "authTokens"), {})
    assert made.status_code == 200, made.text
    return str(made.json()["id"])
