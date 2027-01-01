"""Oracle Vault's retrieval calls, the timing of versions, the reuse rule and the removal loop."""

import base64
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.cloud import secret_store
from app.cloud.call import Refused
from app.cloud.secrets import oracle_shape as shape
from app.cloud.secrets import purge_versions
from app.models import CloudSecret, CloudSecretVersion

from .conftest import SECRET
from .secrets_support import rsa_pair, store_key
from .test_secrets_oracle import (
    COMPARTMENT,
    KEY,
    LIMITED,
    SECRET_PREFIX,
    VAULT,
    Api,
    change,
    content,
    made,
    other_key,
    row_id,
    secret_body,
)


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


def decoded(bundle: httpx.Response) -> str:
    assert bundle.status_code == 200, bundle.text
    return base64.b64decode(bundle.json()["secretBundleContent"]["content"]).decode()


def past(days: int) -> str:
    return (datetime.now(UTC) - timedelta(days=days)).isoformat()


async def with_versions(api: Api) -> str:
    """A secret with three versions: 1 PREVIOUS, 2 CURRENT named v-two, 3 PENDING."""
    secret = await made(api)
    await api.send(
        "PUT", f"/20180608/secrets/{secret}", {"secretContent": content("two", name="v-two")}
    )
    await api.send(
        "PUT", f"/20180608/secrets/{secret}", {"secretContent": content("three", stage="PENDING")}
    )
    return secret


async def test_a_bundle_gives_the_value_of_the_current_version_or_the_one_named(api: Api) -> None:
    secret = await with_versions(api)
    current = await api.send("GET", f"/20190301/secretbundles/{secret}")
    assert decoded(current) == "two"
    body = current.json()
    assert body["versionNumber"] == 2 and body["versionName"] == "v-two"
    assert body["stages"] == ["CURRENT"] and body["metadata"] == {}
    assert body["secretBundleContent"]["contentType"] == "BASE64"
    path = f"/20190301/secretbundles/{secret}"
    assert decoded(await api.send("GET", path, query="versionNumber=1")) == "hello"
    assert decoded(await api.send("GET", path, query="secretVersionName=v-two")) == "two"
    assert decoded(await api.send("GET", path, query="stage=PREVIOUS")) == "hello"
    assert decoded(await api.send("GET", path, query="stage=PENDING")) == "three"
    assert decoded(await api.send("GET", path, query="stage=LATEST")) == "three"
    assert (await api.send("GET", path, query="stage=DEPRECATED")).status_code == 404
    for query in (
        "versionNumber=1&stage=CURRENT",
        "versionNumber=x",
        "stage=NEWEST",
        "versionNumber=9",
        "secretVersionName=nobody",
    ):
        answer = await api.send("GET", path, query=query)
        assert answer.status_code in (400, 404), query


async def test_a_bundle_by_name_needs_the_name_and_vault(
    api: Api, cloud: FastAPI, http: httpx.AsyncClient
) -> None:
    secret = await made(api)
    path = "/20190301/secretbundles/actions/getByName"
    by_name = await api.send("POST", path, query=f"secretName=app-one&vaultId={VAULT}")
    assert decoded(by_name) == "hello"
    assert (await api.send("POST", path, query="secretName=app-one")).json()[
        "code"
    ] == "MissingParameter"
    wrong_vault = await api.send("POST", path, query="secretName=app-one&vaultId=other")
    assert wrong_vault.json()["code"] == "NotAuthorizedOrNotFound"
    await change(cloud, CloudSecret, row_id(secret), purge_at=datetime(2000, 1, 1, tzinfo=UTC))
    removed = await api.send("POST", path, query=f"secretName=app-one&vaultId={VAULT}")
    assert removed.status_code == 404
    await made(api, "other-one")
    limited = await other_key(cloud, LIMITED, "app-", http)
    refused = await limited.send("POST", path, query=f"secretName=other-one&vaultId={VAULT}")
    assert (refused.status_code, refused.json()["code"]) == (403, "NotAuthorized")


