"""The table, index and work-request calls of Oracle NoSQL over the JSON door, for the refusals and
answers the other Oracle tests do not reach: a body or a name of the wrong shape, a DDL that is not
for its table, a table past the machine's limit, a stale if-match, an alter that drops a key or a
column that is not there, an index that is taken or past its limit, a page token that is not valid,
and a work request that is read, listed past one batch, and removed."""

import json
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import httpx
import pytest
from fastapi import FastAPI

from app.cloud.data.tables_oracle import NosqlWorkRequest

from .secrets_support import body_digest, http_date, oci_signature, rsa_pair, store_key
from .test_data_oracle_borneo import COMPARTMENT, KEY, LIMITED, Borneo, borneo  # noqa: F401
from .test_data_oracle_review import send

TABLES = "/20190828/tables"
OTHER = "ocid1.compartment.oc1..other"


def table_path(name: str, extra: str = "") -> str:
    return f"{TABLES}/{name}?compartmentId={COMPARTMENT}{extra}"


async def post_table(api: Borneo, body: Any, key: str = KEY) -> httpx.Response:
    return await send(api, key, api.private, "POST", TABLES, body)


async def make(api: Borneo, name: str, ddl: str) -> httpx.Response:
    made = await post_table(api, {"name": name, "compartmentId": COMPARTMENT, "ddlStatement": ddl})
    assert made.status_code == 200, made.text
    return made


def assert_refused(response: httpx.Response, status: int, code: str, message: str) -> None:
    assert response.status_code == status, response.text
    assert response.json() == {"code": code, "message": message}


async def put_with_etag(
    api: Borneo, target: str, body: dict[str, Any], etag: str
) -> httpx.Response:
    raw = json.dumps(body).encode()
    names = [
        "(request-target)",
        "host",
        "date",
        "content-length",
        "content-type",
        "x-content-sha256",
    ]
    values = {
        "(request-target)": f"put {target}",
        "host": "test",
        "date": http_date(datetime.now(UTC)),
        "content-length": str(len(raw)),
        "content-type": "application/json",
        "x-content-sha256": body_digest(raw),
    }
    lines = [(name, values[name]) for name in names]
    params = (
        f'version="1",keyId="{api.key}",algorithm="rsa-sha256",headers="{" ".join(names)}",'
        f'signature="{oci_signature(api.private, lines)}"'
    )
    headers = {name: values[name] for name in names[1:]}
    headers |= {"authorization": f"Signature {params}", "if-match": etag}
    return await api.http.put(target, content=raw, headers=headers)


async def test_a_table_body_that_is_not_a_json_object_is_refused(borneo: Borneo) -> None:
    response = await post_table(borneo, [1])
    assert_refused(response, 400, "InvalidParameter", "The request body must be a JSON object.")


async def test_a_table_name_that_is_missing_or_empty_is_refused(borneo: Borneo) -> None:
    missing = await post_table(borneo, {"compartmentId": COMPARTMENT, "ddlStatement": ""})
    assert_refused(missing, 400, "InvalidParameter", "name is required.")
    empty = await post_table(
        borneo, {"name": "", "compartmentId": COMPARTMENT, "ddlStatement": "x"}
    )
    assert_refused(empty, 400, "InvalidParameter", "name must be a non-empty string.")


async def test_an_auto_reclaimable_table_is_refused_as_not_built(borneo: Borneo) -> None:
    body = {
        "name": "users",
        "compartmentId": COMPARTMENT,
        "ddlStatement": "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))",
        "isAutoReclaimable": True,
    }
    assert_refused(
        await post_table(borneo, body),
        400,
        "OperationNotSupported",
        "Auto-reclaim of tables is not built.",
    )


async def test_a_key_may_not_make_a_table_outside_its_prefix(
    cloud: FastAPI, borneo: Borneo
) -> None:
    private, public = rsa_pair()
    await store_key(
        cloud, id=LIMITED, cloud="oracle", public_key=public, queue_prefix="", group_prefix="",
        settings={"table_prefix": "mine_"},
    )  # fmt: skip
    body = {
        "name": "other",
        "compartmentId": COMPARTMENT,
        "ddlStatement": "CREATE TABLE other (id INTEGER, PRIMARY KEY (id))",
    }
    response = await send(borneo, LIMITED, private, "POST", TABLES, body)
    assert_refused(
        response,
        404,
        "NotAuthorizedOrNotFound",
        "The table does not exist, or this key may not use it.",
    )


async def test_a_ddl_that_does_not_parse_is_refused_with_the_parser_sentence(
    borneo: Borneo,
) -> None:
    response = await post_table(
        borneo, {"name": "users", "compartmentId": COMPARTMENT, "ddlStatement": "CREATE TABLE"}
    )
    assert response.status_code == 400
    assert response.json()["code"] == "InvalidParameter"
    assert response.json()["message"]


