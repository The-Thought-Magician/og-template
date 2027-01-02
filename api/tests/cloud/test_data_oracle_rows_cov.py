"""Rows of Oracle NoSQL over HTTP: a put fills the columns it is not given, says what the row held
before, and keeps its time to live; a get or a delete needs exactly the key columns; a table may be
named by its OCID, and a name needs its compartment."""

from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.call import Refused
from app.cloud.data import oracle_rows as rows
from app.cloud.data.tables_oracle import NosqlRow, NosqlTable

from .test_data_oracle_borneo import COMPARTMENT, KEY, Borneo, borneo, make_users  # noqa: F401
from .test_data_oracle_review import send

TABLE = "/20190828/tables/{}/rows"


def rows_of(name: str) -> str:
    return f"{TABLE.format(name)}?compartmentId={COMPARTMENT}"


async def put(api: Borneo, name: str, body: dict[str, Any]) -> httpx.Response:
    return await send(api, KEY, api.private, "PUT", rows_of(name), body)


async def get(api: Borneo, name: str, *keys: str) -> httpx.Response:
    query = "".join(f"&key={key}" for key in keys)
    return await send(api, KEY, api.private, "GET", rows_of(name) + query)


async def make_defaults(api: Borneo) -> None:
    await api.op(15, payload={"st": (
        "CREATE TABLE defaults_t (id INTEGER, label STRING DEFAULT 'none', note STRING, "
        "must STRING NOT NULL, PRIMARY KEY (id))"
    )})  # fmt: skip


async def test_a_put_fills_a_missing_column_with_its_default_or_with_null(borneo: Borneo) -> None:
    await make_defaults(borneo)
    response = await put(borneo, "defaults_t", {"value": {"id": 1, "must": "x"}})
    assert response.status_code == 200
    stored = await get(borneo, "defaults_t", "id:1")
    assert stored.json()["value"] == {"id": 1, "label": "none", "note": None, "must": "x"}


async def test_a_put_without_a_column_that_has_no_default_or_null_is_refused(
    borneo: Borneo,
) -> None:
    await make_defaults(borneo)
    response = await put(borneo, "defaults_t", {"value": {"id": 2}})
    assert response.status_code == 400
    assert "The column must is required." in response.json()["message"]


@pytest.mark.parametrize(
    ("body", "sentence"),
    [
        (
            {"value": {"id": 3, "must": "x"}, "identityCacheSize": 5},
            "Identity columns are not built yet.",
        ),
        (
            {"value": {"id": 3, "must": "x"}, "option": "IF_BOTH"},
            "option must be IF_ABSENT or IF_PRESENT.",
        ),
        ({"value": [1, 2]}, "value must be a JSON object."),
    ],
)
async def test_a_put_that_asks_for_what_is_not_built_or_is_not_a_row_is_refused(
    borneo: Borneo, body: dict[str, Any], sentence: str
) -> None:
    await make_defaults(borneo)
    response = await put(borneo, "defaults_t", body)
    assert response.status_code == 400
    assert sentence in response.json()["message"]


async def test_a_put_reports_the_version_it_wrote_and_the_row_it_replaced(borneo: Borneo) -> None:
    await make_defaults(borneo)
    first = await put(borneo, "defaults_t", {"value": {"id": 5, "must": "a"}})
    assert first.json()["version"].startswith("row-")
    assert first.json()["existingVersion"] is None
    second = await put(borneo, "defaults_t", {"value": {"id": 5, "must": "b"}})
    assert second.json()["version"].startswith("row-")
    assert second.json()["version"] != first.json()["version"]
    assert second.json()["existingVersion"] == first.json()["version"]
    assert second.json()["existingValue"] == {"id": 5, "label": "none", "note": None, "must": "a"}


async def test_a_put_over_a_row_whose_time_to_live_ended_is_a_new_row_that_keeps_counting(
    cloud: FastAPI, borneo: Borneo
) -> None:
    await make_defaults(borneo)
    await put(borneo, "defaults_t", {"value": {"id": 8, "must": "old"}})
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(NosqlRow)
            .where(NosqlRow.pkey == "[8]")
            .values(expires_at=datetime(2000, 1, 1, tzinfo=UTC))
        )
    reply = await put(
        borneo, "defaults_t", {"value": {"id": 8, "must": "new"}, "option": "IF_ABSENT"}
    )
    assert reply.json()["version"] == "row-2"
    assert reply.json()["existingVersion"] is None
    assert (await get(borneo, "defaults_t", "id:8")).json()["value"]["must"] == "new"


async def test_a_put_that_fails_its_condition_reports_the_row_it_found(borneo: Borneo) -> None:
    await make_defaults(borneo)
    await put(borneo, "defaults_t", {"value": {"id": 6, "must": "kept"}})
    refused = await put(
        borneo, "defaults_t", {"value": {"id": 6, "must": "new"}, "option": "IF_ABSENT"}
    )
    assert refused.status_code == 200
    assert "version" not in refused.json()
    assert refused.json()["existingValue"]["must"] == "kept"
    assert (await get(borneo, "defaults_t", "id:6")).json()["value"]["must"] == "kept"