async def test_a_bundle_of_a_pending_deletion_secret_is_not_given(api: Api) -> None:
    secret = await made(api)
    await api.send("POST", f"/20180608/secrets/{secret}/actions/scheduleDeletion")
    answer = await api.send("GET", f"/20190301/secretbundles/{secret}")
    assert (answer.status_code, answer.json()["code"]) == (404, "NotAuthorizedOrNotFound")
    unknown = await api.send("GET", f"/20190301/secretbundles/{SECRET_PREFIX}ff")
    assert unknown.status_code == 404
    wrong = await api.send("DELETE", f"/20190301/secretbundles/{secret}")
    assert wrong.status_code == 405
    nothing = await api.send("GET", "/20190301/other")
    assert nothing.json()["code"] == "NotFound"


async def test_bundle_versions_are_listed_and_paged(api: Api) -> None:
    secret = await with_versions(api)
    first = await api.send(
        "GET", f"/20190301/secretbundles/{secret}/versions", query="limit=2&sortOrder=ASC"
    )
    assert [v["versionNumber"] for v in first.json()] == [1, 2]
    assert first.json()[1]["stages"] == ["CURRENT"]
    nxt = await api.send(
        "GET",
        f"/20190301/secretbundles/{secret}/versions",
        query=f"limit=2&sortOrder=ASC&page={first.headers['opc-next-page']}",
    )
    assert [v["versionName"] for v in nxt.json()] == ["3"]
    newest = await api.send(
        "GET", f"/20190301/secretbundles/{secret}/versions", query="sortBy=VERSION_NUMBER"
    )
    assert [v["versionNumber"] for v in newest.json()] == [3, 2, 1]
    bad = await api.send("GET", f"/20190301/secretbundles/{secret}/versions", query="sortBy=NAME")
    assert bad.json()["code"] == "InvalidParameter"


async def test_a_forged_page_offset_is_refused(api: Api) -> None:
    await made(api, "app-one")
    await made(api, "app-two")
    filters = [("compartmentId", COMPARTMENT)]
    digest = secret_store.digest("secrets", filters)
    for offset in ("x", -1):
        token = secret_store.seal_page(SECRET, "oracle", digest, {"o": offset})
        answer = await api.send(
            "GET", "/20180608/secrets", query=f"compartmentId={COMPARTMENT}&page={token}"
        )
        assert answer.json()["code"] == "InvalidParameter", offset


async def test_a_version_past_its_deletion_time_is_gone_and_the_loop_destroys_it(
    api: Api, cloud: FastAPI
) -> None:
    secret = await with_versions(api)
    when = (datetime.now(UTC) + timedelta(days=5)).isoformat()
    scheduled = await api.send(
        "POST",
        f"/20180608/secrets/{secret}/version/1/actions/scheduleDeletion",
        {"timeOfDeletion": when},
    )
    assert scheduled.status_code == 200
    assert (
        decoded(await api.send("GET", f"/20190301/secretbundles/{secret}", query="versionNumber=1"))
        == "hello"
    )
    async with cloud.state.sessions.begin() as session:
        version = await session.scalar(
            select(CloudSecretVersion.id).where(CloudSecretVersion.number == 1)
        )
    assert version is not None
    await change(cloud, CloudSecretVersion, version, settings={"deleteAt": past(1)})
    gone = await api.send("GET", f"/20190301/secretbundles/{secret}", query="versionNumber=1")
    assert gone.status_code == 404
    async with cloud.state.sessions.begin() as session:
        await purge_versions(session, datetime.now(UTC))
    async with cloud.state.sessions.begin() as session:
        row = await session.get(CloudSecretVersion, version)
        assert row is not None and row.value is None and row.state == "DELETED"
    listed = await api.send("GET", f"/20180608/secrets/{secret}/versions", query="sortOrder=ASC")
    assert listed.json()[0]["timeOfDeletion"] is not None
    cancelled = await api.send(
        "POST", f"/20180608/secrets/{secret}/version/1/actions/cancelDeletion"
    )
    assert cancelled.json()["code"] == "Conflict"