@pytest.mark.parametrize(
    "ddl",
    [
        "CREATE TABLE other (id INTEGER, PRIMARY KEY (id))",
        "DROP TABLE users",
    ],
)
async def test_a_ddl_for_another_table_or_another_statement_is_refused(
    borneo: Borneo, ddl: str
) -> None:
    response = await post_table(
        borneo, {"name": "users", "compartmentId": COMPARTMENT, "ddlStatement": ddl}
    )
    assert_refused(
        response,
        400,
        "InvalidParameter",
        "ddlStatement must be a CREATE TABLE for the table name given.",
    )


async def test_a_column_named_twice_or_a_key_that_is_no_column_is_refused(borneo: Borneo) -> None:
    twice = await post_table(
        borneo,
        {
            "name": "twice",
            "compartmentId": COMPARTMENT,
            "ddlStatement": "CREATE TABLE twice (id INTEGER, id STRING, PRIMARY KEY (id))",
        },
    )
    assert_refused(twice, 400, "InvalidParameter", "A column name is written twice.")
    absent = await post_table(
        borneo,
        {
            "name": "absent",
            "compartmentId": COMPARTMENT,
            "ddlStatement": "CREATE TABLE absent (id INTEGER, PRIMARY KEY (zz))",
        },
    )
    assert_refused(
        absent,
        400,
        "InvalidParameter",
        "The primary key names zz, which is not a column.",
    )


async def test_a_key_column_of_a_type_that_cannot_key_is_refused(borneo: Borneo) -> None:
    response = await post_table(
        borneo,
        {
            "name": "docs",
            "compartmentId": COMPARTMENT,
            "ddlStatement": "CREATE TABLE docs (doc JSON, PRIMARY KEY (doc))",
        },
    )
    assert_refused(
        response,
        400,
        "InvalidParameter",
        "The column doc cannot be a key column of its type.",
    )


async def test_making_a_table_that_exists_with_if_not_exists_answers_ok(borneo: Borneo) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))")
    again = await make(
        borneo, "users", "CREATE TABLE IF NOT EXISTS users (id INTEGER, PRIMARY KEY (id))"
    )
    assert again.status_code == 200
    listed = await send(borneo, KEY, borneo.private, "GET", f"{TABLES}?compartmentId={COMPARTMENT}")
    assert [t["name"] for t in listed.json()["items"]] == ["users"]


async def test_a_table_past_the_machine_limit_is_refused(
    borneo: Borneo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORACLE_NOSQL_MAX_TABLES", "1")
    await make(borneo, "first", "CREATE TABLE first (id INTEGER, PRIMARY KEY (id))")
    response = await post_table(
        borneo,
        {
            "name": "second",
            "compartmentId": COMPARTMENT,
            "ddlStatement": "CREATE TABLE second (id INTEGER, PRIMARY KEY (id))",
        },
    )
    assert_refused(
        response,
        400,
        "LimitExceeded",
        "This machine keeps no more tables; remove one first.",
    )


async def test_table_limits_and_capacity_mode_are_checked_when_a_table_is_made(
    borneo: Borneo,
) -> None:
    ddl = "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))"
    limits = await post_table(
        borneo,
        {"name": "users", "compartmentId": COMPARTMENT, "ddlStatement": ddl, "tableLimits": 5},
    )
    assert_refused(limits, 400, "InvalidParameter", "tableLimits must be a JSON object.")
    mode = await post_table(
        borneo,
        {
            "name": "users",
            "compartmentId": COMPARTMENT,
            "ddlStatement": ddl,
            "tableLimits": {"capacityMode": "SOMETIMES"},
        },
    )
    assert_refused(
        mode,
        400,
        "InvalidParameter",
        "capacityMode must be PROVISIONED or ON_DEMAND.",
    )


async def test_a_table_list_needs_a_compartment_a_short_pattern_and_a_valid_page(
    borneo: Borneo,
) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))")
    no_compartment = await send(borneo, KEY, borneo.private, "GET", TABLES)
    assert_refused(no_compartment, 400, "InvalidParameter", "compartmentId is required.")
    long_pattern = "x" * 257
    too_long = await send(
        borneo,
        KEY,
        borneo.private,
        "GET",
        f"{TABLES}?compartmentId={COMPARTMENT}&name={long_pattern}",
    )
    assert_refused(
        too_long,
        400,
        "InvalidParameter",
        "The name pattern is longer than 256 characters.",
    )
    bad_page = await send(
        borneo, KEY, borneo.private, "GET", f"{TABLES}?compartmentId={COMPARTMENT}&page=forged"
    )
    assert_refused(bad_page, 400, "InvalidParameter", "The page token is not valid for this list.")


