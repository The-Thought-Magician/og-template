"""Oracle Vault's management calls over the server, signed as the official client signs them."""

import base64
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud.secrets.oracle_shape import PASSPHRASE_ALPHABET
from app.models import CloudSecret, CloudSecretVersion

from .secrets_support import body_digest, http_date, oci_signature, rsa_pair, store_key

KEY = "ocid1.tenancy.oc1..aaa/ocid1.user.oc1..bbb/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
LIMITED = (
    "ocid1.tenancy.oc1..aaa/ocid1.user.oc1..ccc/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
)
NONE = "ocid1.tenancy.oc1..aaa/ocid1.user.oc1..ddd/aa:bb:cc:dd:ee:ff:00:11:22:33:44:55:66:77:88:99"
COMPARTMENT = "ocid1.compartment.oc1..comp"
VAULT = "ocid1.vault.oc1..vault"
KEY_OCID = "ocid1.key.oc1..mykey"
SECRET_PREFIX = "ocid1.vaultsecret.oc1.."


@dataclass
class Api:
    http: httpx.AsyncClient
    private: rsa.RSAPrivateKey
    key: str

    async def send(
        self,
        method: str,
        path: str,
        body: object = None,
        *,
        query: str = "",
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        raw = b"" if body is None else json.dumps(body).encode()
        target = path + (f"?{query}" if query else "")
        sent = _signed(self.private, self.key, method, target, raw) | (headers or {})
        return await self.http.request(method, target, content=raw, headers=sent)


def _signed(
    private: rsa.RSAPrivateKey, key: str, method: str, target: str, body: bytes
) -> dict[str, str]:
    values = {"date": http_date(datetime.now(UTC)), "host": "test"}
    names = ["(request-target)", "date", "host"]
    if method in ("POST", "PUT"):
        values |= {
            "content-length": str(len(body)),
            "content-type": "application/json",
            "x-content-sha256": body_digest(body),
        }
        names += ["content-length", "content-type", "x-content-sha256"]
    lines = [("(request-target)", f"{method.lower()} {target}")]
    lines += [(name, values[name]) for name in names[1:]]
    params = (
        f'version="1",keyId="{key}",algorithm="rsa-sha256",headers="{" ".join(names)}",'
        f'signature="{oci_signature(private, lines)}"'
    )
    return values | {"authorization": f"Signature {params}"}


def content(text: str, **extra: object) -> dict[str, Any]:
    return {"contentType": "BASE64", "content": base64.b64encode(text.encode()).decode()} | extra


def secret_body(name: str = "app-one", **extra: object) -> dict[str, Any]:
    body: dict[str, Any] = {
        "compartmentId": COMPARTMENT,
        "keyId": KEY_OCID,
        "vaultId": VAULT,
        "secretName": name,
        "secretContent": content("hello"),
    }
    return body | extra


def row_id(ocid: str) -> int:
    return int(ocid.removeprefix(SECRET_PREFIX), 16)


async def change(cloud: FastAPI, model: type, key: int | str, **values: object) -> None:
    async with cloud.state.sessions.begin() as session:
        row = await session.get(model, key)
        assert row is not None
        for name, value in values.items():
            setattr(row, name, value)


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


@pytest.fixture
async def api(cloud: FastAPI, http: httpx.AsyncClient) -> Api:
    private, public = rsa_pair()
    await store_key(cloud, id=KEY, cloud="oracle", public_key=public, secret_prefix="")
    return Api(http, private, KEY)


async def other_key(cloud: FastAPI, key: str, prefix: str | None, http: httpx.AsyncClient) -> Api:
    private, public = rsa_pair()
    await store_key(cloud, id=key, cloud="oracle", public_key=public, secret_prefix=prefix)
    return Api(http, private, key)


async def made(api: Api, name: str = "app-one", **extra: object) -> str:
    answer = await api.send("POST", "/20180608/secrets", secret_body(name, **extra))
    assert answer.status_code == 200, answer.text
    return str(answer.json()["id"])


async def test_a_secret_is_made_read_and_listed(api: Api) -> None:
    answer = await api.send("POST", "/20180608/secrets", secret_body(description="First"))
    assert answer.status_code == 200
    secret = answer.json()
    assert secret["lifecycleState"] == "ACTIVE"
    assert secret["currentVersionNumber"] == 1
    assert secret["description"] == "First"
    assert secret["timeCreated"].endswith("Z")
    assert answer.headers["etag"] and answer.headers["opc-request-id"]
    got = await api.send("GET", f"/20180608/secrets/{secret['id']}")
    assert got.json()["secretName"] == "app-one"
    assert got.headers["etag"] == answer.headers["etag"]
    listed = await api.send("GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}")
    assert [row["secretName"] for row in listed.json()] == ["app-one"]
    assert "opc-next-page" not in listed.headers


async def test_a_secret_is_made_with_tags_rules_and_an_expiry(api: Api, cloud: FastAPI) -> None:
    later = (datetime.now(UTC) + timedelta(days=100)).isoformat()
    rules = [
        {
            "ruleType": "SECRET_EXPIRY_RULE",
            "secretVersionExpiryInterval": "P30D",
            "timeOfAbsoluteExpiry": later,
            "isSecretContentRetrievalBlockedOnExpiry": True,
        },
        {"ruleType": "SECRET_REUSE_RULE", "isEnforcedOnDeletedSecretVersions": True},
    ]
    answer = await api.send(
        "POST",
        "/20180608/secrets",
        secret_body(
            freeformTags={"team": "ops"},
            definedTags={"ns": {"k": "v"}},
            metadata={"a": 1},
            secretRules=rules,
            enableAutoGeneration=False,
        ),
    )
    assert answer.status_code == 200
    secret = answer.json()
    assert secret["freeformTags"] == {"team": "ops"}
    assert secret["definedTags"] == {"ns": {"k": "v"}}
    assert secret["metadata"] == {"a": 1}
    assert secret["secretRules"][0]["secretVersionExpiryInterval"] == "P30D"
    assert secret["secretRules"][1] == rules[1]
    async with cloud.state.sessions.begin() as session:
        row = await session.scalar(select(CloudSecret).where(CloudSecret.name == "app-one"))
        assert row is not None and row.expires_at is not None
        version = await session.scalar(
            select(CloudSecretVersion).where(CloudSecretVersion.number == 1)
        )
        assert version is not None and version.settings["expiresAt"] is not None


async def test_a_listed_secret_is_sorted_and_paged(api: Api) -> None:
    for name in ("b-one", "a-two", "c-three"):
        await made(api, name)
    by_name = await api.send(
        "GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}&sortBy=NAME"
    )
    assert [row["secretName"] for row in by_name.json()] == ["a-two", "b-one", "c-three"]
    desc = await api.send(
        "GET",
        "/20180608/secrets",
        query=f"compartmentId={COMPARTMENT}&sortBy=NAME&sortOrder=DESC",
    )
    assert [row["secretName"] for row in desc.json()][0] == "c-three"
    by_time = await api.send(
        "GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}&sortOrder=ASC"
    )
    assert [row["secretName"] for row in by_time.json()] == ["b-one", "a-two", "c-three"]
    first = await api.send(
        "GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}&sortBy=NAME&limit=2"
    )
    token = first.headers["opc-next-page"]
    assert [row["secretName"] for row in first.json()] == ["a-two", "b-one"]
    second = await api.send(
        "GET",
        "/20180608/secrets",
        query=f"compartmentId={COMPARTMENT}&sortBy=NAME&limit=2&page={token}",
    )
    assert [row["secretName"] for row in second.json()] == ["c-three"]
    assert "opc-next-page" not in second.headers
    other = await api.send(
        "GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}&limit=2&page={token}"
    )
    assert other.status_code == 400
    bad = await api.send("GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}&page=nope")
    assert bad.json()["code"] == "InvalidParameter"


async def test_a_list_filters_by_name_vault_compartment_and_state(api: Api) -> None:
    await made(api, "app-one")
    await made(api, "app-two")
    by_name = await api.send(
        "GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}&name=app-two"
    )
    assert [row["secretName"] for row in by_name.json()] == ["app-two"]
    by_vault = await api.send(
        "GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}&vaultId=other"
    )
    assert by_vault.json() == []
    elsewhere = await api.send("GET", "/20180608/secrets", query="compartmentId=other")
    assert elsewhere.json() == []
    state = await api.send(
        "GET",
        "/20180608/secrets",
        query=f"compartmentId={COMPARTMENT}&lifecycleState=PENDING_DELETION",
    )
    assert state.json() == []
    missing = await api.send("GET", "/20180608/secrets")
    assert (missing.status_code, missing.json()["code"]) == (400, "MissingParameter")
    for query in ("sortBy=SIZE", "sortOrder=UP", "lifecycleState=GONE", "limit=0", "limit=x"):
        answer = await api.send(
            "GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}&{query}"
        )
        assert answer.status_code == 400, query


async def test_a_name_used_twice_in_a_vault_is_refused(api: Api) -> None:
    await made(api)
    again = await api.send("POST", "/20180608/secrets", secret_body())
    assert (again.status_code, again.json()["code"]) == (
        409,
        "NotAuthorizedOrResourceAlreadyExists",
    )


async def test_a_removed_secret_frees_its_name(api: Api, cloud: FastAPI) -> None:
    secret = await made(api)
    await change(cloud, CloudSecret, row_id(secret), purge_at=datetime(2000, 1, 1, tzinfo=UTC))
    again = await api.send("POST", "/20180608/secrets", secret_body())
    assert again.status_code == 200
    assert again.json()["id"] != secret


async def test_a_retry_token_replays_a_create_and_expires_after_a_day(
    api: Api, cloud: FastAPI
) -> None:
    first = await api.send(
        "POST", "/20180608/secrets", secret_body(), headers={"opc-retry-token": "tok-1"}
    )
    again = await api.send(
        "POST", "/20180608/secrets", secret_body(), headers={"opc-retry-token": "tok-1"}
    )
    assert again.status_code == 200 and again.json()["id"] == first.json()["id"]
    other = await api.send(
        "POST", "/20180608/secrets", secret_body(), headers={"opc-retry-token": "tok-2"}
    )
    assert other.json()["code"] == "NotAuthorizedOrResourceAlreadyExists"
    old = (datetime.now(UTC) - timedelta(hours=25)).isoformat()
    async with cloud.state.sessions.begin() as session:
        row = await session.get(CloudSecret, row_id(first.json()["id"]))
        assert row is not None
        row.settings = {**row.settings, "retry": {"op": "create", "token": "tok-1", "at": old}}
    stale = await api.send(
        "POST", "/20180608/secrets", secret_body(), headers={"opc-retry-token": "tok-1"}
    )
    assert (stale.status_code, stale.json()["code"]) == (409, "InvalidatedRetryToken")
    long = await api.send(
        "POST", "/20180608/secrets", secret_body("x"), headers={"opc-retry-token": "t" * 65}
    )
    assert long.json()["code"] == "InvalidParameter"


async def test_a_body_that_is_not_right_is_refused(api: Api) -> None:
    full = secret_body()
    cases: list[tuple[Any, str]] = [
        ({**full, "compartmentId": None}, "MissingParameter"),
        ({**full, "keyId": 3}, "InvalidParameter"),
        ({**full, "secretName": "bad\x00name"}, "InvalidParameter"),
        ({**full, "secretName": "n" * 256}, "InvalidParameter"),
        ({**full, "secretName": ""}, "MissingParameter"),
        ({**full, "description": "d" * 513}, "InvalidParameter"),
        ({**full, "freeformTags": []}, "InvalidParameter"),
        ({**full, "secretContent": None}, "InvalidParameter"),
        ({**full, "secretContent": "text"}, "InvalidParameter"),
        ({**full, "secretContent": {"contentType": "TEXT", "content": "x"}}, "InvalidParameter"),
        ({**full, "secretContent": {"contentType": "BASE64"}}, "MissingParameter"),
        ({**full, "secretContent": {"contentType": "BASE64", "content": 5}}, "InvalidParameter"),
        ({**full, "secretContent": content("x", stage="LATEST")}, "InvalidParameter"),
        ({**full, "secretContent": content("x", name="n" * 256)}, "InvalidParameter"),
        ({**full, "secretContent": {"contentType": "BASE64", "content": "@@"}}, "InvalidParameter"),
        ({**full, "secretContent": {"contentType": "BASE64", "content": "QQ"}}, "InvalidParameter"),
        ({**full, "enableAutoGeneration": "yes"}, "InvalidParameter"),
        ({**full, "secretRules": "rule"}, "InvalidParameter"),
        ({**full, "secretRules": ["rule"]}, "InvalidParameter"),
        ({**full, "secretRules": [{"secretVersionExpiryInterval": "P1D"}]}, "MissingParameter"),
        ({**full, "secretRules": [{"ruleType": "OTHER"}]}, "InvalidParameter"),
        ({**full, "secretRules": [{"ruleType": "SECRET_REUSE_RULE"}] * 2}, "InvalidParameter"),
        (
            {
                **full,
                "secretRules": [
                    {"ruleType": "SECRET_EXPIRY_RULE", "secretVersionExpiryInterval": "P91D"}
                ],
            },
            "InvalidParameter",
        ),
        (
            {
                **full,
                "secretRules": [
                    {
                        "ruleType": "SECRET_EXPIRY_RULE",
                        "timeOfAbsoluteExpiry": "2000-01-01T00:00:00Z",
                    }
                ],
            },
            "InvalidParameter",
        ),
        (
            {
                **full,
                "secretRules": [
                    {
                        "ruleType": "SECRET_EXPIRY_RULE",
                        "isSecretContentRetrievalBlockedOnExpiry": "yes",
                    }
                ],
            },
            "InvalidParameter",
        ),
        ({**full, "secretGenerationContext": "x"}, "InvalidParameter"),
        ({**full, "secretGenerationContext": {"generationType": "TEXT"}}, "InvalidParameter"),
        (
            {
                **full,
                "secretGenerationContext": {
                    "generationType": "PASSPHRASE",
                    "generationTemplate": "RSA_2048",
                },
            },
            "InvalidParameter",
        ),
        (
            {
                **full,
                "secretGenerationContext": {
                    "generationType": "PASSPHRASE",
                    "generationTemplate": "SECRETS_DEFAULT_PASSWORD",
                    "passphraseLength": 0,
                },
            },
            "InvalidParameter",
        ),
        (
            {
                **full,
                "secretGenerationContext": {
                    "generationType": "PASSPHRASE",
                    "generationTemplate": "SECRETS_DEFAULT_PASSWORD",
                    "passphraseLength": True,
                },
            },
            "InvalidParameter",
        ),
        (
            {
                **full,
                "secretGenerationContext": {
                    "generationType": "BYTES",
                    "generationTemplate": "BYTES_512",
                    "passphraseLength": 5,
                },
            },
            "InvalidParameter",
        ),
        (
            {
                **full,
                "secretGenerationContext": {
                    "generationType": "BYTES",
                    "generationTemplate": "BYTES_512",
                    "secretTemplate": "x",
                },
            },
            "MethodNotImplemented",
        ),
        ({**full, "secretContent": None, "enableAutoGeneration": True}, "InvalidParameter"),
        ({**full, "secretContent": None, "rotationConfig": {}}, "MethodNotImplemented"),
        ({**full, "replicationConfig": {"replicationTargets": []}}, "MethodNotImplemented"),
    ]
    for body, code in cases:
        answer = await api.send("POST", "/20180608/secrets", body)
        assert answer.json()["code"] == code, body
    no_body = await api.http.post(
        "/20180608/secrets",
        content=b"[]",
        headers=_signed(api.private, KEY, "POST", "/20180608/secrets", b"[]"),
    )
    assert no_body.json()["code"] == "CannotParseRequest"
    broken = b"{nope"
    answer = await api.http.post(
        "/20180608/secrets",
        content=broken,
        headers=_signed(api.private, KEY, "POST", "/20180608/secrets", broken),
    )
    assert answer.json()["code"] == "CannotParseRequest"
    too_big = content("x" * 26000)
    answer = await api.send("POST", "/20180608/secrets", secret_body(secretContent=too_big))
    assert (answer.status_code, answer.json()["code"]) == (413, "PayloadTooLarge")


async def test_a_generated_value_is_made_by_the_server(api: Api) -> None:
    passphrase = {
        "generationType": "PASSPHRASE",
        "generationTemplate": "DBAAS_DEFAULT_PASSWORD",
        "passphraseLength": 20,
    }
    made_pass = await api.send(
        "POST",
        "/20180608/secrets",
        secret_body(
            "gen-pass",
            secretContent=None,
            secretGenerationContext=passphrase,
            enableAutoGeneration=True,
        ),
    )
    assert made_pass.status_code == 200, made_pass.text
    assert made_pass.json()["isAutoGenerationEnabled"] is True
    assert made_pass.json()["secretGenerationContext"] == passphrase
    bytes_ctx = {"generationType": "BYTES", "generationTemplate": "BYTES_512"}
    made_bytes = await api.send(
        "POST",
        "/20180608/secrets",
        secret_body(
            "gen-bytes",
            secretContent=None,
            secretGenerationContext=bytes_ctx,
            enableAutoGeneration=True,
        ),
    )
    assert made_bytes.status_code == 200
    key_ctx = {"generationType": "SSH_KEY", "generationTemplate": "RSA_2048"}
    made_key = await api.send(
        "POST",
        "/20180608/secrets",
        secret_body(
            "gen-key",
            secretContent=None,
            secretGenerationContext=key_ctx,
            enableAutoGeneration=True,
        ),
    )
    assert made_key.status_code == 200
    bundle = await api.send("GET", f"/20190301/secretbundles/{made_pass.json()['id']}")
    assert bundle.status_code == 200
    text = base64.b64decode(bundle.json()["secretBundleContent"]["content"]).decode()
    assert len(text) == 20 and set(text) <= set(PASSPHRASE_ALPHABET)
    assert bundle.json()["stages"] == ["CURRENT"]
    missing = await api.send(
        "POST",
        "/20180608/secrets",
        secret_body("gen-none", secretContent=None, enableAutoGeneration=True),
    )
    assert missing.json()["code"] == "InvalidParameter"


async def test_a_key_outside_its_prefix_is_refused_and_a_key_with_none_sees_nothing(
    api: Api, cloud: FastAPI, http: httpx.AsyncClient
) -> None:
    limited = await other_key(cloud, LIMITED, "app-", http)
    nothing = await other_key(cloud, NONE, None, http)
    secret = await made(api, "app-one")
    await made(api, "other-two")
    inside = await limited.send("GET", f"/20180608/secrets/{secret}")
    assert inside.status_code == 200
    outside = await api.send("POST", "/20180608/secrets", secret_body("other-three"))
    assert outside.status_code == 200
    refused = await limited.send("POST", "/20180608/secrets", secret_body("other-four"))
    assert (refused.status_code, refused.json()["code"]) == (403, "NotAuthorized")
    other = await api.send("POST", "/20180608/secrets", secret_body("zzz"))
    hidden = await limited.send("GET", f"/20180608/secrets/{other.json()['id']}")
    assert (hidden.status_code, hidden.json()["code"]) == (403, "NotAuthorized")
    shown = await limited.send("GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}")
    assert sorted(row["secretName"] for row in shown.json()) == ["app-one"]
    empty = await nothing.send("GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}")
    assert empty.json() == []
    blocked = await nothing.send("POST", "/20180608/secrets", secret_body("n-one"))
    assert blocked.status_code == 403
    blocked_get = await nothing.send("GET", f"/20180608/secrets/{secret}")
    assert blocked_get.status_code == 403


async def test_a_secret_that_is_missing_or_not_ours_is_not_found(api: Api) -> None:
    for bad in (
        "ocid1.vaultsecret.oc1..ffffffffffffffff",
        "ocid1.vault.oc1..nope",
        f"{SECRET_PREFIX}zz",
        f"{SECRET_PREFIX}1234567890abcdef0",
    ):
        answer = await api.send("GET", f"/20180608/secrets/{bad}")
        assert (answer.status_code, answer.json()["code"]) == (404, "NotAuthorizedOrNotFound")
    unknown = await api.send("GET", "/20180608/vaults")
    assert (unknown.status_code, unknown.json()["code"]) == (404, "NotFound")
    wrong = await api.send("DELETE", "/20180608/secrets")
    assert (wrong.status_code, wrong.json()["code"]) == (405, "MethodNotAllowed")


async def test_an_update_changes_the_fields_and_keeps_the_etag_check(api: Api) -> None:
    secret = await made(api)
    got = await api.send("GET", f"/20180608/secrets/{secret}")
    etag = got.headers["etag"]
    wrong = await api.send(
        "PUT", f"/20180608/secrets/{secret}", {"description": "x"}, headers={"if-match": "nope"}
    )
    assert (wrong.status_code, wrong.json()["code"]) == (412, "NoEtagMatch")
    changed = await api.send(
        "PUT",
        f"/20180608/secrets/{secret}",
        {
            "description": "Now",
            "freeformTags": {"a": "b"},
            "definedTags": {"ns": {"k": 1}},
            "metadata": {"m": True},
            "currentVersionNumber": 1,
            "secretRules": [
                {"ruleType": "SECRET_REUSE_RULE", "isEnforcedOnDeletedSecretVersions": False}
            ],
        },
        headers={"if-match": etag},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["description"] == "Now" and changed.json()["metadata"] == {"m": True}
    assert changed.headers["etag"] != etag
    stale = await api.send(
        "PUT", f"/20180608/secrets/{secret}", {"description": "Two"}, headers={"if-match": etag}
    )
    assert stale.status_code == 412
    mismatch = await api.send("PUT", f"/20180608/secrets/{secret}", {"currentVersionNumber": 9})
    assert (mismatch.status_code, mismatch.json()["code"]) == (409, "Conflict")
    bad_mark = await api.send("PUT", f"/20180608/secrets/{secret}", {"freeformTags": "x"})
    assert bad_mark.json()["code"] == "InvalidParameter"
    bad_flag = await api.send("PUT", f"/20180608/secrets/{secret}", {"enableAutoGeneration": 1})
    assert bad_flag.json()["code"] == "InvalidParameter"
    no_gen = await api.send("PUT", f"/20180608/secrets/{secret}", {"enableAutoGeneration": True})
    assert no_gen.json()["code"] == "InvalidParameter"
    rotating = await api.send(
        "PUT", f"/20180608/secrets/{secret}", {"rotationConfig": {"targetSystemDetails": {}}}
    )
    assert rotating.status_code == 501
    missing = await api.send("PUT", "/20180608/secrets/ocid1.vaultsecret.oc1..ff", {})
    assert missing.status_code == 404


async def test_two_changes_at_once_only_the_first_wins(api: Api) -> None:
    secret = await made(api)
    etag = (await api.send("GET", f"/20180608/secrets/{secret}")).headers["etag"]
    first = await api.send(
        "PUT", f"/20180608/secrets/{secret}", {"description": "A"}, headers={"if-match": etag}
    )
    second = await api.send(
        "PUT", f"/20180608/secrets/{secret}", {"description": "B"}, headers={"if-match": etag}
    )
    assert first.status_code == 200 and second.status_code == 412
    final = await api.send("GET", f"/20180608/secrets/{secret}")
    assert final.json()["description"] == "A"


async def test_a_new_value_becomes_current_and_pending_stays_pending(api: Api) -> None:
    secret = await made(api)
    second = await api.send(
        "PUT",
        f"/20180608/secrets/{secret}",
        {"secretContent": content("two", name="v-two")},
    )
    assert second.status_code == 200 and second.json()["currentVersionNumber"] == 2
    pending = await api.send(
        "PUT",
        f"/20180608/secrets/{secret}",
        {"secretContent": content("three", stage="PENDING")},
    )
    assert pending.json()["currentVersionNumber"] == 2
    versions = await api.send("GET", f"/20180608/secrets/{secret}/versions")
    stages = {v["versionNumber"]: v["stages"] for v in versions.json()}
    assert stages == {1: ["PREVIOUS"], 2: ["CURRENT"], 3: ["PENDING"]}
    named = await api.send(
        "PUT",
        f"/20180608/secrets/{secret}",
        {"secretContent": content("four", name="v-two")},
    )
    assert named.json()["code"] == "Conflict"
    unnamed = await api.send(
        "PUT", f"/20180608/secrets/{secret}", {"secretContent": content("five", name="x")}
    )
    assert unnamed.status_code == 200


async def test_a_version_can_be_read_and_the_list_is_paged(api: Api) -> None:
    secret = await made(api)
    for text in ("two", "three"):
        await api.send("PUT", f"/20180608/secrets/{secret}", {"secretContent": content(text)})
    one = await api.send("GET", f"/20180608/secrets/{secret}/version/1")
    assert one.json()["versionNumber"] == 1 and one.json()["contentType"] == "BASE64"
    assert one.json()["name"] == "1"
    missing = await api.send("GET", f"/20180608/secrets/{secret}/version/9")
    assert (missing.status_code, missing.json()["code"]) == (404, "NotAuthorizedOrNotFound")
    bad = await api.send("GET", f"/20180608/secrets/{secret}/version/one")
    assert bad.json()["code"] == "InvalidParameter"
    page = await api.send(
        "GET", f"/20180608/secrets/{secret}/versions", query="limit=2&sortOrder=ASC"
    )
    assert [v["versionNumber"] for v in page.json()] == [1, 2]
    nxt = await api.send(
        "GET",
        f"/20180608/secrets/{secret}/versions",
        query=f"limit=2&sortOrder=ASC&page={page.headers['opc-next-page']}",
    )
    assert [v["versionNumber"] for v in nxt.json()] == [3]
    newest = await api.send("GET", f"/20180608/secrets/{secret}/versions")
    assert [v["versionNumber"] for v in newest.json()] == [3, 2, 1]
    for query in ("sortBy=NAME", "sortOrder=SIDEWAYS"):
        answer = await api.send("GET", f"/20180608/secrets/{secret}/versions", query=query)
        assert answer.json()["code"] == "InvalidParameter"


async def test_a_secret_is_scheduled_for_deletion_and_can_be_restored(api: Api) -> None:
    secret = await made(api)
    when = (datetime.now(UTC) + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    scheduled = await api.send(
        "POST", f"/20180608/secrets/{secret}/actions/scheduleDeletion", {"timeOfDeletion": when}
    )
    assert scheduled.status_code == 200 and scheduled.headers["etag"]
    got = await api.send("GET", f"/20180608/secrets/{secret}")
    assert got.json()["lifecycleState"] == "PENDING_DELETION"
    assert got.json()["timeOfDeletion"].endswith("Z")
    again = await api.send("POST", f"/20180608/secrets/{secret}/actions/scheduleDeletion", {})
    assert (again.status_code, again.json()["code"]) == (409, "Conflict")
    locked = await api.send("PUT", f"/20180608/secrets/{secret}", {"description": "x"})
    assert (locked.status_code, locked.json()["code"]) == (409, "Conflict")
    pending_version = await api.send(
        "POST", f"/20180608/secrets/{secret}/version/1/actions/scheduleDeletion", {}
    )
    assert pending_version.status_code == 409
    pending_compartment = await api.send(
        "POST", f"/20180608/secrets/{secret}/actions/changeCompartment", {"compartmentId": "c"}
    )
    assert pending_compartment.status_code == 409
    restored = await api.send("POST", f"/20180608/secrets/{secret}/actions/cancelDeletion")
    assert restored.status_code == 200
    again_cancel = await api.send("POST", f"/20180608/secrets/{secret}/actions/cancelDeletion")
    assert again_cancel.json()["code"] == "Conflict"
    default = await api.send("POST", f"/20180608/secrets/{secret}/actions/scheduleDeletion")
    assert default.status_code == 200
    await api.send("POST", f"/20180608/secrets/{secret}/actions/cancelDeletion")
    for bad in (
        (datetime.now(UTC) + timedelta(hours=2)).isoformat(),
        (datetime.now(UTC) + timedelta(days=31)).isoformat(),
        "2030-01-01T00:00:00",
        5,
    ):
        answer = await api.send(
            "POST", f"/20180608/secrets/{secret}/actions/scheduleDeletion", {"timeOfDeletion": bad}
        )
        assert answer.json()["code"] == "InvalidParameter", bad


async def test_a_secret_past_its_deletion_time_is_gone(api: Api, cloud: FastAPI) -> None:
    secret = await made(api)
    await api.send("POST", f"/20180608/secrets/{secret}/actions/scheduleDeletion")
    await change(cloud, CloudSecret, row_id(secret), purge_at=datetime(2000, 1, 1, tzinfo=UTC))
    gone = await api.send("GET", f"/20180608/secrets/{secret}")
    assert gone.status_code == 404


async def test_a_compartment_change_is_replayed_by_its_token(api: Api) -> None:
    secret = await made(api)
    moved = await api.send(
        "POST",
        f"/20180608/secrets/{secret}/actions/changeCompartment",
        {"compartmentId": "ocid1.compartment.oc1..new"},
        headers={"opc-retry-token": "move-1"},
    )
    assert moved.status_code == 200
    replay = await api.send(
        "POST",
        f"/20180608/secrets/{secret}/actions/changeCompartment",
        {"compartmentId": "ocid1.compartment.oc1..other"},
        headers={"opc-retry-token": "move-1"},
    )
    assert replay.status_code == 200
    got = await api.send("GET", f"/20180608/secrets/{secret}")
    assert got.json()["compartmentId"] == "ocid1.compartment.oc1..new"
    no_id = await api.send("POST", f"/20180608/secrets/{secret}/actions/changeCompartment", {})
    assert no_id.json()["code"] == "MissingParameter"
    stale = await api.send(
        "POST",
        f"/20180608/secrets/{secret}/actions/changeCompartment",
        {"compartmentId": "x"},
        headers={"if-match": "nope"},
    )
    assert stale.status_code == 412


async def test_rotation_is_refused_with_a_plain_sentence(api: Api) -> None:
    secret = await made(api)
    for action in ("rotate", "cancelRotation"):
        answer = await api.send("POST", f"/20180608/secrets/{secret}/actions/{action}")
        assert (answer.status_code, answer.json()["code"]) == (501, "MethodNotImplemented")
        assert "Autonomous Database" in answer.json()["message"]
    missing = await api.send("POST", "/20180608/secrets/ocid1.vaultsecret.oc1..ff/actions/rotate")
    assert missing.status_code == 404


async def test_a_version_deletion_is_scheduled_and_cancelled(api: Api) -> None:
    secret = await made(api)
    await api.send("PUT", f"/20180608/secrets/{secret}", {"secretContent": content("two")})
    when = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    first = await api.send(
        "POST",
        f"/20180608/secrets/{secret}/version/1/actions/scheduleDeletion",
        {"timeOfDeletion": when},
    )
    assert first.status_code == 200
    one = await api.send("GET", f"/20180608/secrets/{secret}/version/1")
    assert one.json()["timeOfDeletion"].endswith("Z")
    again = await api.send(
        "POST", f"/20180608/secrets/{secret}/version/1/actions/scheduleDeletion", {}
    )
    assert again.json()["code"] == "Conflict"
    cancelled = await api.send(
        "POST", f"/20180608/secrets/{secret}/version/1/actions/cancelDeletion"
    )
    assert cancelled.status_code == 200
    not_pending = await api.send(
        "POST", f"/20180608/secrets/{secret}/version/1/actions/cancelDeletion"
    )
    assert not_pending.json()["code"] == "Conflict"
    default = await api.send(
        "POST", f"/20180608/secrets/{secret}/version/2/actions/scheduleDeletion"
    )
    assert default.status_code == 200
    missing = await api.send(
        "POST", f"/20180608/secrets/{secret}/version/9/actions/scheduleDeletion", {}
    )
    assert missing.status_code == 404
    missing_cancel = await api.send(
        "POST", f"/20180608/secrets/{secret}/version/9/actions/cancelDeletion"
    )
    assert missing_cancel.status_code == 404
    bad_time = await api.send(
        "POST",
        f"/20180608/secrets/{secret}/version/1/actions/scheduleDeletion",
        {"timeOfDeletion": "soon"},
    )
    assert bad_time.json()["code"] == "InvalidParameter"