async def test_a_version_scheduled_for_later_is_readable_until_then(
    api: Api, cloud: FastAPI
) -> None:
    secret = await with_versions(api)
    later = (datetime.now(UTC) + timedelta(days=4)).isoformat()
    await api.send(
        "POST",
        f"/20180608/secrets/{secret}/version/2/actions/scheduleDeletion",
        {"timeOfDeletion": later},
    )
    path = f"/20190301/secretbundles/{secret}"
    assert decoded(await api.send("GET", path)) == "two"
    async with cloud.state.sessions.begin() as session:
        version = await session.scalar(
            select(CloudSecretVersion.id).where(CloudSecretVersion.number == 2)
        )
    await change(cloud, CloudSecretVersion, version, settings={"deleteAt": past(1)})
    assert (await api.send("GET", path)).status_code == 404
    keep = (datetime.now(UTC) + timedelta(days=2)).isoformat()
    await api.send(
        "POST",
        f"/20180608/secrets/{secret}/version/1/actions/scheduleDeletion",
        {"timeOfDeletion": keep},
    )
    async with cloud.state.sessions.begin() as session:
        await purge_versions(session, datetime.now(UTC))
    assert (await api.send("GET", path, query="versionNumber=1")).status_code == 200


async def test_an_expiry_blocks_the_value_only_when_the_rule_says_so(
    api: Api, cloud: FastAPI
) -> None:
    later = (datetime.now(UTC) + timedelta(days=100)).isoformat()
    blocked = await made(
        api,
        "blocked",
        secretRules=[
            {
                "ruleType": "SECRET_EXPIRY_RULE",
                "secretVersionExpiryInterval": "P30D",
                "isSecretContentRetrievalBlockedOnExpiry": True,
            }
        ],
    )
    open_one = await made(
        api,
        "open",
        secretRules=[{"ruleType": "SECRET_EXPIRY_RULE", "secretVersionExpiryInterval": "P30D"}],
    )
    absolute = await made(
        api,
        "absolute",
        secretRules=[
            {
                "ruleType": "SECRET_EXPIRY_RULE",
                "timeOfAbsoluteExpiry": later,
                "isSecretContentRetrievalBlockedOnExpiry": True,
            }
        ],
    )
    version = await api.send("GET", f"/20180608/secrets/{blocked}/version/1")
    assert version.json()["timeOfExpiry"].endswith("Z")
    plain_version = await api.send("GET", f"/20180608/secrets/{open_one}/version/1")
    assert plain_version.json()["timeOfExpiry"].endswith("Z")
    async with cloud.state.sessions.begin() as session:
        rows = list(await session.scalars(select(CloudSecretVersion)))
        for item in rows:
            item.settings = {**item.settings, "expiresAt": past(1)}
    assert (await api.send("GET", f"/20190301/secretbundles/{blocked}")).json()[
        "code"
    ] == "NotAllowed"
    assert decoded(await api.send("GET", f"/20190301/secretbundles/{open_one}")) == "hello"
    await change(cloud, CloudSecret, row_id(absolute), expires_at=datetime(2000, 1, 1, tzinfo=UTC))
    assert (await api.send("GET", f"/20190301/secretbundles/{absolute}")).status_code == 403


async def test_the_reuse_rule_refuses_an_old_value_and_can_count_the_destroyed(
    api: Api, cloud: FastAPI
) -> None:
    rule = [{"ruleType": "SECRET_REUSE_RULE", "isEnforcedOnDeletedSecretVersions": False}]
    plain = await made(api, "plain", secretRules=rule)
    await api.send("PUT", f"/20180608/secrets/{plain}", {"secretContent": content("two")})
    again = await api.send("PUT", f"/20180608/secrets/{plain}", {"secretContent": content("hello")})
    assert (again.status_code, again.json()["code"]) == (409, "Conflict")
    strict = [{"ruleType": "SECRET_REUSE_RULE", "isEnforcedOnDeletedSecretVersions": True}]
    kept = await made(api, "kept", secretRules=strict)
    await api.send("PUT", f"/20180608/secrets/{kept}", {"secretContent": content("two")})
    await change(
        cloud, CloudSecretVersion, await _version_id(cloud, kept, 1), settings={"deleteAt": past(1)}
    )
    async with cloud.state.sessions.begin() as session:
        await purge_versions(session, datetime.now(UTC))
    refused = await api.send(
        "PUT", f"/20180608/secrets/{kept}", {"secretContent": content("hello")}
    )
    assert refused.json()["code"] == "Conflict"
    loose = await made(api, "loose", secretRules=rule)
    await api.send("PUT", f"/20180608/secrets/{loose}", {"secretContent": content("two")})
    await change(
        cloud,
        CloudSecretVersion,
        await _version_id(cloud, loose, 1),
        settings={"deleteAt": past(1)},
    )
    async with cloud.state.sessions.begin() as session:
        await purge_versions(session, datetime.now(UTC))
    allowed = await api.send(
        "PUT", f"/20180608/secrets/{loose}", {"secretContent": content("hello")}
    )
    assert allowed.status_code == 200