async def test_a_table_update_with_a_stale_etag_is_refused(borneo: Borneo) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))")
    body = {"compartmentId": COMPARTMENT, "freeformTags": {"team": "ops"}}
    stale = await put_with_etag(borneo, table_path("users"), body, "table-1999-01-01")
    assert_refused(stale, 412, "PreconditionFailed", "The table changed since it was read.")
    assert (await send(borneo, KEY, borneo.private, "GET", table_path("users"))).json()[
        "freeformTags"
    ] == {}


async def test_a_table_update_sets_its_limits_and_defined_tags(borneo: Borneo) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))")
    body = {
        "compartmentId": COMPARTMENT,
        "tableLimits": {"maxReadUnits": 5, "capacityMode": "PROVISIONED"},
        "definedTags": {"ops": {"owner": "ada"}},
    }
    updated = await send(borneo, KEY, borneo.private, "PUT", table_path("users"), body)
    assert updated.status_code == 200, updated.text
    got = (await send(borneo, KEY, borneo.private, "GET", table_path("users"))).json()
    assert got["tableLimits"] == {"maxReadUnits": 5, "capacityMode": "PROVISIONED"}
    assert got["definedTags"] == {"ops": {"owner": "ada"}}


async def test_an_alter_for_another_table_or_a_drop_that_cannot_happen_is_refused(
    borneo: Borneo,
) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, n STRING, PRIMARY KEY (id))")

    async def alter(ddl: str) -> httpx.Response:
        body = {"compartmentId": COMPARTMENT, "ddlStatement": ddl}
        return await send(borneo, KEY, borneo.private, "PUT", table_path("users"), body)

    other = await alter("ALTER TABLE other (ADD m STRING)")
    assert_refused(
        other, 400, "InvalidParameter", "ddlStatement must be an ALTER TABLE for this table."
    )
    key_drop = await alter("ALTER TABLE users (DROP id)")
    assert_refused(key_drop, 400, "InvalidParameter", "A primary key column cannot be dropped.")
    ghost = await alter("ALTER TABLE users (DROP ghost)")
    assert_refused(ghost, 400, "InvalidParameter", "The table has no column named ghost.")
    again = await alter("ALTER TABLE users (ADD n STRING)")
    assert_refused(again, 400, "InvalidParameter", "The column n already exists.")


async def test_an_alter_with_a_time_to_live_sets_the_table_ttl(borneo: Borneo) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))")
    body = {"compartmentId": COMPARTMENT, "ddlStatement": "ALTER TABLE users USING TTL 5 DAYS"}
    updated = await send(borneo, KEY, borneo.private, "PUT", table_path("users"), body)
    assert updated.status_code == 200, updated.text
    got = (await send(borneo, KEY, borneo.private, "GET", table_path("users"))).json()
    assert got["schema"]["ttl"] == 5


async def test_moving_a_table_onto_a_name_taken_there_is_refused(borneo: Borneo) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))")
    body = {
        "name": "users",
        "compartmentId": OTHER,
        "ddlStatement": "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))",
    }
    assert (await post_table(borneo, body)).status_code == 200
    move = {"fromCompartmentId": COMPARTMENT, "toCompartmentId": OTHER}
    path = f"{TABLES}/users/actions/changeCompartment"
    refused = await send(borneo, KEY, borneo.private, "POST", path, move)
    assert_refused(refused, 409, "TableExists", "A table with that name already exists there.")


async def test_index_keys_must_be_a_list_of_columns_of_the_table(borneo: Borneo) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, name STRING, PRIMARY KEY (id))")
    path = f"{TABLES}/users/indexes?compartmentId={COMPARTMENT}"
    message = "keys must list at least one column."
    for keys in ("name", []):
        body = {"name": "ix", "compartmentId": COMPARTMENT, "keys": keys}
        assert_refused(
            await send(borneo, KEY, borneo.private, "POST", path, body),
            400,
            "InvalidParameter",
            message,
        )
    for keys in ([{"x": 1}], [{"columnName": "ghost"}]):
        body = {"name": "ix", "compartmentId": COMPARTMENT, "keys": keys}
        assert_refused(
            await send(borneo, KEY, borneo.private, "POST", path, body),
            400,
            "InvalidParameter",
            "Each index key must name a column of the table.",
        )