async def test_a_put_with_a_time_to_live_sets_when_the_row_ends(borneo: Borneo) -> None:
    await make_defaults(borneo)
    await put(borneo, "defaults_t", {"value": {"id": 7, "must": "x"}, "ttl": 2})
    ends = (await get(borneo, "defaults_t", "id:7")).json()["timeOfExpiration"]
    left = datetime.fromisoformat(ends.replace("Z", "+00:00")) - datetime.now(UTC)
    assert timedelta(days=1.9) < left < timedelta(days=2.1)


async def test_a_put_that_uses_the_table_time_to_live_takes_its_days(borneo: Borneo) -> None:
    await borneo.op(15, payload={"st": (
        "CREATE TABLE ttl_t (id INTEGER, PRIMARY KEY (id)) USING TTL 3 DAYS"
    )})  # fmt: skip
    await put(borneo, "ttl_t", {"value": {"id": 1}, "isTtlUseTableDefault": True})
    ends = (await get(borneo, "ttl_t", "id:1")).json()["timeOfExpiration"]
    left = datetime.fromisoformat(ends.replace("Z", "+00:00")) - datetime.now(UTC)
    assert timedelta(days=2.9) < left < timedelta(days=3.1)


async def test_a_row_with_no_time_to_live_has_no_end_time(borneo: Borneo) -> None:
    await make_users(borneo)
    await put(borneo, "users", {"value": {"id": 1, "name": "ada"}})
    body = (await get(borneo, "users", "id:1")).json()
    assert body["value"] == {"id": 1, "name": "ada"}
    assert body["timeOfExpiration"] is None


async def test_a_get_of_a_row_that_is_not_there_has_no_value(borneo: Borneo) -> None:
    await make_users(borneo)
    body = (await get(borneo, "users", "id:404")).json()
    assert "value" not in body
    assert body["usage"] == {"readUnitsConsumed": 1, "writeUnitsConsumed": 0}


async def test_a_key_needs_every_primary_key_column_and_no_other(borneo: Borneo) -> None:
    await make_users(borneo)
    for keys in [(), ("id:1", "name:ada")]:
        response = await get(borneo, "users", *keys)
        assert response.status_code == 400
        assert "needs every column of the primary key" in response.json()["message"]


async def test_a_row_is_found_by_the_ocid_of_its_table_with_no_compartment(borneo: Borneo) -> None:
    await make_users(borneo)
    await put(borneo, "users", {"value": {"id": 1, "name": "ada"}})
    table = await send(borneo, KEY, borneo.private, "GET",
        f"/20190828/tables/users?compartmentId={COMPARTMENT}")  # fmt: skip
    ocid = table.json()["id"]
    response = await send(borneo, KEY, borneo.private, "GET",
        f"/20190828/tables/{ocid}/rows?key=id:1")  # fmt: skip
    assert response.status_code == 200
    assert response.json()["value"] == {"id": 1, "name": "ada"}


async def test_a_table_name_with_no_compartment_is_refused(borneo: Borneo) -> None:
    await make_users(borneo)
    response = await send(borneo, KEY, borneo.private, "GET",
        "/20190828/tables/users/rows?key=id:1")  # fmt: skip
    assert response.status_code == 400
    assert "compartmentId is required" in response.json()["message"]


async def test_a_delete_removes_the_row_only_when_it_is_there(borneo: Borneo) -> None:
    await make_users(borneo)
    await put(borneo, "users", {"value": {"id": 1, "name": "ada"}})
    gone = await send(borneo, KEY, borneo.private, "DELETE", rows_of("users") + "&key=id:9")
    assert gone.json()["isSuccess"] is False
    removed = await send(borneo, KEY, borneo.private, "DELETE", rows_of("users") + "&key=id:1")
    assert removed.json()["isSuccess"] is True
    assert "value" not in (await get(borneo, "users", "id:1")).json()


async def test_a_write_to_a_table_that_has_gone_is_refused_as_not_found(cloud: FastAPI) -> None:
    ghost = NosqlTable(
        id="ocid1.nosqltable.oc1..gone",
        compartment_id=COMPARTMENT,
        name="gone",
        ddl="",
        schema={"columns": [], "primary": ["id"], "shard": [], "ttl_days": None},
        limits={},
        freeform_tags={},
        defined_tags={},
    )
    async with cloud.state.sessions.begin() as session:
        with pytest.raises(Refused) as caught:
            await rows.lock_table(session, ghost)
    assert caught.value.code == "NotAuthorizedOrNotFound"
    assert caught.value.status == 404