async def _version_id(cloud: FastAPI, ocid: str, number: int) -> int:
    async with cloud.state.sessions.begin() as session:
        version = await session.scalar(
            select(CloudSecretVersion.id).where(
                CloudSecretVersion.secret_id == row_id(ocid), CloudSecretVersion.number == number
            )
        )
    assert version is not None
    return int(version)


async def test_a_generated_version_comes_from_an_update_that_asks_for_it(api: Api) -> None:
    ctx = {"generationType": "BYTES", "generationTemplate": "BYTES_1024"}
    secret = await made(api, "gen", secretGenerationContext=ctx)
    asked = await api.send("PUT", f"/20180608/secrets/{secret}", {"enableAutoGeneration": True})
    assert asked.status_code == 200 and asked.json()["currentVersionNumber"] == 2
    bundle = await api.send("GET", f"/20190301/secretbundles/{secret}")
    assert len(base64.b64decode(bundle.json()["secretBundleContent"]["content"])) == 1024
    assert bundle.json()["versionNumber"] == 2
    version = await api.send("GET", f"/20180608/secrets/{secret}/version/2")
    assert version.json()["isContentAutoGenerated"] is True
    newer = {"generationType": "BYTES", "generationTemplate": "BYTES_512"}
    changed = await api.send(
        "PUT", f"/20180608/secrets/{secret}", {"secretGenerationContext": newer}
    )
    assert changed.json()["secretGenerationContext"] == newer
    bad = await api.send("PUT", f"/20180608/secrets/{secret}", {"secretGenerationContext": "x"})
    assert bad.json()["code"] == "InvalidParameter"


async def test_a_reuse_rule_without_a_flag_is_not_enforced_on_deleted(api: Api) -> None:
    answer = await api.send(
        "POST",
        "/20180608/secrets",
        secret_body("rules-one", secretRules=[{"ruleType": "SECRET_REUSE_RULE"}]),
    )
    assert answer.status_code == 200
    assert answer.json()["secretRules"] == [
        {"ruleType": "SECRET_REUSE_RULE", "isEnforcedOnDeletedSecretVersions": False}
    ]


def test_the_helpers_refuse_what_they_should() -> None:
    with pytest.raises(Refused, match="JSON object"):
        shape.body_of(b"[1]")
    assert shape.body_of(b"  ") == {}
    for bad in (b"{", b"\xff"):
        with pytest.raises(Refused, match="not JSON"):
            shape.body_of(bad)
    with pytest.raises(Refused, match="a string"):
        shape.text({"k": 1}, "k")
    with pytest.raises(Refused, match="cannot be stored"):
        shape.text({"k": "a\x00"}, "k")
    with pytest.raises(Refused, match="longer"):
        shape.text({"k": "abc"}, "k", limit=2)
    with pytest.raises(Refused, match="an object"):
        shape.mapping({"k": []}, "k")
    with pytest.raises(Refused, match="true or false"):
        shape.flag({"k": "x"}, "k")
    with pytest.raises(Refused, match="one of"):
        shape.choice("X", ("A", "B"), "name")
    with pytest.raises(Refused, match="whole number"):
        shape.int_value("x", "versionNumber")
    with pytest.raises(Refused, match="1 to 1000"):
        shape.limit_of({"limit": "5000"})
    for bad in (5, "not a time", "2027-01-01T00:00:00"):
        with pytest.raises(Refused):
            shape.when_given(bad, "timeOfDeletion")
    now = datetime.now(UTC)
    assert shape.deletion_time(None, now) == now + timedelta(days=30)
    with pytest.raises(Refused, match="1 to 30 days"):
        shape.deletion_time((now + timedelta(days=40)).isoformat(), now)


