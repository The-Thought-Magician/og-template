"""Memorystore and Cloud SQL calls over HTTP that the other Memorystore tests do not reach: null and
invalid settings, names and masks, pages and their tokens, operations that are running or failed,
keys without a SQL prefix, a value the database cannot store, an unexpected failure, and the calls
this server does not build. The fixtures and the fake driver are those of the Memorystore tests.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from app.cloud import auth, secret_store
from app.cloud.sql import google as sql_google
from app.cloud.sql import google_engine as engine
from app.config import Settings

from .secrets_support import jwt
from .test_sql_google_memorystore_http import (  # noqa: F401  (the fixtures and helpers of those tests)
    BASE,
    LOCATION,
    Client,
    FakeDriver,
    _client,
    create,
    driver,
    http,
    other,
    owner,
    refusal,
)

SQL_HOST = "sqladmin.localhost"
SQL_API = "https://sqladmin.googleapis.com/"
INSTANCES = f"{BASE}/locations/{LOCATION}/instances"
OPERATIONS = f"{BASE}/locations/{LOCATION}/operations"
VALKEY = {"engineVersion": "VALKEY_8_0"}


def name_of(instance: dict[str, Any]) -> str:
    return str(instance["name"]).rsplit("/", 1)[1]


def sql_headers(owner: Client) -> dict[str, str]:
    """A token for the Cloud SQL API, signed with the key of the Memorystore client."""
    now = datetime.now(UTC)
    email = owner.key["client_email"]
    header = {"alg": "RS256", "typ": "JWT", "kid": owner.key["private_key_id"]}
    claims = {
        "iss": email,
        "sub": email,
        "aud": SQL_API,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    assert isinstance(owner.private, rsa.RSAPrivateKey)
    return {"authorization": f"Bearer {jwt(owner.private, header, claims)}", "host": SQL_HOST}


async def test_a_null_node_type_gets_the_default_node(owner: Client, driver: FakeDriver) -> None:
    made = await create(owner, "cache-1", body=VALKEY | {"nodeType": None})
    assert made.status_code == 200, made.text
    got = await owner.call("GET", f"{INSTANCES}/cache-1")
    assert got.json()["nodeType"] == "SHARED_CORE_NANO"


async def test_null_engine_configs_and_labels_are_empty_and_set_ones_are_kept(
    owner: Client, driver: FakeDriver
) -> None:
    await create(owner, "cache-1", body=VALKEY | {"engineConfigs": None, "labels": None})
    await create(
        owner,
        "cache-2",
        body=VALKEY
        | {"engineConfigs": {"maxmemory-policy": "allkeys-lru"}, "labels": {"team": "app"}},
    )
    plain = (await owner.call("GET", f"{INSTANCES}/cache-1")).json()
    assert plain["engineConfigs"] == {}
    assert plain["labels"] == {}
    kept = (await owner.call("GET", f"{INSTANCES}/cache-2")).json()
    assert kept["engineConfigs"] == {"maxmemory-policy": "allkeys-lru"}
    assert kept["labels"] == {"team": "app"}


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("engineConfigs", ["maxmemory-policy"]),
        ("engineConfigs", {"maxclients": 70000}),
        ("engineConfigs", {"no-such-config": "1"}),
        ("labels", {str(number): "x" for number in range(65)}),
        ("deletionProtectionEnabled", "yes"),
    ],
)
async def test_a_setting_of_the_wrong_shape_or_value_is_invalid(
    owner: Client, driver: FakeDriver, field: str, value: object
) -> None:
    response = await create(owner, "cache-1", body=VALKEY | {field: value})
    refusal(response, 400, "INVALID_ARGUMENT")
    assert (await owner.call("GET", f"{INSTANCES}/cache-1")).status_code == 404


async def test_a_sharded_create_is_not_built(owner: Client, driver: FakeDriver) -> None:
    response = await create(owner, "cache-1", body=VALKEY | {"shardCount": 3})
    refusal(response, 501, "UNIMPLEMENTED")
    assert "Sharding" in response.json()["error"]["message"]


async def test_a_body_name_that_differs_from_the_instance_id_is_refused(
    owner: Client, driver: FakeDriver
) -> None:
    body = VALKEY | {"name": f"projects/p/locations/{LOCATION}/instances/cache-2"}
    refusal(await create(owner, "cache-1", body=body), 400, "INVALID_ARGUMENT")


async def test_an_update_may_not_change_a_field_that_is_not_updatable(
    owner: Client, driver: FakeDriver
) -> None:
    await create(owner, "cache-1")
    response = await owner.call(
        "PATCH", f"{INSTANCES}/cache-1", query={"updateMask": "shardCount"}, body={"shardCount": 1}
    )
    refusal(response, 400, "INVALID_ARGUMENT")


async def test_the_instance_list_pages_and_a_token_of_another_position_is_refused(
    owner: Client, driver: FakeDriver, cloud_settings: Settings
) -> None:
    for name in ("cache-1", "cache-2", "cache-3"):
        assert (await create(owner, name)).status_code == 200
    first = (await owner.call("GET", INSTANCES, query={"pageSize": "2"})).json()
    assert [name_of(item) for item in first["instances"]] == ["cache-1", "cache-2"]
    second = (
        await owner.call(
            "GET", INSTANCES, query={"pageSize": "2", "pageToken": first["nextPageToken"]}
        )
    ).json()
    assert [name_of(item) for item in second["instances"]] == ["cache-3"]
    assert "nextPageToken" not in second
    digest = secret_store.digest("memorystore", "instances", "p", LOCATION)
    forged = secret_store.seal_page(
        auth.server_secret(cloud_settings), "google", digest, {"after": 7}
    )
    refusal(
        await owner.call("GET", INSTANCES, query={"pageToken": forged}), 400, "INVALID_ARGUMENT"
    )


@pytest.mark.parametrize("size", ["abc", "-1"])
async def test_a_page_size_that_is_not_a_whole_number_or_is_negative_is_refused(
    owner: Client, driver: FakeDriver, size: str
) -> None:
    response = await owner.call("GET", INSTANCES, query={"pageSize": size})
    refusal(response, 400, "INVALID_ARGUMENT")


async def test_a_key_without_a_sql_prefix_sees_no_instance_and_no_operation(
    owner: Client,
    driver: FakeDriver,
    cloud: FastAPI,
    cloud_settings: Settings,
    http: httpx.AsyncClient,
) -> None:
    made = await create(owner, "cache-1")
    op_name = made.json()["name"].rsplit("/", 1)[1]
    nobody = await _client(cloud, cloud_settings, http, None)
    assert (await nobody.call("GET", INSTANCES)).json() == {"instances": [], "unreachable": []}
    assert (await nobody.call("GET", OPERATIONS)).json() == {"operations": []}
    refusal(await nobody.call("GET", f"{OPERATIONS}/{op_name}"), 404, "NOT_FOUND")


async def test_an_operation_name_this_server_never_made_is_not_found(
    owner: Client, driver: FakeDriver
) -> None:
    refusal(await owner.call("GET", f"{OPERATIONS}/operation-not-hex"), 404, "NOT_FOUND")


async def test_an_operation_still_running_reads_back_not_done_with_no_end_time(
    owner: Client, driver: FakeDriver, cloud: FastAPI
) -> None:
    async with cloud.state.sessions.begin() as session:
        op = engine.record(
            session,
            engine.MEMORYSTORE,
            "p",
            LOCATION,
            "update",
            f"projects/p/locations/{LOCATION}/instances/cache-9",
            "RUNNING",
        )
        op_id = op.id
    got = await owner.call("GET", f"{OPERATIONS}/operation-{op_id}")
    assert got.status_code == 200, got.text
    view = got.json()
    assert view["done"] is False
    assert view["metadata"]["endTime"] is None
    assert "error" not in view


async def test_a_failed_operation_reads_back_with_its_error_and_the_grpc_code(
    owner: Client, driver: FakeDriver, cloud: FastAPI
) -> None:
    async with cloud.state.sessions.begin() as session:
        op = engine.record(
            session,
            engine.MEMORYSTORE,
            "p",
            LOCATION,
            "update",
            f"projects/p/locations/{LOCATION}/instances/cache-9",
            "DONE",
        )
        op.error = "The change failed."
        op_id = op.id
    view = (await owner.call("GET", f"{OPERATIONS}/operation-{op_id}")).json()
    assert view["done"] is True
    assert view["error"] == {"code": 13, "message": "The change failed."}


async def test_a_label_the_database_cannot_store_is_refused_as_invalid(
    owner: Client, driver: FakeDriver
) -> None:
    response = await create(owner, "cache-1", body=VALKEY | {"labels": {"team\x00": "app"}})
    refusal(response, 400, "INVALID_ARGUMENT")
    assert "cannot be stored" in response.json()["error"]["message"]


async def test_an_unexpected_failure_answers_an_internal_error_without_its_detail(
    owner: Client, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(call: object, caller: object, route: object) -> dict[str, Any]:
        raise RuntimeError("the detail that must not leave the server")

    monkeypatch.setitem(sql_google.MEM_HANDLERS, "GET projects/*/locations/*/instances/*", broken)
    response = await owner.call("GET", f"{INSTANCES}/cache-1")
    refusal(response, 500, "INTERNAL")
    assert "the detail that must not leave the server" not in response.text


async def test_a_shared_location_call_with_the_memorystore_host_is_answered_by_memorystore(
    owner: Client, driver: FakeDriver
) -> None:
    response = await owner.call("GET", f"{BASE}/locations/{LOCATION}")
    assert response.status_code == 200, response.text
    assert response.json()["locationId"] == LOCATION


async def test_a_shared_location_call_from_a_host_that_names_no_google_api_is_left_to_secrets(
    owner: Client, driver: FakeDriver, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    async def spy(call: object, caller: object, route: object) -> dict[str, Any]:
        calls.append("memorystore answered")
        return {}

    monkeypatch.setitem(sql_google.MEM_HANDLERS, "GET projects/*/locations/*", spy)
    await owner.http.request(
        "GET",
        f"{BASE}/locations/{LOCATION}",
        headers={"authorization": f"Bearer {owner.token}", "host": "example.test"},
    )
    assert calls == [], "Memorystore answers a shared path only for a Host that names it"


async def test_a_cloud_sql_list_of_instances_is_answered_as_json(owner: Client) -> None:
    response = await owner.http.request(
        "GET", "/sql/v1beta4/projects/p/instances", headers=sql_headers(owner)
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"kind": "sql#instancesList", "items": []}


async def test_a_memorystore_call_this_server_does_not_build_is_not_built(
    owner: Client, driver: FakeDriver
) -> None:
    response = await owner.call("POST", f"{INSTANCES}/cache-1:backup", body={})
    refusal(response, 501, "UNIMPLEMENTED")
    assert "Memorystore backups" in response.json()["error"]["message"]


async def test_a_memorystore_path_that_is_not_a_call_is_not_found(
    owner: Client, driver: FakeDriver
) -> None:
    refusal(await owner.call("GET", f"{INSTANCES}/cache-1/nothing"), 404, "NOT_FOUND")


async def test_a_cloud_sql_call_this_server_does_not_build_is_not_built(
    owner: Client, driver: FakeDriver
) -> None:
    response = await owner.http.request(
        "POST",
        "/sql/v1beta4/projects/p/instances/cache-1/clone",
        json={},
        headers=sql_headers(owner),
    )
    assert response.status_code == 501
    error = response.json()["error"]
    assert "Cloning an instance" in error["message"]
    assert error["errors"][0]["reason"] == "notImplemented"


async def test_an_unknown_cloud_sql_call_is_not_found_in_cloud_sql_shape(
    owner: Client, driver: FakeDriver
) -> None:
    response = await owner.http.request(
        "GET",
        "/sql/v1beta4/projects/p/instances/cache-1/nothing",
        headers=sql_headers(owner),
    )
    assert response.status_code == 404
    assert response.json()["error"]["errors"][0]["reason"] == "notFound"