async def test_an_index_name_is_taken_once_unless_if_not_exists_is_asked(borneo: Borneo) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, name STRING, PRIMARY KEY (id))")
    path = f"{TABLES}/users/indexes?compartmentId={COMPARTMENT}"
    body = {"name": "name_ix", "compartmentId": COMPARTMENT, "keys": [{"columnName": "name"}]}
    assert (await send(borneo, KEY, borneo.private, "POST", path, body)).status_code == 200
    taken = await send(borneo, KEY, borneo.private, "POST", path, body)
    assert_refused(taken, 409, "IndexExists", "An index with that name already exists.")
    quiet = await send(borneo, KEY, borneo.private, "POST", path, body | {"isIfNotExists": True})
    assert quiet.status_code == 200


async def test_a_table_holds_at_most_its_index_limit(borneo: Borneo) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, name STRING, PRIMARY KEY (id))")
    path = f"{TABLES}/users/indexes?compartmentId={COMPARTMENT}"
    for number in range(100):
        body = {
            "name": f"ix{number}",
            "compartmentId": COMPARTMENT,
            "keys": [{"columnName": "name"}],
        }
        made = await send(borneo, KEY, borneo.private, "POST", path, body)
        assert made.status_code == 200, made.text
    body = {"name": "ix100", "compartmentId": COMPARTMENT, "keys": [{"columnName": "name"}]}
    over = await send(borneo, KEY, borneo.private, "POST", path, body)
    assert_refused(over, 400, "LimitExceeded", "A table keeps at most 100 indexes here.")


async def test_dropping_a_missing_index_is_quiet_only_with_is_if_exists(borneo: Borneo) -> None:
    await make(borneo, "users", "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))")
    path = f"{TABLES}/users/indexes/ghost?compartmentId={COMPARTMENT}"
    quiet = await send(borneo, KEY, borneo.private, "DELETE", f"{path}&isIfExists=true")
    assert quiet.status_code == 200
    loud = await send(borneo, KEY, borneo.private, "DELETE", path)
    assert_refused(loud, 404, "IndexNotFound", "The index does not exist.")


async def test_a_work_request_is_read_and_its_errors_and_logs_are_empty(borneo: Borneo) -> None:
    made = await make(borneo, "users", "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))")
    work = made.headers["opc-work-request-id"]
    got = await send(borneo, KEY, borneo.private, "GET", f"/20190828/workRequests/{work}")
    assert got.status_code == 200, got.text
    assert got.json()["id"] == work
    assert got.json()["operationType"] == "CREATE_TABLE"
    assert got.json()["status"] == "SUCCEEDED"
    errors = await send(borneo, KEY, borneo.private, "GET", f"/20190828/workRequests/{work}/errors")
    assert errors.json() == {"items": []}
    logs = await send(borneo, KEY, borneo.private, "GET", f"/20190828/workRequests/{work}/logs")
    assert logs.json() == {"items": []}


async def test_a_finished_work_request_is_removed_once(borneo: Borneo) -> None:
    made = await make(borneo, "users", "CREATE TABLE users (id INTEGER, PRIMARY KEY (id))")
    path = f"/20190828/workRequests/{made.headers['opc-work-request-id']}"
    removed = await send(borneo, KEY, borneo.private, "DELETE", path)
    assert removed.status_code == 200
    again = await send(borneo, KEY, borneo.private, "GET", path)
    assert again.status_code == 404


async def test_a_list_of_more_work_requests_than_one_batch_is_complete(
    cloud: FastAPI, borneo: Borneo
) -> None:
    async with cloud.state.sessions.begin() as session:
        session.add_all(
            NosqlWorkRequest(
                id=f"ocid1.nosqlworkrequest.oc1..seed{number:04d}",
                compartment_id=COMPARTMENT,
                operation="UPDATE_TABLE",
                status="SUCCEEDED",
                resources=[{"tableName": "users", "identifier": "ocid1.nosqltable.oc1..x"}],
            )
            for number in range(201)
        )
    listed = await send(
        borneo, KEY, borneo.private, "GET", f"/20190828/workRequests?compartmentId={COMPARTMENT}"
    )
    assert listed.status_code == 200
    assert len(listed.json()["items"]) == 201
    assert "opc-next-page" not in listed.headers


async def test_a_work_list_needs_a_compartment_and_a_valid_page(borneo: Borneo) -> None:
    no_compartment = await send(borneo, KEY, borneo.private, "GET", "/20190828/workRequests")
    assert_refused(no_compartment, 400, "InvalidParameter", "compartmentId is required.")
    bad_page = await send(
        borneo,
        KEY,
        borneo.private,
        "GET",
        f"/20190828/workRequests?compartmentId={COMPARTMENT}&page={quote('forged')}",
    )
    assert_refused(bad_page, 400, "InvalidParameter", "The page token is not valid for this list.")