def test_the_rules_and_values_are_checked_and_kept_as_sent() -> None:
    now = datetime.now(UTC)
    with pytest.raises(Refused, match="a list"):
        shape.rules({"x": 1}, now)
    with pytest.raises(Refused, match="P1D to P90D"):
        shape.rules([{"ruleType": "SECRET_EXPIRY_RULE", "secretVersionExpiryInterval": 5}], now)
    stored, absolute = shape.rules(
        [
            {"ruleType": "SECRET_EXPIRY_RULE", "secretVersionExpiryInterval": "P2D"},
            {"ruleType": "SECRET_REUSE_RULE", "isEnforcedOnDeletedSecretVersions": True},
        ],
        now,
    )
    assert absolute is None and stored["versionDays"] == 2 and stored["reuseDeleted"] is True
    assert stored["list"][0]["timeOfAbsoluteExpiry"] is None
    for bad in (
        {"ruleType": "SECRET_EXPIRY_RULE", "secretVersionExpiryInterval": "P0D"},
        {"ruleType": "SECRET_EXPIRY_RULE", "secretVersionExpiryInterval": "30 days"},
    ):
        with pytest.raises(Refused):
            shape.rules([bad], now)
    with pytest.raises(Refused, match="must be an object"):
        shape.rules(["x"], now)
    with pytest.raises(Refused, match="content is required"):
        shape.parse_content({"contentType": "BASE64"})
    with pytest.raises(Refused, match="base64"):
        shape.parse_content({"contentType": "BASE64", "content": "QQ="})
    with pytest.raises(Refused, match="must be a string"):
        shape.parse_content({"contentType": "BASE64", "content": 1})
    with pytest.raises(Refused, match="an object"):
        shape.parse_content("x")
    assert shape.parse_content({"contentType": "BASE64", "content": "QQ=="}).stage == "CURRENT"
    assert shape.parse_content({"contentType": "BASE64", "content": "QQ=="}).plain == b"A"


def test_generation_is_checked_and_each_kind_is_made() -> None:
    with pytest.raises(Refused, match="an object"):
        shape.generation([])
    with pytest.raises(Refused, match="not built"):
        shape.generation({"generationType": "BYTES", "secretTemplate": "x"})
    with pytest.raises(Refused, match="template"):
        shape.generation({"generationType": "BYTES", "generationTemplate": "SSH"})
    with pytest.raises(Refused, match="passphraseLength is only"):
        shape.generation(
            {"generationType": "SSH_KEY", "generationTemplate": "RSA_2048", "passphraseLength": 3}
        )
    with pytest.raises(Refused, match="passphraseLength must"):
        shape.generation(
            {
                "generationType": "PASSPHRASE",
                "generationTemplate": "DBAAS_DEFAULT_PASSWORD",
                "passphraseLength": 1000,
            }
        )
    short = shape.generation(
        {"generationType": "PASSPHRASE", "generationTemplate": "DBAAS_DEFAULT_PASSWORD"}
    )
    assert short is not None and short["passphraseLength"] == shape.PASSPHRASE_DEFAULT
    made_text = shape.generated(short).plain
    assert len(made_text) == shape.PASSPHRASE_DEFAULT
    assert shape.generated({"generationType": "BYTES", "generationTemplate": "BYTES_512"}).generated


def test_a_retry_token_is_replayed_only_for_its_operation_and_a_day() -> None:
    now = datetime.now(UTC)
    record = shape.retry_record("create", "tok", now)
    assert record is not None
    assert shape.retry_record("create", None, now) is None
    assert shape.replayed(record, "create", "tok", now)
    assert not shape.replayed(record, "rotate", "tok", now)
    assert not shape.replayed(record, "create", "other", now)
    assert not shape.replayed(None, "create", "tok", now)
    assert not shape.replayed(record, "create", None, now)
    with pytest.raises(Refused, match="24 hours"):
        shape.replayed(record, "create", "tok", now + timedelta(hours=25))


def test_a_row_number_is_read_only_from_our_ocids() -> None:
    with pytest.raises(Refused):
        shape.row_number("ocid1.vault.oc1..x")
    with pytest.raises(Refused):
        shape.row_number(f"{shape.OCID}xyz")
    assert shape.row_number(f"{shape.OCID}1f") == 31


def test_the_version_choice_and_the_pick_follow_the_stages() -> None:
    assert shape.version_choice({}) == ("stage", "CURRENT")
    assert shape.version_choice({"versionNumber": "3"}) == ("number", 3)
    assert shape.version_choice({"secretVersionName": "x"}) == ("name", "x")
    assert shape.version_choice({"stage": "PENDING"}) == ("stage", "PENDING")
    with pytest.raises(Refused):
        shape.version_choice({"stage": "ONE", "versionNumber": "1"})
    now = datetime.now(UTC)

    def version(number: int, stages: list[str], name: str = "") -> CloudSecretVersion:
        return CloudSecretVersion(
            number=number,
            name=name or str(number),
            state="ACTIVE",
            labels={"stages": stages},
            settings={},
            created_at=now,
        )

    versions = [version(1, ["PREVIOUS"]), version(2, ["CURRENT"], "named"), version(3, ["PENDING"])]
    assert shape.pick(versions, ("number", 2), now) is versions[1]
    assert shape.pick(versions, ("name", "named"), now) is versions[1]
    assert shape.pick(versions, ("name", "none"), now) is None
    assert shape.pick(versions, ("stage", "LATEST"), now) is versions[2]
    assert shape.pick(versions, ("stage", "DEPRECATED"), now) is None
    assert shape.pick([], ("stage", "LATEST"), now) is None


def test_expiry_and_pending_are_read_from_the_version_settings() -> None:
    now = datetime.now(UTC)
    version = CloudSecretVersion(
        number=1,
        name="1",
        state="ACTIVE",
        labels={"stages": []},
        settings={"deleteAt": (now + timedelta(days=1)).isoformat()},
        created_at=now,
    )
    assert shape.pending(version, now) and shape.readable(version, now)
    version.settings = {}
    assert not shape.pending(version, now) and shape.readable(version, now)
    version.state = "DELETED"
    assert not shape.readable(version, now)
    row = CloudSecret(
        cloud="oracle",
        scope=VAULT,
        name="x",
        settings={"rules": {"blocked": False}},
        expires_at=now - timedelta(days=1),
        created_at=now,
        updated_at=now,
    )
    assert not shape.expired(row, version, now)
    row.settings = {"rules": {"blocked": True}}
    assert shape.expired(row, version, now)
    row.expires_at = None
    version.settings = {"expiresAt": (now + timedelta(days=1)).isoformat()}
    assert not shape.expired(row, version, now)
    version.settings = {"expiresAt": (now - timedelta(days=1)).isoformat()}
    assert shape.expired(row, version, now)
    assert shape.timestamp(None) is None
    assert shape.lifecycle(row) == "ACTIVE"
    row.deleted_at = now
    assert shape.lifecycle(row) == "PENDING_DELETION"


async def test_a_version_can_be_timed_once_and_a_bad_number_is_refused(api: Api) -> None:
    secret = await made(api)
    assert (await api.send("GET", f"/20180608/secrets/{secret}/version/1")).status_code == 200
    answer = await api.send(
        "POST",
        f"/20180608/secrets/{secret}/version/1/actions/scheduleDeletion",
        {"timeOfDeletion": (datetime.now(UTC) + timedelta(days=3)).isoformat()},
    )
    assert answer.status_code == 200
    again = await api.send(
        "POST", f"/20180608/secrets/{secret}/version/1/actions/scheduleDeletion", {}
    )
    assert again.json()["code"] == "Conflict"
    unknown = await api.send("GET", f"/20180608/secrets/{secret}/version/x")
    assert unknown.json()["code"] == "InvalidParameter"


async def test_the_secret_of_another_cloud_is_not_seen_here(api: Api, cloud: FastAPI) -> None:
    secret = await made(api)
    async with cloud.state.sessions.begin() as session:
        row = await session.get(CloudSecret, row_id(secret))
        assert row is not None
        row.cloud = "amazon"
    answer = await api.send("GET", f"/20180608/secrets/{secret}")
    assert answer.status_code == 404
    assert answer.headers["opc-request-id"]
